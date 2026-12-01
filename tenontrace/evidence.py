"""逐行投影证据：原值如何变成候选值，可下载、可独立复核。"""
from .engine import image_connection
from .errors import require
from .projection import projected
from .rows import read_rows
from .wire import digest, encode, row_key, scalar

SAMPLE_LIMIT = 3
CAST_LABELS = {"integer_text": "整数转文本", "text_integer": "文本转整数", "integer_real": "整数转实数"}
OUTCOME_LABELS = {"kept": "保留原值", "converted": "发生转换", "literal": "字面值"}


def _source_rows(db, origin):
    columns = [f["name"] for f in origin["columns"]]
    rows = []
    for row in read_rows(db, origin["name"], columns, origin["primary_key"]):
        rows.append((dict(zip(columns, row)), [scalar(row[columns.index(key)]) for key in origin["primary_key"]]))
    return rows


def _candidate_rows(db, table):
    columns = [f["name"] for f in table["columns"]]
    positions = [columns.index(key) for key in table["key"]]
    found = {}
    for row in read_rows(db, table["name"], columns, table["key"]):
        found[row_key([row[i] for i in positions])] = dict(zip(columns, row))
    return found


def _select(features, total):
    """确定性抽样：优先覆盖含空值、BLOB 或转换的行，再补足到上限。"""
    chosen = []

    def take(predicate):
        for index in range(total):
            if index not in chosen and predicate(features[index]):
                chosen.append(index)
                if len(chosen) == SAMPLE_LIMIT:
                    return
    if total:
        take(lambda f: f["null"])
    if len(chosen) < SAMPLE_LIMIT and total:
        take(lambda f: f["blob"] or f["converted"])
    if len(chosen) < SAMPLE_LIMIT and total:
        take(lambda f: True)
    return chosen


def _outcome(field, origin_value, candidate_value):
    rule = field["from"]
    if "literal" in rule:
        return "literal"
    if rule.get("cast") == "keep" or origin_value is None:
        return "kept"
    return "converted" if origin_value != candidate_value or type(origin_value) is not type(candidate_value) else "kept"


def build_document(store, entry, source_bytes, candidate_bytes):
    plan = store.blueprint(entry["blueprint"])["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    coverage = {"tables": 0, "composite_key_tables": 0, "source_rows": 0, "selected_rows": 0,
                "null_cells": 0, "blob_cells": 0, "converted_cells": 0, "kept_cells": 0, "literal_cells": 0,
                "casts": [], "cases": []}
    tables = []
    with image_connection(source_bytes) as source, image_connection(candidate_bytes) as candidate:
        for table in plan["targets"]:
            origin = origins[table["source"]]
            sources = _source_rows(source, origin)
            candidates = _candidate_rows(candidate, table)
            require(len(sources) == len(candidates), "evidence_rows", "证据行数与候选不一致。", table=table["name"])
            features = []
            for values, _ in sources:
                nulls = blobs = converted = 0
                for field in table["columns"]:
                    rule = field["from"]
                    if "literal" in rule:
                        continue
                    raw = values[rule["column"]]
                    if raw is None:
                        nulls += 1
                    elif type(raw) is bytes:
                        blobs += 1
                    elif rule.get("cast") != "keep":
                        converted += 1
                features.append({"null": nulls, "blob": blobs, "converted": converted})
            picked = _select(features, len(sources))
            rows = []
            for index in picked:
                values, source_key = sources[index]
                product = [projected(field, values, key=field["name"] in table["key"]) for field in table["columns"]]
                key_positions = [table["columns"].index(next(f for f in table["columns"] if f["name"] == key))
                                 for key in table["key"]]
                actual = candidates[row_key([product[i] for i in key_positions])]
                require(actual is not None, "evidence_key", "候选缺少对应的复合键行。", table=table["name"])
                cells = []
                for field, candidate_value in zip(table["columns"], product):
                    rule = field["from"]
                    require(actual[field["name"]] == candidate_value,
                            "evidence_value", "候选重读值与投影结果不一致。", table=table["name"], column=field["name"])
                    if "literal" in rule:
                        origin_cell, outcome = None, "literal"
                        origin_value = None
                    else:
                        origin_value = values[rule["column"]]
                        origin_cell = scalar(origin_value)
                        outcome = _outcome(field, origin_value, candidate_value)
                        if origin_value is None:
                            coverage["null_cells"] += 1
                        elif type(origin_value) is bytes:
                            coverage["blob_cells"] += 1
                    cells.append({"target": field["name"], "kind": field["kind"], "outcome": outcome,
                                  "origin": origin_cell,
                                  "rule": {"literal": rule["literal"]} if "literal" in rule
                                  else {"column": rule["column"], "cast": rule["cast"]},
                                  "candidate": scalar(candidate_value)})
                    coverage[f"{outcome}_cells"] += 1
                rows.append({"source_key": source_key, "cells": cells})
            tables.append({"source": table["source"], "target": table["name"],
                           "key": table["key"], "source_key_columns": origin["primary_key"],
                           "source_rows": len(sources), "selected_rows": len(rows), "rows": rows})
            coverage["tables"] += 1
            coverage["source_rows"] += len(sources)
            coverage["selected_rows"] += len(rows)
            if len(origin["primary_key"]) > 1:
                coverage["composite_key_tables"] += 1
            for field in table["columns"]:
                rule = field["from"]
                if "column" in rule and rule["cast"] != "keep":
                    coverage["casts"].append({"target": field["name"], "cast": rule["cast"],
                                              "label": CAST_LABELS[rule["cast"]]})
    if coverage["null_cells"]:
        coverage["cases"].append("空值单元格")
    if coverage["blob_cells"]:
        coverage["cases"].append("BLOB 二进制单元格")
    if coverage["converted_cells"]:
        coverage["cases"].append("原值发生转换的单元格")
    coverage["cases"].append("保留原值（含复合键）的单元格")
    document = {
        "format": 1,
        "rehearsal": entry["id"],
        "blueprint": entry["blueprint"],
        "source": plan["source"],
        "candidate": entry["candidate"],
        "selection": f"每张目标表按来源主键排序后抽取至多 {SAMPLE_LIMIT} 行，优先含空值、BLOB 或转换规则的行。",
        "coverage": coverage,
        "tables": tables,
    }
    document["projection_sha256"] = digest(encode(document).encode())
    return document


def verify(store, entry, document):
    receipt = entry["receipt"]
    require(receipt["status"] == "passed", "evidence_blocked", "阻塞演练没有投影证据。")
    require(document["candidate"] == receipt["candidate"] and document["source"] == receipt["source"],
            "evidence_binding", "证据绑定的来源或候选与凭证不一致。")
    require(digest(encode({k: v for k, v in document.items() if k != "projection_sha256"}).encode())
            == document["projection_sha256"], "evidence_digest", "投影证据摘要不匹配，文档已被改动。")
    source_bytes = store.image(document["source"])
    candidate_bytes = store.image(document["candidate"])
    plan = store.blueprint(entry["blueprint"])["plan"]
    origins = {table["name"]: table for table in store.cartridge(plan["source"])["catalog"]["tables"]}
    mismatches, checked_rows, checked_cells = [], 0, 0
    with image_connection(source_bytes) as source, image_connection(candidate_bytes) as candidate:
        for section in document["tables"]:
            table = next(t for t in plan["targets"] if t["name"] == section["target"])
            origin = origins[table["source"]]
            sources = _source_rows(source, origin)
            candidates = _candidate_rows(candidate, table)
            by_key = {encode(key): values for values, key in sources}
            for row in section["rows"]:
                checked_rows += 1
                values = by_key.get(encode(row["source_key"]))
                if values is None:
                    mismatches.append({"table": section["target"], "source_key": row["source_key"], "reason": "来源中找不到该复合键行"})
                    continue
                product = [projected(field, values, key=field["name"] in table["key"]) for field in table["columns"]]
                key_positions = [table["columns"].index(next(f for f in table["columns"] if f["name"] == key))
                                 for key in table["key"]]
                actual = candidates.get(row_key([product[i] for i in key_positions]))
                if actual is None:
                    mismatches.append({"table": section["target"], "source_key": row["source_key"], "reason": "候选中找不到对应行"})
                    continue
                for cell in row["cells"]:
                    checked_cells += 1
                    field = next(f for f in table["columns"] if f["name"] == cell["target"])
                    if "literal" in field["from"]:
                        origin_value = None
                    else:
                        origin_value = values[field["from"]["column"]]
                        if scalar(origin_value) != cell["origin"]:
                            mismatches.append({"table": section["target"], "column": cell["target"], "reason": "原值与证据记录不符"})
                    if scalar(product[table["columns"].index(field)]) != cell["candidate"]:
                        mismatches.append({"table": section["target"], "column": cell["target"], "reason": "候选值与证据记录不符"})
                    elif actual[cell["target"]] != product[table["columns"].index(field)]:
                        mismatches.append({"table": section["target"], "column": cell["target"], "reason": "候选库重读值与证据不符"})
                    expected_outcome = _outcome(field, origin_value, product[table["columns"].index(field)])
                    if expected_outcome != cell["outcome"]:
                        mismatches.append({"table": section["target"], "column": cell["target"], "reason": "转换结论与证据标注不符"})
    return {"status": "matched" if not mismatches else "mismatch",
            "projection_sha256": document["projection_sha256"],
            "checked_rows": checked_rows, "checked_cells": checked_cells,
            "mismatches": mismatches[:10], "outcomes": OUTCOME_LABELS}
