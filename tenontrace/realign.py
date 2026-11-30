"""把已冻结计划重新对齐到列名变更后的新来源。

对齐只承认证据：同名列直接沿用；改名候选须同时具备类型亲和、
规则演练通过和旧值重合，唯一候选自动确认，多个候选留给操作者
按相关行与约束裁决。类型转换、键和外键意图仅在具备等价证据时
沿用，否则必须显式保留或舍弃，全部记入新版本的谱系。
"""
from .blueprints import checked_plan
from .engine import image_connection
from .errors import DomainError, require
from .impact import changes
from .names import name, quote
from .projection import projected
from .records import checksum
from .rows import read_rows
from .shapes import object_fields
from .wire import row_key, scalar

SAMPLES = 8
FAILURES = 5
DECIDABLE = {"ambiguous_column", "missing_column"}


def affinity(declared):
    text = (declared or "").upper()
    if "INT" in text:
        return "INTEGER"
    if any(token in text for token in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in text or not text:
        return "BLOB"
    if any(token in text for token in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def distinct_keys(db, table, column):
    sql = f"SELECT DISTINCT {quote(column)} FROM {quote(table)} WHERE {quote(column)} IS NOT NULL"
    return {row_key([row[0]]) for row in db.execute(sql)}


def roles_for(fact, column):
    return {"primary_key": fact["primary_key"].index(column) + 1 if column in fact["primary_key"] else 0,
            "foreign_keys": [{"parent": fk["parent"], "columns": fk["columns"]}
                             for fk in fact["foreign_keys"] if column in fk["columns"]],
            "unique_indexes": [ix["name"] for ix in fact["indexes"]
                               if ix["unique"] and any(c["column"] == column for c in ix["columns"])]}


def related_rows(db, fact, columns):
    shown = list(dict.fromkeys([*fact["primary_key"], *columns]))[:8]
    return {"columns": shown,
            "rows": [[scalar(value) for value in row]
                     for row in read_rows(db, fact["name"], shown, fact["primary_key"], limit=SAMPLES)]}


def rule_evidence(db, fact, column, field, is_key, cache):
    rule = field["from"]
    signature = (fact["name"], column, rule.get("cast", "keep"), field["kind"], field["required"], is_key)
    if signature not in cache:
        trial = {"name": field["name"], "kind": field["kind"], "required": field["required"],
                 "from": {"column": column, "cast": rule.get("cast", "keep")}}
        columns = list(dict.fromkeys([*fact["primary_key"], column]))
        failures = []
        checked = 0
        for row in read_rows(db, fact["name"], columns, fact["primary_key"]):
            checked += 1
            try:
                projected(trial, dict(zip(columns, row)), key=is_key)
            except DomainError as exc:
                if len(failures) < FAILURES:
                    failures.append({"code": exc.code,
                                     "source_key": [scalar(row[columns.index(key)]) for key in fact["primary_key"]]})
        cache[signature] = {"ok": not failures, "checked": checked, "failures": failures}
    return cache[signature]


def candidate(db, fact, column, old_values, field, is_key, cache):
    info = next(c for c in fact["columns"] if c["name"] == column)
    values = distinct_keys(db, fact["name"], column)
    return {"column": column, "declared": info["declared"], "affinity": affinity(info["declared"]),
            "not_null": info["not_null"], "roles": roles_for(fact, column),
            "overlap": {"shared": len(old_values & values),
                        "old_distinct": len(old_values), "new_distinct": len(values)},
            "rule": rule_evidence(db, fact, column, field, is_key, cache)}


def align_columns(old_db, new_db, old_fact, new_fact, target, decisions, cache):
    """返回每列对齐结论、旧列到新列的映射、改名记录、待裁决条目和新来源未认领列。"""
    old_names = {c["name"] for c in old_fact["columns"]}
    new_names = {c["name"] for c in new_fact["columns"]}
    declared = {c["name"]: c["declared"] for c in new_fact["columns"]}
    unmatched = [c["name"] for c in new_fact["columns"] if c["name"] not in old_names]
    key = set(target["key"])
    fields, mapping, renames, items = [], {}, {}, []
    claimed = set()
    pending = []
    for field in target["columns"]:
        rule = field["from"]
        item = f"column:{target['name']}.{field['name']}"
        base = {"id": item, "target": field["name"], "from": rule}
        if "literal" in rule:
            fields.append({**base, "state": "literal", "carried": True})
            continue
        old_column = rule["column"]
        if old_column in new_names:
            to, state = old_column, "exact"
        elif item in decisions:
            to, state = decisions[item], "decided"
        else:
            pending.append((field, item, base))
            continue
        evidence = rule_evidence(new_db, new_fact, to, field, field["name"] in key, cache)
        carried = evidence["ok"]
        fields.append({**base, "state": state, "to": to, "evidence": evidence, "carried": carried})
        mapping[old_column] = to
        claimed.add(to)
        if state == "decided":
            renames[old_column] = to
        if not carried:
            items.append({"id": item, "kind": "failed_evidence", "target_table": target["name"],
                          "target": field["name"], "mapping": to, "options": [to], "evidence": evidence})
    eligible_by_item = {}
    profiles_by_item = {}
    for field, item, base in pending:
        old_column = field["from"]["column"]
        wanted = affinity(next(c["declared"] for c in old_fact["columns"] if c["name"] == old_column))
        old_values = distinct_keys(old_db, old_fact["name"], old_column)
        compatible = [c for c in unmatched if c not in claimed and affinity(declared[c]) == wanted]
        profiles = [candidate(new_db, new_fact, c, old_values, field, field["name"] in key, cache)
                    for c in compatible]
        profiles_by_item[item] = (field, base, old_column, profiles)
        eligible_by_item[item] = [p["column"] for p in profiles
                                  if p["rule"]["ok"] and p["overlap"]["shared"] == p["overlap"]["old_distinct"]]
    for item, (field, base, old_column, profiles) in profiles_by_item.items():
        eligible = sorted(eligible_by_item[item])
        contested = len(eligible) == 1 and any(
            eligible[0] in others for other, others in eligible_by_item.items() if other != item)
        if len(eligible) == 1 and not contested:
            to = eligible[0]
            evidence = rule_evidence(new_db, new_fact, to, field, field["name"] in key, cache)
            fields.append({**base, "state": "renamed", "to": to, "evidence": evidence, "carried": True})
            mapping[old_column] = to
            renames[old_column] = to
            claimed.add(to)
        elif eligible:
            items.append({"id": item, "kind": "ambiguous_column", "target_table": target["name"],
                          "target": field["name"], "options": eligible,
                          "candidates": [p for p in profiles if p["column"] in eligible],
                          "related_rows": related_rows(new_db, new_fact, eligible)})
            fields.append({**base, "state": "ambiguous", "carried": False})
        else:
            options = [p["column"] for p in profiles]
            items.append({"id": item, "kind": "missing_column", "target_table": target["name"],
                          "target": field["name"], "options": options, "candidates": profiles,
                          "related_rows": related_rows(new_db, new_fact, options)})
            fields.append({**base, "state": "missing", "carried": False})
    new_columns = [c for c in unmatched if c not in claimed]
    return fields, mapping, renames, items, new_columns


def key_evidence(db, fact, target, mapping):
    pending, projected_key = [], []
    for column in target["key"]:
        rule = next(f["from"] for f in target["columns"] if f["name"] == column)
        if "literal" in rule or rule["column"] not in mapping:
            pending.append(column)
        else:
            projected_key.append(mapping[rule["column"]])
    if pending:
        return {"pending": sorted(pending)}, False
    declared = fact["primary_key"] == projected_key
    null_probe = " OR ".join(f"{quote(c)} IS NULL" for c in projected_key)
    null_free = db.execute(f"SELECT 1 FROM {quote(fact['name'])} WHERE {null_probe} LIMIT 1").fetchone() is None
    columns = ",".join(quote(c) for c in projected_key)
    duplicate = db.execute(
        f"SELECT 1 FROM (SELECT 1 FROM {quote(fact['name'])} GROUP BY {columns} "
        "HAVING count(*) > 1 LIMIT 1)").fetchone()
    evidence = {"projected_key": projected_key, "declared": declared,
                "null_free": null_free, "unique": duplicate is None}
    return evidence, declared or (null_free and duplicate is None)


def foreign_evidence(db, facts, target, ref, mapping, parent, parent_mapping):
    local, remote, pending = [], [], []
    for column in ref["columns"]:
        rule = next(f["from"] for f in target["columns"] if f["name"] == column)
        if "literal" in rule or rule["column"] not in mapping:
            pending.append(column)
        else:
            local.append(mapping[rule["column"]])
    for column in ref["references"]:
        rule = next(f["from"] for f in parent["columns"] if f["name"] == column)
        if "literal" in rule or rule["column"] not in parent_mapping:
            pending.append(column)
        else:
            remote.append(parent_mapping[rule["column"]])
    if pending:
        return {"pending": sorted(set(pending))}, False
    declared = any(fk["columns"] == local and fk["parent"] == parent["source"] and fk["references"] == remote
                   for fk in facts[target["source"]]["foreign_keys"])
    not_null = " AND ".join(f"t.{quote(c)} IS NOT NULL" for c in local)
    join = " AND ".join(f"p.{quote(r)} = t.{quote(l)}" for l, r in zip(local, remote))
    orphan = db.execute(
        f"SELECT 1 FROM {quote(target['source'])} t WHERE {not_null} AND NOT EXISTS "
        f"(SELECT 1 FROM {quote(parent['source'])} p WHERE {join}) LIMIT 1").fetchone()
    evidence = {"local": local, "remote": remote, "declared": declared, "held": orphan is None}
    return evidence, declared or orphan is None


def compute(store, old, new_digest, decisions):
    plan = old["plan"]
    old_facts = {t["name"]: t for t in store.cartridge(plan["source"])["catalog"]["tables"]}
    new_facts = {t["name"]: t for t in store.cartridge(new_digest)["catalog"]["tables"]}
    missing = sorted({t["source"] for t in plan["targets"] if t["source"] not in new_facts})
    require(not missing, "source_table_missing", "新来源缺少计划来源表，重对齐暂不支持表级改名。", tables=missing)
    cache = {}
    with image_connection(store.image(plan["source"])) as old_db, \
            image_connection(store.image(new_digest)) as new_db:
        tables, items, mappings, renames = [], [], {}, {}
        for target in plan["targets"]:
            fields, mapping, renamed, column_items, new_columns = align_columns(
                old_db, new_db, old_facts[target["source"]], new_facts[target["source"]], target, decisions, cache)
            mappings[target["name"]] = mapping
            renames[target["name"]] = renamed
            items.extend(column_items)
            tables.append({"target": target["name"], "source": target["source"],
                           "columns": fields, "new_columns": new_columns})
        for target, report in zip(plan["targets"], tables):
            mapping = mappings[target["name"]]
            carried_columns = all(entry.get("carried") for entry in report["columns"]
                                  if entry["target"] in target["key"])
            evidence, supported = key_evidence(new_db, new_facts[target["source"]], target, mapping)
            carried = supported and carried_columns
            report["key"] = {"id": f"key:{target['name']}", "columns": target["key"],
                             "carried": carried, "evidence": evidence}
            if not carried:
                items.append({"id": report["key"]["id"], "kind": "unsupported_key",
                              "target_table": target["name"], "columns": target["key"], "evidence": evidence})
            report["foreign"] = []
            for slot, ref in enumerate(target["foreign"]):
                item = f"foreign:{target['name']}:{slot}"
                parent = next(t for t in plan["targets"] if t["name"] == ref["table"])
                evidence, carried = foreign_evidence(new_db, new_facts, target, ref,
                                                     mapping, parent, mappings[ref["table"]])
                report["foreign"].append({"id": item, "columns": ref["columns"], "table": ref["table"],
                                          "references": ref["references"], "carried": carried, "evidence": evidence})
                if not carried:
                    items.append({"id": item, "kind": "unsupported_foreign", "target_table": target["name"],
                                  "foreign": {"columns": ref["columns"], "table": ref["table"],
                                              "references": ref["references"]}, "evidence": evidence})
        new_tables = sorted(set(new_facts) - set(old_facts))
        for table in new_tables:
            items.append({"id": f"table:{table}", "kind": "new_table", "table": table,
                          "rows": new_facts[table]["row_count"]})
        omit = {"carried": [t for t in plan["omit"] if t in new_facts],
                "gone": [t for t in plan["omit"] if t not in new_facts],
                "new_tables": new_tables}
    return {"format": 1, "blueprint": old["id"], "base_source": plan["source"], "source": new_digest,
            "status": "adjudication" if items else "aligned",
            "renames": {target: renamed for target, renamed in renames.items() if renamed},
            "tables": tables, "omit": omit,
            "open_items": sorted(items, key=lambda item: item["id"])}


def analyze(store, blueprint, payload):
    object_fields(payload, ("source",))
    old = store.blueprint(blueprint)
    new = store.cartridge(checksum(payload["source"]))
    require(new["digest"] != old["plan"]["source"], "realign_same_source", "新来源与计划来源相同，无需对齐。")
    return store.add_alignment(old["id"], new["digest"], compute(store, old, new["digest"], {}))


def string_list(value, code="adjudication"):
    require(isinstance(value, list) and all(isinstance(item, str) for item in value),
            code, "裁决清单需要字符串数组。")
    return value


def freeze(store, alignment, payload):
    object_fields(payload, (), ("title", "decisions", "reclaim", "discard", "omit"))
    entry = store.alignment(alignment)
    old = store.blueprint(entry["blueprint"])
    decisions = payload.get("decisions", {})
    require(isinstance(decisions, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in decisions.items()),
            "adjudication", "裁决 decisions 需要形如 {条目: 新列名} 的对象。")
    base = compute(store, old, entry["source"], {})
    decidable = {item["id"]: item for item in base["open_items"] if item["kind"] in DECIDABLE}
    unknown = sorted(k for k in decisions if k not in decidable)
    require(not unknown, "decision_unknown", "裁决引用了不需要或不能裁决的条目。", items=unknown)
    claimed = {}
    for item, column in decisions.items():
        name(column)
        require(column in decidable[item]["options"], "decision_option", "裁决列不在该条目具备证据的候选之内。",
                item=item, options=decidable[item]["options"])
        table = decidable[item]["target_table"]
        require(column not in claimed.setdefault(table, set()), "adjudication_conflict",
                "同一来源表的两个目标列不能裁决到同一新列。", column=column)
        claimed[table].add(column)
    reclaim = string_list(payload.get("reclaim", []))
    discard = string_list(payload.get("discard", []))
    omit_extra = [name(item) for item in string_list(payload.get("omit", []))]
    require(not (set(reclaim) & set(discard)), "adjudication_conflict", "同一条目不能既保留又舍弃。")
    report = compute(store, old, entry["source"], decisions)
    open_items = {item["id"]: item for item in report["open_items"]}
    for item in reclaim + discard:
        require(item in open_items, "decision_unknown", "保留或舍弃引用了不存在的待决条目。", item=item)
    for item in reclaim + discard:
        require(open_items[item]["kind"] != "new_table", "decision_unknown",
                "新表须通过 omit 明确舍弃。", item=item)
    for item in discard:
        require(open_items[item]["kind"] != "unsupported_key", "discard_key",
                "目标键不能舍弃，只能显式保留。", item=item)
    unresolved = [item["id"] for item in report["open_items"]
                  if (item["kind"] == "new_table" and item["table"] not in omit_extra)
                  or (item["kind"] != "new_table" and item["id"] not in reclaim and item["id"] not in discard)]
    require(not unresolved, "alignment_unresolved", "仍存在未裁决的对齐条目。", items=unresolved)
    return build(store, entry, old, report, decisions, reclaim, discard, omit_extra, payload.get("title"))


def build(store, entry, old, report, decisions, reclaim, discard, omit_extra, title):
    plan = old["plan"]
    dropped_columns, dropped_foreign = {}, {}
    open_items = {item["id"]: item for item in report["open_items"]}
    for item in discard:
        detail = open_items[item]
        if detail["kind"] == "unsupported_foreign":
            dropped_foreign.setdefault(detail["target_table"], set()).add(int(item.rsplit(":", 1)[1]))
        else:
            dropped_columns.setdefault(detail["target_table"], set()).add(detail["target"])
    mappings = {}
    for table in report["tables"]:
        mappings[table["target"]] = {entry["from"]["column"]: entry["to"]
                                     for entry in table["columns"] if "to" in entry}
    targets, dropped_indexes = [], []
    for target in plan["targets"]:
        dropped = dropped_columns.get(target["name"], set())
        require(not (dropped & set(target["key"])), "discard_key", "键列不能舍弃，请先调整计划。",
                columns=sorted(dropped & set(target["key"])))
        kept_foreign = [ref for slot, ref in enumerate(target["foreign"])
                        if slot not in dropped_foreign.get(target["name"], set())]
        referenced = {column for ref in kept_foreign for column in ref["columns"]}
        require(not (dropped & referenced), "discard_referenced", "被保留外键引用的列不能舍弃。",
                columns=sorted(dropped & referenced))
        fields = []
        for field in target["columns"]:
            if field["name"] in dropped:
                continue
            rule = field["from"]
            if "literal" in rule:
                fields.append(field)
            else:
                fields.append({**field, "from": {"column": mappings[target["name"]][rule["column"]],
                                                 "cast": rule.get("cast", "keep")}})
        names = {f["name"] for f in fields}
        indexes = []
        for index in target["indexes"]:
            if set(index["columns"]) <= names:
                indexes.append(index)
            else:
                dropped_indexes.append({"target": target["name"], "index": index["name"]})
        targets.append({"name": target["name"], "source": target["source"], "columns": fields,
                        "key": target["key"], "indexes": indexes, "foreign": kept_foreign})
    omit = sorted(set(report["omit"]["carried"]) | set(omit_extra))
    by_name = {t["name"]: t for t in store.cartridge(entry["source"])["catalog"]["tables"]}
    draft = {"source": entry["source"], "title": title or (plan["title"][:60].rstrip() + " · 重对齐"),
             "targets": targets, "omit": omit}
    validated = checked_plan(draft, by_name)
    validated["lineage"] = {"from_blueprint": old["id"], "from_source": plan["source"],
                            "alignment": entry["id"], "renames": report["renames"],
                            "decisions": decisions, "reclaimed": reclaim, "discarded": discard,
                            "dropped_indexes": dropped_indexes, "omitted_new": sorted(omit_extra)}
    return store.add_blueprint(validated, changes(by_name, validated))
