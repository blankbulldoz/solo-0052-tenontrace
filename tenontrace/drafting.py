"""从已登记来源的目录事实与实际样本提出冻结计划草案。

建议分两类：

* ``constraint`` —— 仅依据来源结构约束（声明主键、NOT NULL、STRICT、外键、普通索引），
  不依赖任何具体行，受来源资格保证，对后续批次恒成立。
* ``observed`` —— 依据当前批次的实际行归纳，只在已观察的批次上成立。被下一份输入
  推翻时状态转为 ``contradicted``，并给出可定位到源键的反例；仍未被覆盖的歧义保留
  为 ``inconclusive``，需与下一份输入复核。

本模块只产草案与复核结论，从不改写已冻结的计划；冻结仍走 ``blueprints.prepare``。
"""
import hashlib

from .bounds import TABLES
from .engine import image_connection
from .errors import require
from .names import label
from .projection import CANONICAL_INTEGER
from .rows import read_rows
from .shapes import array, choice, object_fields
from .wire import encode, scalar

AFFINITY_KIND = {"INTEGER": "INTEGER", "REAL": "REAL", "TEXT": "TEXT", "BLOB": "BLOB", "": "ANY"}
CLASS_KIND = {"int": "INTEGER", "float": "REAL", "str": "TEXT", "bytes": "BLOB"}
EVIDENCE_LIMIT = 8
DECISIONS = {"accept", "defer", "reject"}
BASIS = {"constraint", "observed"}
RULES = {
    "column_kind", "column_cast", "required", "unique_value",
    "primary_key", "foreign_key", "index", "coverage",
}


def structure_signature(tables):
    """结构相同判定只看目录结构，不看行内容。"""
    shape = [{"name": t["name"],
              "columns": [(c["name"], c["declared"], c["not_null"], c["pk_position"]) for c in t["columns"]],
              "primary_key": t["primary_key"], "strict": t["strict"], "without_rowid": t["without_rowid"],
              "indexes": [(i["name"], i["unique"], i["partial"],
                           tuple((col["column"], col["expression"]) for col in i["columns"]))
                          for i in t["indexes"]],
              "foreign_keys": [(f["parent"], tuple(f["columns"]), tuple(f["references"]))
                               for f in t["foreign_keys"]]}
             for t in sorted(tables, key=lambda t: t["name"])]
    return encode(shape)


def _entry(suggestion_id, table, rule, basis, state, *, subject=None, detail=None,
           evidence=None, counterexamples=None, decision="pending"):
    return {"id": suggestion_id, "table": table, "subject": subject, "rule": rule,
            "basis": basis, "state": state, "detail": detail or {},
            "evidence": evidence or [], "counterexamples": counterexamples or [],
            "decision": decision}


def _key_of(row, key_positions):
    return [scalar(row[i]) for i in key_positions]


def _take(records):
    return records[:EVIDENCE_LIMIT]


def scan_table(db, table):
    """单遍扫描一张源表，归纳每列的存储类、空值、取值与重复情况。"""
    columns = table["columns"]
    names = [c["name"] for c in columns]
    key_positions = [names.index(key) for key in table["primary_key"]]
    profile = {column["name"]: {"classes": set(), "nulls": 0, "non_canonical_text": [],
                                "values": {}, "rows": 0} for column in columns}
    total = 0
    for row in read_rows(db, table["name"], names, table["primary_key"]):
        total += 1
        for position, column in enumerate(columns):
            value = row[position]
            item = profile[column["name"]]
            item["rows"] += 1
            if value is None:
                item["nulls"] += 1
                continue
            kind = type(value)
            item["classes"].add(kind)
            if kind is str and not CANONICAL_INTEGER.fullmatch(value) \
                    and len(item["non_canonical_text"]) < EVIDENCE_LIMIT:
                item["non_canonical_text"].append({"source_key": _key_of(row, key_positions), "value": value})
            if kind in (str, int, float, bytes):
                fingerprint = encode(scalar(value))
                bucket = item["values"].setdefault(fingerprint, {"value": scalar(value), "keys": []})
                if len(bucket["keys"]) < EVIDENCE_LIMIT:
                    bucket["keys"].append(_key_of(row, key_positions))
    return {"total": total, "columns": profile, "key_positions": key_positions}


def _observed_kind(column, profile):
    item = profile[column["name"]]
    classes = item["classes"]
    if not classes:
        return None, "inconclusive"
    if len(classes) == 1:
        return CLASS_KIND[next(iter(classes)).__name__], "supported"
    return None, "contradicted"


def _class_counterexamples(db, table, column_name, profile):
    names = [c["name"] for c in table["columns"]]
    position = names.index(column_name)
    seen, result = set(), []
    for row in read_rows(db, table["name"], names, table["primary_key"]):
        value = row[position]
        if value is None:
            continue
        marker = (type(value).__name__, encode(scalar(value)))
        if marker in seen:
            continue
        seen.add(marker)
        result.append({"source_key": _key_of(row, profile["key_positions"]),
                       "storage_class": type(value).__name__, "value": scalar(value)})
        if len(result) >= EVIDENCE_LIMIT:
            break
    return result


def _null_counterexamples(db, table, column_name, profile):
    names = [c["name"] for c in table["columns"]]
    position = names.index(column_name)
    result = []
    for row in read_rows(db, table["name"], names, table["primary_key"]):
        if row[position] is None:
            result.append({"source_key": _key_of(row, profile["key_positions"])})
            if len(result) >= EVIDENCE_LIMIT:
                break
    return result


def _propose_table(db, catalog_table, scan):
    """对一张表分别给出结构保证建议和本批次归纳建议。"""
    suggestions = []
    table = catalog_table["name"]
    profile = scan["columns"]
    strict = catalog_table["strict"]

    # 受约束保证的建议 -----------------------------------------------------
    suggestions.append(_entry(f"{table}:primary_key", table, "primary_key", "constraint", "guaranteed",
                              subject=",".join(catalog_table["primary_key"]),
                              detail={"key": catalog_table["primary_key"]},
                              evidence=[{"source": "catalog.primary_key"}]))
    for column in catalog_table["columns"]:
        kind = AFFINITY_KIND[column["declared"]]
        if strict:
            state, reason = "guaranteed", "strict"
        else:
            state, reason = "advisory", "affinity"
        suggestions.append(_entry(f"{table}:{column['name']}:column_kind", table, "column_kind",
                                  "constraint", state, subject=column["name"],
                                  detail={"column": column["name"], "kind": kind, "reason": reason,
                                          "declared": column["declared"] or None},
                                  evidence=[{"source": "pragma_table_xinfo", "strict": strict}]))
        if column["not_null"]:
            suggestions.append(_entry(f"{table}:{column['name']}:required", table, "required",
                                      "constraint", "guaranteed", subject=column["name"],
                                      detail={"column": column["name"], "required": True},
                                      evidence=[{"source": "pragma_table_xinfo.not_null"}]))
    for index in catalog_table["indexes"]:
        if index["partial"] or any(col["expression"] for col in index["columns"]):
            suggestions.append(_entry(f"{table}:{index['name']}:index", table, "index",
                                      "constraint", "unsupported", subject=index["name"],
                                      detail={"index": index["name"], "reason": "partial_or_expression"},
                                      evidence=[{"source": "pragma_index_list"}]))
        elif index["origin"] in {"pk", "u"} and index["name"].startswith("sqlite_autoindex"):
            # 主键自动索引由目标 PRIMARY KEY 重建，不能作为普通索引重复声明。
            suggestions.append(_entry(f"{table}:{index['name']}:index", table, "index",
                                      "constraint", "covered_by_key", subject=index["name"],
                                      detail={"index": index["name"], "reason": "primary_key_autoindex"},
                                      evidence=[{"source": "pragma_index_list"}]))
        else:
            suggestions.append(_entry(f"{table}:{index['name']}:index", table, "index",
                                      "constraint", "guaranteed", subject=index["name"],
                                      detail={"index": index["name"], "unique": index["unique"],
                                              "columns": [col["column"] for col in index["columns"]]},
                                      evidence=[{"source": "pragma_index_list"}]))
    for ref in catalog_table["foreign_keys"]:
        suggestions.append(_entry(f"{table}:fk:{ref['id']}", table, "foreign_key", "constraint",
                                  "guaranteed", subject=",".join(ref["columns"]),
                                  detail={"columns": ref["columns"], "parent": ref["parent"],
                                          "references": ref["references"]},
                                  evidence=[{"source": "pragma_foreign_key_list"}]))
    suggestions.append(_entry(f"{table}:coverage", table, "coverage", "constraint", "guaranteed",
                              detail={"projected": True}, evidence=[{"source": "catalog.tables"}]))

    # 仅本批次数据成立的归纳建议 ------------------------------------------
    for column in catalog_table["columns"]:
        item = profile[column["name"]]
        kind, state = _observed_kind(column, profile)
        counterexamples = []
        detail = {"column": column["name"], "observed_kind": kind,
                  "classes": sorted(cls.__name__ for cls in item["classes"])}
        if state == "supported":
            detail["evidence_rows"] = scan["total"]
        elif state == "contradicted":
            counterexamples = _class_counterexamples(db, catalog_table, column["name"], scan)
        suggestions.append(_entry(f"{table}:{column['name']}:column_kind:observed", table, "column_kind",
                                  "observed", state, subject=column["name"], detail=detail,
                                  evidence=[{"source": "rows", "rows": scan["total"]}],
                                  counterexamples=counterexamples))

        # 文本列全部为规范十进制整数时，才提出 text_integer 转换建议；
        # 出现前导零等非规范写法时该归纳被推翻，并把反例定位到源键。
        if column["declared"] == "TEXT" or str in item["classes"]:
            text_values = [bucket for bucket in item["values"].values()
                           if type(bucket["value"][1]) is str]
            if text_values:
                canonical = all(CANONICAL_INTEGER.fullmatch(bucket["value"][1]) for bucket in text_values)
                cast_state = "supported" if canonical else "contradicted"
                suggestions.append(_entry(
                    f"{table}:{column['name']}:column_cast", table, "column_cast", "observed", cast_state,
                    subject=column["name"],
                    detail={"column": column["name"], "cast": "text_integer", "target_kind": "INTEGER",
                            "plausible": canonical},
                    evidence=[{"source": "rows", "distinct_text": len(text_values)}],
                    counterexamples=_take([{"source_key": record["source_key"], "value": record["value"]}
                                           for record in item["non_canonical_text"]])))

        # 可空列在本批次无空值 -> 目标必填建议
        if not column["not_null"]:
            if scan["total"] == 0:
                null_state = "inconclusive"
            elif item["nulls"] == 0:
                null_state = "supported"
            else:
                null_state = "contradicted"
            null_examples = _null_counterexamples(db, catalog_table, column["name"], scan) \
                if null_state == "contradicted" else []
            suggestions.append(_entry(
                f"{table}:{column['name']}:required:observed", table, "required", "observed", null_state,
                subject=column["name"], detail={"column": column["name"], "required": True, "nulls": item["nulls"]},
                evidence=[{"source": "rows", "rows": scan["total"]}],
                counterexamples=null_examples))

        # 非键列在本批次取值唯一 -> 唯一索引建议
        if column["pk_position"] == 0:
            duplicates = [bucket for bucket in item["values"].values() if len(bucket["keys"]) > 1]
            if duplicates:
                unique_state = "contradicted"
            elif scan["total"] > 0 and item["nulls"] == 0:
                unique_state = "supported"
            else:
                unique_state = "inconclusive"
            dup_examples = _take([{"source_key": key, "value": bucket["value"]}
                                  for bucket in duplicates for key in bucket["keys"]])
            suggestions.append(_entry(
                f"{table}:{column['name']}:unique_value", table, "unique_value", "observed", unique_state,
                subject=column["name"],
                detail={"column": column["name"], "index_name": unique_index_name(table, column["name"])},
                evidence=[{"source": "rows", "distinct": len(item["values"]), "rows": scan["total"]}],
                counterexamples=dup_examples))
    return suggestions


def unique_index_name(table_name, column_name):
    candidate = f"uq_{table_name}_{column_name}"
    if len(candidate) <= 40:
        return candidate
    # 标识符上限 40 字符；超长时用稳定短哈希收尾，仍保持小写 ASCII。
    digest = hashlib.sha256(encode([table_name, column_name])).hexdigest()[:8]
    return f"uq_{table_name[:14]}_{column_name[:14]}_{digest}"


def derive(store, identity, payload):
    object_fields(payload, (), ("title", "prior", "decisions"))
    cartridge = store.cartridge(identity)
    catalog_tables = cartridge["catalog"]["tables"]
    require(len(catalog_tables) <= TABLES, "table_budget", "来源表数超出工作台上限。")
    title = label(payload["title"]) if payload.get("title") is not None else f"草案 · {cartridge['title']}"
    prior = validate_prior(payload.get("prior"))
    decisions = validate_decisions(payload.get("decisions", {}))

    with image_connection(store.image(identity)) as db:
        scans = {table["name"]: scan_table(db, table) for table in catalog_tables}
        fresh = [suggestion for table in catalog_tables
                 for suggestion in _propose_table(db, table, scans[table["name"]])]

    fresh_by_id = {item["id"]: item for item in fresh}
    invalidated = []
    if prior is not None:
        require(prior["structure"] == structure_signature(catalog_tables), "draft_structure",
                "草案复核要求两份来源结构相同。", prior_source=prior["source"], source=identity)
        reconcile(prior, fresh_by_id)
        explicit = set(decisions)
        # 本请求显式给出的 accept 仍按严格语义：不允许直接接受已被推翻的归纳。
        for suggestion_id in explicit:
            require(suggestion_id in fresh_by_id, "draft_decision", "决定引用了不存在的建议。",
                    suggestion=suggestion_id)
            item = fresh_by_id[suggestion_id]
            if decisions[suggestion_id] == "accept" and item["basis"] == "observed" \
                    and item["state"] == "contradicted":
                require(False, "draft_accept", "仅可接受受约束保证或当前批次仍成立的建议。",
                        suggestion=suggestion_id, state=item["state"])
        carry_decisions(prior, decisions, fresh_by_id)
        invalidated = apply_decisions(decisions, fresh_by_id, carried=True)
    else:
        apply_decisions(decisions, fresh_by_id, carried=False)
    plan = build_plan(identity, title, catalog_tables, fresh_by_id)
    return envelope(cartridge, title, catalog_tables, fresh, prior, decisions, plan, invalidated)


def reconcile(prior, fresh_by_id):
    previous = {item["id"]: item for item in prior["suggestions"]}
    for suggestion_id, item in fresh_by_id.items():
        old = previous.get(suggestion_id)
        if old is None or old["basis"] != "observed":
            continue
        if item["state"] == "contradicted" or old["state"] == "contradicted":
            item["state"] = "contradicted"
        elif item["state"] == "supported" and old["state"] == "supported":
            item["state"] = "supported"
        else:
            item["state"] = "inconclusive"
        item["evidence"] = old["evidence"] + item["evidence"]
        if old["counterexamples"]:
            item["counterexamples"] = (old["counterexamples"] + item["counterexamples"])[:EVIDENCE_LIMIT]


def carry_decisions(prior, decisions, fresh_by_id):
    if prior is None:
        return
    for item in prior["suggestions"]:
        if item["decision"] != "pending" and item["id"] in fresh_by_id and item["id"] not in decisions:
            decisions[item["id"]] = item["decision"]


def apply_decisions(decisions, fresh_by_id, *, carried):
    invalidated = []
    for suggestion_id, verdict in decisions.items():
        require(suggestion_id in fresh_by_id, "draft_decision", "决定引用了不存在的建议。",
                suggestion=suggestion_id)
        item = fresh_by_id[suggestion_id]
        if verdict == "accept" and item["basis"] == "observed" and item["state"] == "contradicted":
            if carried:
                # 跨批复核：旧 accept 被新反例推翻，降级为待复核并登记，而不是整单失败。
                item["decision"] = "pending"
                decisions[suggestion_id] = "pending"
                invalidated.append(suggestion_id)
                continue
            require(False, "draft_accept", "仅可接受受约束保证或当前批次仍成立的建议。",
                    suggestion=suggestion_id, state=item["state"])
        item["decision"] = verdict
        if verdict == "accept":
            require(item["basis"] == "constraint" or item["state"] in {"supported", "guaranteed", "advisory"},
                    "draft_accept", "仅可接受受约束保证或当前批次仍成立的建议。",
                    suggestion=suggestion_id, state=item["state"])
    return invalidated


def validate_prior(value):
    if value is None:
        return None
    object_fields(value, ("source", "structure", "suggestions"),
                  ("title", "decisions", "plan", "review", "pending_recheck",
                   "contradicted", "invalidated_accepts"))
    require(isinstance(value["structure"], str) and value["structure"],
            "draft_prior", "前序草案缺少结构指纹。")
    for item in array(value["suggestions"], 1, TABLES * 40):
        object_fields(item, ("id", "table", "rule", "basis", "state", "decision"),
                      ("subject", "detail", "evidence", "counterexamples"))
        require(item["basis"] in BASIS and item["rule"] in RULES, "draft_prior", "前序建议类型不受支持。")
    return value


def validate_decisions(value):
    require(isinstance(value, dict), "fields", "决定须为以建议编号为键的对象。")
    return {suggestion_id: choice(verdict, DECISIONS) for suggestion_id, verdict in value.items()}


def build_plan(identity, title, catalog_tables, suggestions):
    """把被接受且仍成立的建议组装成可直接 POST /api/blueprints 的计划。"""
    targets, omitted = [], []
    for table in catalog_tables:
        table_name = table["name"]
        mine = [item for item in suggestions.values() if item["table"] == table_name]
        coverage = next(item for item in mine if item["rule"] == "coverage")
        if coverage["decision"] == "reject":
            omitted.append(table_name)
            continue
        columns, target_indexes = [], []
        for column in table["columns"]:
            kind_suggestion = pick(mine, f"{table_name}:{column['name']}:column_kind:observed")
            constraint_kind = pick(mine, f"{table_name}:{column['name']}:column_kind")
            cast_suggestion = pick(mine, f"{table_name}:{column['name']}:column_cast")
            required_suggestion = pick(mine, f"{table_name}:{column['name']}:required:observed")
            constraint_required = pick(mine, f"{table_name}:{column['name']}:required")
            kind = constraint_kind["detail"]["kind"]
            projection = {"column": column["name"], "cast": "keep"}
            if cast_suggestion is not None and cast_suggestion["decision"] == "accept":
                kind = "INTEGER"
                projection = {"column": column["name"], "cast": "text_integer"}
            elif kind_suggestion is not None and kind_suggestion["decision"] == "accept":
                kind = kind_suggestion["detail"]["observed_kind"] or kind
            field = {"name": column["name"], "kind": kind, "from": projection}
            required = constraint_required is not None or (
                required_suggestion is not None and required_suggestion["decision"] == "accept")
            if required:
                field["required"] = True
            columns.append(field)
        key = next(item for item in mine if item["rule"] == "primary_key")["detail"]["key"]
        for item in mine:
            if item["rule"] == "index" and item["state"] == "guaranteed" and item["decision"] != "reject":
                target_indexes.append({"name": item["detail"]["index"],
                                       "columns": item["detail"]["columns"],
                                       "unique": item["detail"]["unique"]})
            if item["rule"] == "unique_value" and item["decision"] == "accept":
                target_indexes.append({"name": item["detail"]["index_name"],
                                       "columns": [item["detail"]["column"]], "unique": True})
        foreign = [{"columns": item["detail"]["columns"], "table": item["detail"]["parent"],
                    "references": item["detail"]["references"]}
                   for item in mine if item["rule"] == "foreign_key" and item["decision"] != "reject"]
        targets.append({"name": table_name, "source": table_name, "columns": columns,
                        "key": key, "indexes": target_indexes, "foreign": foreign})
    return {"source": identity, "title": title, "targets": targets, "omit": omitted}


def pick(items, suggestion_id):
    return next((item for item in items if item["id"] == suggestion_id), None)


def envelope(cartridge, title, catalog_tables, suggestions, prior, decisions, plan, invalidated=None):
    invalidated = invalidated or []
    pending = [item["id"] for item in suggestions
               if item["basis"] == "observed" and item["state"] != "contradicted"
               and item["decision"] == "pending"]
    contradicted = [{"id": item["id"], "table": item["table"], "subject": item["subject"],
                     "counterexamples": item["counterexamples"]}
                    for item in suggestions if item["state"] == "contradicted"]
    review = None
    if prior is not None:
        review = {"prior_source": prior["source"], "same_structure": True,
                  "confirmed": [item["id"] for item in suggestions
                                if item["basis"] == "observed" and item["state"] == "supported"],
                  "contradicted": [item["id"] for item in suggestions if item["state"] == "contradicted"],
                  "inconclusive": [item["id"] for item in suggestions
                                   if item["basis"] == "observed" and item["state"] == "inconclusive"],
                  "invalidated_accepts": invalidated}
    return {
        "source": cartridge["digest"], "title": title,
        "structure": structure_signature(catalog_tables),
        "suggestions": sorted(suggestions, key=lambda item: item["id"]),
        "decisions": dict(sorted(decisions.items())),
        "plan": plan,
        "review": review,
        "pending_recheck": pending,
        "contradicted": contradicted,
        "invalidated_accepts": invalidated,
    }
