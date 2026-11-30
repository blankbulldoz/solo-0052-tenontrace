"""把旧结构保证与目标 DDL 的实际承接能力逐表对账。

每条源保证有三种结局：
- preserved：目标 DDL 原样重建，引擎也确认支持，保证继续有效；
- waived：计划显式放弃（物化生成列、不建部分索引），需要显式接受并登记；
- blocked：计划与来源不一致或引擎不支持，且没有对应的显式放弃，演练必须阻塞。
"""
from .legacy_capabilities import evaluate_generated, evaluate_index

WAIVING_CODES = {
    "partial_unique_dropped",
    "partial_index_unsupported",
    "partial_predicate_untranslatable",
    "partial_predicate_dropped_column",
    "generated_recompute_dropped",
    "generated_columns_unsupported",
    "generated_expression_unavailable",
}


def guarantee_review(target, origin, capabilities, accepted):
    review = {"preserved": [], "waived": [], "blocked": []}
    review["indexes"] = index_guarantees(target, origin, capabilities, accepted)
    review["columns"] = generated_guarantees(target, origin, capabilities, accepted)
    for group in review["indexes"] + review["columns"]:
        review[group["outcome"]].append(group)
    return review


def index_guarantees(target, origin, capabilities, accepted):
    target_by_name = {index["name"]: index for index in target["indexes"]}
    results = []
    for source_index in origin["indexes"]:
        if not (source_index["partial"] and source_index["unique"]):
            continue
        target_index = target_by_name.get(source_index["name"])
        verdict = evaluate_index(source_index, {c["name"] for c in target["columns"]})
        if not verdict["preserved"]:
            waiver = verdict["waiver"]
            results.append(decision(waiver["code"], accepted,
                                    object_type="index", object_name=source_index["name"],
                                    guarantee="部分唯一索引的谓词级唯一性", detail=waiver))
            continue
        if target_index is None:
            results.append(decision("partial_unique_dropped", accepted,
                                    object_type="index", object_name=source_index["name"],
                                    guarantee="部分唯一索引的谓词级唯一性",
                                    detail={"source_index": source_index["name"]}))
            continue
        if "where" not in target_index or target_index["where"] != verdict["predicate"]:
            results.append({"outcome": "blocked", "code": "partial_predicate_mismatch",
                            "object_type": "index", "object_name": source_index["name"],
                            "guarantee": "部分唯一索引的谓词级唯一性",
                            "detail": {"expected": verdict["predicate"], "planned": target_index.get("where")}})
            continue
        if not capabilities.supports("partial_indexes"):
            results.append(decision("partial_index_unsupported", accepted,
                                    object_type="index", object_name=source_index["name"],
                                    guarantee="部分唯一索引的谓词级唯一性",
                                    detail={"engine": "目标引擎不支持 STRICT 部分索引"}))
            continue
        results.append({"outcome": "preserved", "code": "partial_unique_preserved",
                        "object_type": "index", "object_name": source_index["name"],
                        "guarantee": "部分唯一索引的谓词级唯一性",
                        "detail": {"predicate": verdict["predicate"]}})
    return results


def generated_guarantees(target, origin, capabilities, accepted):
    target_by_source = {}
    for field in target["columns"]:
        if "column" in field["from"]:
            target_by_source[field["from"]["column"]] = field
    results = []
    for source_column in origin["columns"]:
        generated = source_column.get("generated")
        if not generated:
            continue
        target_field = target_by_source.get(source_column["name"])
        if target_field is None:
            results.append(decision("generated_recompute_dropped", accepted,
                                    object_type="column", object_name=source_column["name"],
                                    guarantee="生成列在插入和更新后的自动重算",
                                    detail={"source_column": source_column["name"]}))
            continue
        directive = target_field.get("generated")
        if directive is None or directive["strategy"] == "materialize":
            results.append(decision("generated_recompute_dropped", accepted,
                                    object_type="column", object_name=source_column["name"],
                                    guarantee="生成列在插入和更新后的自动重算",
                                    detail={"strategy": (directive or {}).get("strategy", "materialize")}))
            continue
        verdict = evaluate_generated(source_column)
        if not verdict["preserved"]:
            results.append(decision(verdict["waiver"]["code"], accepted,
                                    object_type="column", object_name=source_column["name"],
                                    guarantee="生成列在插入和更新后的自动重算",
                                    detail=verdict["waiver"]))
            continue
        if not capabilities.supports("generated_columns"):
            results.append(decision("generated_columns_unsupported", accepted,
                                    object_type="column", object_name=source_column["name"],
                                    guarantee="生成列在插入和更新后的自动重算",
                                    detail={"engine": "目标引擎不支持 STRICT 生成列"}))
            continue
        results.append({"outcome": "preserved", "code": "generated_preserved",
                        "object_type": "column", "object_name": source_column["name"],
                        "guarantee": "生成列在插入和更新后的自动重算",
                        "detail": {"mode": directive["mode"], "expression": directive["expression"]}})
    return results


def decision(code, accepted, *, object_type, object_name, guarantee, detail):
    outcome = "waived" if code in accepted else "blocked"
    return {"outcome": outcome, "code": code, "object_type": object_type,
            "object_name": object_name, "guarantee": guarantee, "detail": detail}


def unresolved(review):
    return [entry for entry in review["blocked"]]


def unused_acceptances(plan, reviews):
    used = {entry["code"] for review in reviews for entry in review["waived"]}
    return sorted(set(plan.get("accept_waivings", [])) - used)
