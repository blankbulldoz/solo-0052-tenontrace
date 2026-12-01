"""可审核的等价键登记：旧炉格写法与目标主键的对应、折叠、收敛和按代查询。

登记以整条复合键为单位，而不按单列推断。只有整键 `value` 与目标键
`same_as` 完全相等才收敛或折叠，因此“首列相同、其余列不同”的旧写法仍
保持独立（登记为 `distinct`）。一次登记在计划维度带代数：冻结写第 0 代，
撤销一条同义旧键新增一代；演练凭证与封存凭证固定当时采用的那一代。
"""
import re

from .bounds import ALIASES, COLUMNS
from .engine import image_connection
from .errors import require
from .names import name, quote
from .records import identifier
from .shapes import array, choice, note, object_fields, unique_names
from .wire import digest, encode

KEY_KINDS = {"TEXT": str, "INTEGER": int}
VALUE_BYTES = 256
CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


def entry_key(entry):
    return encode([entry["target"], entry["fields"], entry["value"]])


def _kinds(target):
    return {column["name"]: column["kind"] for column in target["columns"]}


def _typed(raw, fields, kinds, code):
    require(isinstance(raw, list) and len(raw) == len(fields), code,
            "等价键须按声明的键列数给出完整值清单。", fields=fields)
    values = []
    for field, value in zip(fields, raw):
        kind = kinds[field]
        require(kind in KEY_KINDS, code, "等价键仅支持文本或整数键列。", column=field)
        if kind == "INTEGER" and isinstance(value, str) and CANONICAL_INTEGER.fullmatch(value):
            value = int(value)
        require(type(value) is KEY_KINDS[kind], code, "等价键值与目标键列的存储类型不符。", column=field)
        require(not isinstance(value, str) or len(value.encode()) <= VALUE_BYTES, code,
                "等价键文本值超出大小上限。", column=field)
        values.append(value)
    return values


def parse(raw, targets):
    """校验迁移计划里的等价键登记；targets 是已冻结的目标表定义。"""
    if raw is None:
        return []
    object_fields(raw, (), ("entries",))
    entries = []
    for item in array(raw.get("entries", []), 1, ALIASES):
        object_fields(item, ("target", "fields", "value", "kind", "reason"), ("same_as",))
        target = name(item["target"])
        require(target in targets, "alias_table", "等价键登记引用不存在的目标表。", target=target)
        fields = unique_names(item["fields"], 1, COLUMNS)
        require(fields == targets[target]["key"], "alias_key_order",
                "等价键须按目标主键完整声明且顺序一致。", table=target)
        value = _typed(item["value"], fields, _kinds(targets[target]), "alias_value")
        kind = choice(item["kind"], {"alias", "distinct"})
        if kind == "alias":
            require("same_as" in item, "alias_target", "同义旧键需要声明对应的目标键。")
            same_as = _typed(item["same_as"], fields, _kinds(targets[target]), "alias_same_as")
            require(value != same_as, "alias_identity", "同义旧键不能与目标键相同。")
        else:
            require("same_as" not in item, "alias_distinct", "独立键不得声明同义目标。")
            same_as = None
        entries.append({"target": target, "fields": fields, "value": value, "same_as": same_as,
                        "kind": kind, "reason": note(item["reason"], "alias_reason")})
    seen = set()
    for entry in entries:
        key = entry_key(entry)
        require(key not in seen, "alias_duplicate", "同一目标键上的旧写法登记重复。")
        seen.add(key)
    aliases = [entry for entry in entries if entry["kind"] == "alias"]
    values = {(entry["target"], tuple(entry["value"])) for entry in aliases}
    canonical = {(entry["target"], tuple(entry["same_as"])) for entry in aliases}
    for entry in aliases:
        require((entry["target"], tuple(entry["same_as"])) not in values, "alias_chain",
                "同义目标不能再是另一条旧写法，登记必须是单步对应。")
    for entry in entries:
        if entry["kind"] == "distinct":
            require((entry["target"], tuple(entry["value"])) not in canonical, "alias_distinct_canonical",
                    "独立键与某条同义目标相同，无法同时保持独立。")
    return entries


def _keep_columns(table, columns, code="alias_projection"):
    by_name = {column["name"]: column for column in table["columns"]}
    for column in columns:
        rule = by_name[column]["from"]
        require("column" in rule and rule["cast"] == "keep", code,
                "等价键相关的目标列须保留来源列原文。", table=table["name"], column=column)


def link_checks(targets, entries):
    """登记须被子表的收敛声明或父表折叠实际使用，并与外键列一致。"""
    by_name = {table["name"]: table for table in targets}
    alias_targets = {entry["target"] for entry in entries if entry["kind"] == "alias"}
    used = set()
    for table in targets:
        if table["collapse"]:
            require(table["name"] in alias_targets, "alias_collapse",
                    "折叠旧写法的目标需要至少一条同义旧键。", table=table["name"])
            _keep_columns(table, table["key"], "alias_collapse_projection")
            used.add(table["name"])
        for rule in table["converge"]:
            parent = by_name.get(rule["to"])
            require(parent is not None, "alias_converge", "收敛声明引用不存在的目标表。", table=table["name"])
            require(parent["name"] in alias_targets, "alias_converge",
                    "收敛声明需要父表上有同义旧键。", table=table["name"], to=parent["name"])
            ref = next((item for item in table["foreign"]
                        if item["columns"] == rule["columns"] and item["table"] == rule["to"]), None)
            require(ref is not None, "alias_converge_reference",
                    "收敛列须与指向父表的外键列一致。", table=table["name"])
            require(ref["references"] == parent["key"], "alias_converge_key",
                    "收敛须按父表主键顺序匹配。", table=table["name"])
            _keep_columns(table, rule["columns"])
            used.add(parent["name"])
    for entry in entries:
        if entry["kind"] == "alias":
            require(entry["target"] in used, "alias_unused",
                    "同义旧键的目标未被折叠或收敛声明使用。", table=entry["target"])


def _source_columns(table, columns):
    by_name = {column["name"]: column for column in table["columns"]}
    return [by_name[column]["from"]["column"] for column in columns]


def _counts(db, source, columns):
    selected = ",".join(map(quote, columns))
    counts = {}
    for row in db.execute(f"SELECT {selected} FROM {quote(source)}"):
        key = tuple(row)
        counts[key] = counts.get(key, 0) + 1
    return counts


def audit(entries, targets, data):
    """冻结时按来源实际行核对登记依据，并给出折叠与收敛的行数依据。"""
    facts = {"evidence": {}, "collapse_rows": {}, "converged_rows": {}}
    source_sha256 = digest(data)
    with image_connection(data) as db:
        parents = {}
        for target in sorted({entry["target"] for entry in entries}):
            table = targets[target]
            parents[target] = _counts(db, table["source"], _source_columns(table, table["key"]))
        children = {}
        for table in targets.values():
            for rule in table["converge"]:
                children[(table["name"], rule["to"], tuple(rule["columns"]))] = _counts(
                    db, table["source"], _source_columns(table, rule["columns"]))
        for entry in entries:
            target, value = entry["target"], tuple(entry["value"])
            table = targets[target]
            refs = {child: counts.get(value, 0)
                    for (child, parent_name, columns), counts in children.items()
                    if parent_name == target and columns == tuple(entry["fields"])}
            if entry["kind"] == "alias":
                hits = parents[target].get(value, 0)
                require(hits == (1 if table["collapse"] else 0), "alias_parent_shape",
                        "旧写法在父来源中的行数与折叠声明不符。", table=target, value=entry["value"],
                        rows=hits, collapse=table["collapse"])
                require(parents[target].get(tuple(entry["same_as"]), 0) == 1, "alias_missing_target",
                        "同义目标键在父来源主键行中没有唯一记录。", table=target, value=entry["same_as"])
                require(sum(refs.values()) > 0, "alias_unreferenced",
                        "同义旧键在子表历史引用中没有命中任何行。", table=target, value=entry["value"])
                if table["collapse"]:
                    facts["collapse_rows"][target] = facts["collapse_rows"].get(target, 0) + hits
                for child, rows in refs.items():
                    facts["converged_rows"][child] = facts["converged_rows"].get(child, 0) + rows
                evidence = {"parent_source": table["source"], "parent_rows": hits,
                            "canonical_rows": 1, "references": refs,
                            "collapsed": table["collapse"], "source_sha256": source_sha256}
            else:
                require(parents[target].get(value, 0) == 1, "alias_missing_value",
                        "独立旧键须是父来源中唯一存在的目标键。", table=target, value=entry["value"])
                evidence = {"parent_source": table["source"], "parent_rows": 1,
                            "canonical_rows": 1, "kept_references": refs,
                            "collapsed": False, "source_sha256": source_sha256}
            facts["evidence"][entry_key(entry)] = evidence
    return facts


def snapshot(entries, facts):
    return [{**entry, "status": "active", "evidence": facts["evidence"][entry_key(entry)]}
            for entry in entries]


def impact(entries, facts):
    if not entries:
        return None
    aliases = [entry for entry in entries if entry["kind"] == "alias"]
    return {"alias_count": len(aliases), "distinct_count": len(entries) - len(aliases),
            "collapse_rows": facts["collapse_rows"], "converged_rows": facts["converged_rows"],
            "entries": [{"target": entry["target"], "fields": entry["fields"], "value": entry["value"],
                         "same_as": entry["same_as"], "kind": entry["kind"], "reason": entry["reason"],
                         **facts["evidence"][entry_key(entry)]} for entry in entries]}


def effects(targets, entries, generation):
    """演练采用的折叠与收敛映射；entries 已按这一代生效状态过滤。"""
    active = [entry for entry in entries if entry["kind"] == "alias" and entry.get("status") == "active"]
    mapping = {}
    for entry in active:
        mapping.setdefault(entry["target"], {})[tuple(entry["value"])] = tuple(entry["same_as"])
    collapse, rules = {}, {}
    for table in targets:
        rules[table["name"]] = [{"columns": rule["columns"], "map": mapping.get(rule["to"], {})}
                                for rule in table["converge"] if mapping.get(rule["to"])]
        if table["collapse"] and mapping.get(table["name"]):
            collapse[table["name"]] = {"columns": table["key"], "map": mapping[table["name"]]}
    return {"generation": generation, "entries": entries, "collapse": collapse, "rules": rules}


def _lookup(entries, target, fields, value):
    matches = [entry for entry in entries if entry["target"] == target and entry["fields"] == fields
               and entry["value"] == value]
    if matches:
        entry = matches[-1]
        if entry["kind"] == "distinct":
            return {"status": "distinct", "equivalent": False, "canonical": value, "held_as": value,
                    "reason": entry["reason"], "evidence": entry.get("evidence")}
        if entry.get("status") == "retired":
            return {"status": "retired", "equivalent": False, "canonical": value,
                    "held_as": entry["same_as"], "reason": entry.get("retired_reason", entry["reason"]),
                    "evidence": entry.get("evidence")}
        return {"status": "alias", "equivalent": True, "canonical": entry["same_as"],
                "held_as": entry["same_as"], "reason": entry["reason"], "evidence": entry.get("evidence")}
    canonical = [entry for entry in entries if entry["target"] == target and entry["fields"] == fields
                 and entry["kind"] == "alias" and entry["same_as"] == value]
    if canonical:
        return {"status": "canonical", "equivalent": True, "canonical": value, "held_as": value,
                "reason": "该值已经是某条同义旧键对应的目标键。", "evidence": canonical[-1].get("evidence")}
    return {"status": "unknown", "equivalent": False, "canonical": value, "held_as": None,
            "reason": None, "evidence": None}


def _trail(history, target, fields, value, upto):
    result = []
    for row in history:
        if row["generation"] > upto:
            continue
        entry = next((item for item in row["entries"] if item["target"] == target
                      and item["fields"] == fields and item["value"] == value), None)
        if entry is None:
            continue
        result.append({"generation": row["generation"], "action": row["action"],
                       "status": entry.get("status", "active"), "same_as": entry.get("same_as"),
                       "reason": entry.get("retired_reason", row["reason"]),
                       "evidence": entry.get("evidence"), "created": row["created"]})
    return result


def view(store, blueprint):
    history = store.alias_history(identifier(blueprint))
    require(history, "alias_none", "该计划没有等价键登记。", status=404)
    latest = history[-1]
    return {"blueprint": blueprint, "generation": latest["generation"], "entries": latest["entries"],
            "generations": [{"generation": row["generation"], "action": row["action"],
                             "reason": row["reason"], "created": row["created"],
                             "active": sum(item.get("status") == "active" for item in row["entries"]),
                             "retired": sum(item.get("status") == "retired" for item in row["entries"])
                             } for row in history]}


def held(store, kind, number):
    entry = getattr(store, kind)(identifier(number))
    source = entry["receipt"] if kind == "rehearsal" else entry["certificate"]
    block = source.get("aliases")
    require(block is not None, "alias_none", "该制品没有等价键登记。", status=404)
    blueprint = entry["blueprint"] if kind == "rehearsal" else entry["certificate"]["blueprint"]
    return {"record": number, "blueprint": blueprint, "generation": block["generation"],
            "entries": block["entries"], "converged": block["converged"],
            "generations": view(store, blueprint)["generations"]}


def _single(query, key):
    values = query.get(key, [])
    require(len(values) == 1 and values[0] != "", "alias_query", f"查询参数 {key} 须恰好出现一次。")
    return values[0]


def _number(query, key):
    text = _single(query, key)
    require(text.isascii() and text.isdecimal() and len(text) <= 19, "alias_query",
            "查询参数须为记录编号。", parameter=key)
    return int(text)


def _fields(query):
    parts = [part for piece in query.get("fields", []) for part in piece.split(",") if part]
    require(parts, "alias_query", "查询需要键列清单。")
    return unique_names(parts, 1, COLUMNS)


def _values(query, fields):
    pieces = query.get("value", [])
    if len(pieces) == 1 and len(fields) > 1:
        pieces = pieces[0].split(",")
    require(len(pieces) == len(fields) and all(pieces), "alias_query",
            "查询需要按键列数给出完整的旧键值。", fields=fields)
    return pieces


def _coerced(pieces, fields, kinds):
    values = []
    for field, text in zip(fields, pieces):
        kind = kinds[field]
        require(kind in KEY_KINDS, "alias_query", "查询键列类型不受支持。", column=field)
        if kind == "INTEGER":
            require(CANONICAL_INTEGER.fullmatch(text), "alias_query",
                    "整数键须为规范十进制写法。", column=field)
            values.append(int(text))
        else:
            values.append(text)
    return values


def context(store, query):
    present = [key for key in ("blueprint", "rehearsal", "imprint") if key in query]
    require(len(present) == 1, "alias_query",
            "查询需指定 blueprint、rehearsal 或 imprint 之一作为这代的依据。")
    kind = present[0]
    number = _number(query, kind)
    if kind == "blueprint":
        plan = store.blueprint(number)["plan"]
        history = store.alias_history(number)
        require(history, "alias_none", "该计划没有等价键登记。", status=404)
        latest = history[-1]
        return {"kind": kind, "number": number, "blueprint": number, "plan": plan,
                "generation": latest["generation"], "entries": latest["entries"], "history": history}
    if kind == "rehearsal":
        entry = store.rehearsal(number)
        block = entry["receipt"].get("aliases")
        require(block is not None, "alias_none", "该演练凭证没有等价键登记。", status=404)
        blueprint = store.blueprint(entry["blueprint"])
        return {"kind": kind, "number": number, "blueprint": entry["blueprint"], "plan": blueprint["plan"],
                "generation": block["generation"], "entries": block["entries"],
                "history": store.alias_history(entry["blueprint"])}
    entry = store.imprint(number)
    block = entry["certificate"].get("aliases")
    require(block is not None, "alias_none", "该封存凭证没有等价键登记。", status=404)
    blueprint = store.blueprint(entry["certificate"]["blueprint"])
    return {"kind": kind, "number": number, "blueprint": entry["certificate"]["blueprint"],
            "plan": blueprint["plan"], "generation": block["generation"], "entries": block["entries"],
            "history": store.alias_history(entry["certificate"]["blueprint"])}


def ask(store, query):
    target = name(_single(query, "target"))
    fields = _fields(query)
    held_here = context(store, query)
    targets = {table["name"]: table for table in held_here["plan"]["targets"]}
    require(target in targets and fields == targets[target]["key"], "alias_query",
            "查询键须按目标表主键完整给出。", target=target, fields=fields)
    value = _coerced(_values(query, fields), fields, _kinds(targets[target]))
    found = _lookup(held_here["entries"], target, fields, value)
    if found["evidence"] is None:
        found["evidence"] = next((entry.get("evidence") for row in held_here["history"]
                                  if row["generation"] <= held_here["generation"]
                                  for entry in row["entries"]
                                  if entry["target"] == target and entry["fields"] == fields
                                  and entry["value"] == value), None)
    current = None
    latest = held_here["history"][-1] if held_here["history"] else None
    if latest is not None and latest["generation"] != held_here["generation"]:
        state = _lookup(latest["entries"], target, fields, value)
        current = {"generation": latest["generation"], "status": state["status"],
                   "equivalent": state["equivalent"], "canonical": state["canonical"],
                   "held_as": state["held_as"]}
    return {"query": {"target": target, "fields": fields, "value": value},
            "as_of": {"kind": held_here["kind"], "record": held_here["number"],
                      "blueprint": held_here["blueprint"], "generation": held_here["generation"]},
            **found, "basis": _trail(held_here["history"], target, fields, value, held_here["generation"]),
            "current": current}


def retire(store, blueprint, payload):
    entry = store.blueprint(identifier(blueprint))
    targets = {table["name"]: table for table in entry["plan"]["targets"]}
    object_fields(payload, ("target", "fields", "value", "reason"))
    target = name(payload["target"])
    require(target in targets, "alias_retire", "撤销引用不存在的目标表。", target=target)
    fields = unique_names(payload["fields"], 1, COLUMNS)
    require(fields == targets[target]["key"], "alias_retire", "撤销键须按目标主键完整声明。", table=target)
    value = _typed(payload["value"], fields, _kinds(targets[target]), "alias_retire")
    reason = note(payload["reason"], "alias_retire_reason")
    history = store.alias_history(entry["id"])
    require(history, "alias_none", "该计划没有等价键登记。", status=404)
    latest = history[-1]
    match = next((item for item in latest["entries"] if item["target"] == target
                  and item["fields"] == fields and item["value"] == value), None)
    require(match is not None, "alias_retire", "登记中没有该旧写法。", target=target, value=value)
    require(match["kind"] == "alias" and match.get("status") == "active", "alias_retire",
            "只有仍生效的同义旧键可以撤销。", target=target, value=value, status=match.get("status"))
    generation = latest["generation"] + 1
    entries = [{**item, "status": "retired", "retired_reason": reason} if item is match else item
               for item in latest["entries"]]
    store.add_alias_generation(entry["id"], generation, "retire", reason, entries)
    return {"retired": {"target": target, "fields": fields, "value": value, "reason": reason,
                        "generation": generation}, "aliases": view(store, entry["id"])}
