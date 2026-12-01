import math

from .bounds import MAX_INTEGER, MIN_INTEGER, RISK_BUDGET
from .engine import image_connection
from .errors import require
from .names import quote
from .projection import CANONICAL_INTEGER
from .rows import read_rows
from .wire import scalar

FINDING_LIMIT = 3
CLASS_FOR = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes}


def _hashable(value):
    return tuple(value) if isinstance(value, list) else value

PROOF_TEXT = {
    "literal_validated": "字面值在冻结计划时已逐字验证，目标行无需读取即确定满足类型与必填约束。",
    "source_notnull": "来源列在源目录中带 NOT NULL 且投影为 keep，空值风险由来源约束排除。",
    "strict_integer": "来源为 STRICT INTEGER 列且规则为 integer_text，实际类型由 STRICT 约束保证。",
    "any_storage": "目标列为 ANY 且规则为 keep，ANY 列接受任意存储类型，不存在类型不匹配。",
    "reference_inherited": "源外键与目标外键逐列同序、投影为 keep，来源登记时的引用完整性校验已保证引用成立。",
    "reference_scanned": "父表全部键值已在本次预算内读完，未命中只可能是已实际观察到的违例。",
}


def structural_field_proof(field, origin):
    """无需读取任何行即可成立的字段级零风险依据。"""
    rule = field["from"]
    if "literal" in rule:
        return "literal_validated"
    column, cast = rule["column"], rule["cast"]
    if cast == "keep" and field["kind"] == "ANY":
        return "any_storage"
    if cast == "integer_text" and origin["strict"] and any(
            c["name"] == column and c["declared"] == "INTEGER" for c in origin["columns"]):
        return "strict_integer"
    if cast == "keep" and any(c["name"] == column and c["not_null"] for c in origin["columns"]):
        return "source_notnull"
    return None


def check_value(values, field):
    """对单行判定该字段是否违反目标类型/必填约束，返回错误代码或 None。"""
    rule = field["from"]
    if "literal" in rule:
        value = rule["literal"]
    else:
        value = values[rule["column"]]
    if value is None:
        return "required" if field["required"] else None
    if "literal" in rule or rule["cast"] == "keep":
        if field["kind"] != "ANY" and type(value) is not CLASS_FOR[field["kind"]]:
            return "storage_class"
        return None
    cast = rule["cast"]
    if cast == "integer_text":
        return None if type(value) is int else "cast_integer"
    if cast == "text_integer":
        if type(value) is not str or not CANONICAL_INTEGER.fullmatch(value):
            return "cast_text"
        return None if MIN_INTEGER <= int(value) <= MAX_INTEGER else "cast_range"
    if type(value) is not int:
        return "cast_real"
    real = float(value)
    return None if math.isfinite(real) and int(real) == value else "cast_precision"


def topo_order(targets):
    by_name = {t["name"]: t for t in targets}
    ordered, placed = [], set()

    def visit(name, stack):
        if name in placed or name in stack:  # 引用环回退到声明顺序，父键改用惰性集合
            return
        stack.add(name)
        for ref in by_name[name]["foreign"]:
            visit(ref["table"], stack)
        stack.discard(name)
        if name not in placed:
            placed.add(name)
            ordered.append(name)

    for target in targets:
        visit(target["name"], set())
    ordered.extend(t["name"] for t in targets if t["name"] not in placed)
    return ordered


def source_columns_of(target, target_columns):
    result = []
    for column in target_columns:
        field = next(f for f in target["columns"] if f["name"] == column)
        if "literal" in field["from"]:
            return None
        result.append(field["from"]["column"])
    return result


def inherited_reference(entry, ref, entries_by_name):
    """目标外键是否由来源外键在相同投影下原样继承。"""
    local_source = source_columns_of(entry["target"], ref["columns"])
    if local_source is None:
        return False
    parent_entry = entries_by_name[ref["table"]]
    remote_source = source_columns_of(parent_entry["target"], ref["references"])
    if remote_source is None:
        return False
    parent_origin = parent_entry["origin"]["name"]
    return any(
        sfk["parent"] == parent_origin
        and sfk["columns"] == local_source
        and sfk["references"] == remote_source
        for sfk in entry["origin"]["foreign_keys"])


def probe_index(entry, ref, entries_by_name):
    """父表上能否用来源唯一索引直接定位目标引用键。"""
    parent_entry = entries_by_name[ref["table"]]
    remote_source = source_columns_of(parent_entry["target"], ref["references"])
    if remote_source is None:
        return None
    for index in parent_entry["origin"]["indexes"]:
        if index["unique"] and not index["partial"] and not any(c["expression"] for c in index["columns"]):
            if [c["column"] for c in index["columns"]] == remote_source:
                return parent_entry["origin"], remote_source, index["name"]
    return None


def estimate(store, blueprint, budget):
    require(type(budget) is int and 0 <= budget <= RISK_BUDGET,
            "risk_budget", "读取预算须为 0 到来源行数上限之间的整数。", budget=budget)
    plan = blueprint["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {t["name"]: t for t in cartridge["catalog"]["tables"]}
    spent = 0

    def charge(cost=1):
        nonlocal spent
        spent += cost
        return spent <= budget

    entries = [{"target": t, "origin": origins[t["source"]]} for t in plan["targets"]]
    entries_by_name = {e["target"]["name"]: e for e in entries}
    parent_cache = {}
    table_results = []

    with image_connection(store.image(plan["source"])) as db:
        for name in topo_order(plan["targets"]):
            entry = entries_by_name[name]
            target, origin = entry["target"], entry["origin"]
            columns = [c["name"] for c in origin["columns"]]
            key_positions = [columns.index(k) for k in origin["primary_key"]]

            def key_of(row):
                return tuple(_hashable(scalar(row[i])) for i in key_positions)

            proofs = []
            for field in target["columns"]:
                reason = structural_field_proof(field, origin)
                if reason:
                    proofs.append({"column": field["name"], "reason": reason, "basis": PROOF_TEXT[reason]})

            # 第一类：目标类型与必填约束（单次计费扫描，逐行收集已证实的失败）
            type_failed, type_examples = set(), []
            type_read, type_exhausted = 0, False
            type_structural = all(
                any(p["column"] == f["name"] for p in proofs) for f in target["columns"])
            if not type_structural:
                for row in read_rows(db, origin["name"], columns, origin["primary_key"]):
                    if not charge():
                        type_exhausted = True
                        break
                    type_read += 1
                    values = dict(zip(columns, row))
                    row_bad = False
                    for field in target["columns"]:
                        code = check_value(values, field)
                        if code:
                            row_bad = True
                            if len(type_examples) < FINDING_LIMIT:
                                type_examples.append({"code": code, "column": field["name"],
                                                      "source_key": list(key_of(row))})
                    if row_bad:
                        type_failed.add(key_of(row))
            if type_structural:
                type_status = "zero_structural"
                type_lower = type_upper = 0
                type_unread = 0
            elif type_exhausted:
                type_status = "open"
                type_lower, type_unread = len(type_failed), origin["row_count"] - type_read
                type_upper = type_lower + type_unread
            else:
                type_status = "observed"
                type_lower = type_upper = len(type_failed)
                type_unread = 0

            # 第二类：复合引用
            ref_results = []
            for ref in target["foreign"]:
                local_fields = [next(f for f in target["columns"] if f["name"] == c)
                                for c in ref["columns"]]
                ref_failed, ref_examples, ref_read, ref_exhausted = set(), [], 0, False

                def local_tuple(values):
                    values_out, null_ref = [], False
                    for field in local_fields:
                        value = field["from"]["literal"] if "literal" in field["from"] \
                            else values[field["from"]["column"]]
                        if value is None:
                            null_ref = True
                        values_out.append(value)
                    return values_out, null_ref

                if inherited_reference(entry, ref, entries_by_name):
                    strategy, ref_status = "inherited", "zero_structural"
                    ref_proofs = [{"reason": "reference_inherited", "basis": PROOF_TEXT["reference_inherited"]}]
                else:
                    ref_proofs = []
                    located = probe_index(entry, ref, entries_by_name)
                    if located is not None:
                        parent_origin, remote_source, index_name = located
                        strategy = f"probe:{index_name}"
                        for row in read_rows(db, origin["name"], columns, origin["primary_key"]):
                            if not charge():
                                ref_exhausted = True
                                break
                            ref_read += 1
                            values = dict(zip(columns, row))
                            local_values, null_ref = local_tuple(values)
                            if null_ref:
                                continue
                            predicate = " AND ".join(f"{quote(c)} IS ?" for c in remote_source)
                            hit = db.execute(
                                f"SELECT 1 FROM {quote(parent_origin['name'])} WHERE {predicate} LIMIT 1",
                                local_values).fetchone()
                            if hit is None:
                                ref_failed.add(key_of(row))
                                if len(ref_examples) < FINDING_LIMIT:
                                    ref_examples.append({"code": "foreign_key", "columns": ref["columns"],
                                                          "source_key": list(key_of(row))})
                    else:
                        strategy = "prescan"
                        parent_entry = entries_by_name[ref["table"]]
                        remote_source = source_columns_of(parent_entry["target"], ref["references"])
                        cache_key = (ref["table"], tuple(remote_source))
                        material = parent_cache.get(cache_key)
                        if material is None:
                            p_origin, p_columns = parent_entry["origin"], \
                                [c["name"] for c in parent_entry["origin"]["columns"]]
                            keys, complete = set(), True
                            for prow in read_rows(db, p_origin["name"], p_columns, p_origin["primary_key"]):
                                if not charge():
                                    complete = False
                                    break
                                pvalues = dict(zip(p_columns, prow))
                                keys.add(tuple(pvalues[c] for c in remote_source))
                            material = {"keys": keys, "complete": complete}
                            parent_cache[cache_key] = material
                        if material["complete"]:
                            for row in read_rows(db, origin["name"], columns, origin["primary_key"]):
                                if not charge():
                                    ref_exhausted = True
                                    break
                                ref_read += 1
                                values = dict(zip(columns, row))
                                local_values, null_ref = local_tuple(values)
                                if null_ref:
                                    continue
                                if tuple(local_values) not in material["keys"]:
                                    ref_failed.add(key_of(row))
                                    if len(ref_examples) < FINDING_LIMIT:
                                        ref_examples.append({"code": "foreign_key", "columns": ref["columns"],
                                                              "source_key": list(key_of(row))})
                            if not ref_exhausted:
                                ref_proofs = [{"reason": "reference_scanned",
                                               "basis": PROOF_TEXT["reference_scanned"]}]
                        else:
                            ref_exhausted = True
                    ref_status = "open" if ref_exhausted else "observed"

                if ref_status == "zero_structural":
                    lower = upper = unread = 0
                elif ref_status == "open":
                    lower, unread = len(ref_failed), origin["row_count"] - ref_read
                    upper = lower + unread
                else:
                    lower = upper = len(ref_failed)
                    unread = 0
                ref_results.append({"columns": ref["columns"], "table": ref["table"],
                                    "references": ref["references"], "strategy": strategy,
                                    "status": ref_status, "lower": lower, "upper": upper,
                                    "unread_rows": unread, "rows_read": ref_read,
                                    "examples": ref_examples, "zero_proofs": ref_proofs,
                                    "_failed": ref_failed})

            total = origin["row_count"]
            union_lower = len(type_failed | set().union(*[r["_failed"] for r in ref_results])) \
                if ref_results else len(type_failed)
            open_unread = [u for u in ([type_unread] if type_status == "open" else [])
                           + [r["unread_rows"] for r in ref_results if r["status"] == "open"]]
            if type_status == "zero_structural" and all(r["status"] == "zero_structural" for r in ref_results):
                table_status, union_upper = "zero_structural", 0
            elif open_unread:
                table_status, union_upper = "open", min(total, union_lower + max(open_unread))
            else:
                table_status, union_upper = "observed", union_lower

            table_results.append({
                "target": target["name"], "source": origin["name"], "rows": total,
                "rows_read": type_read, "status": table_status,
                "lower": union_lower, "upper": union_upper,
                "type": {"status": type_status, "lower": type_lower, "upper": type_upper,
                         "unread_rows": type_unread, "examples": type_examples, "zero_proofs": proofs},
                "references": [{k: v for k, v in r.items() if k != "_failed"} for r in ref_results],
            })

    aggregate_lower = sum(r["lower"] for r in table_results)
    aggregate_upper = sum(r["upper"] for r in table_results)
    return {
        "blueprint": blueprint["id"], "budget": budget, "spent": spent,
        "status": "exhausted" if spent > budget else "complete",
        "lower": aggregate_lower, "upper": aggregate_upper,
        "tables": table_results,
        "note": "下界为预算内已实际证实的受影响行数；上界把尚未读取的尾部行计为仍有可能，不代表确定结论。",
    }
