from .drops import matched
from .rows import read_rows


def ledger(db, origins, plan):
    """按来源镜像核算损失：字段值与关系行分列，同一子行被多条规则命中只计一次。"""
    cells = []
    for target in plan["targets"]:
        origin = origins[target["source"]]
        used = {field["from"]["column"] for field in target["columns"] if "column" in field["from"]}
        dropped = [column["name"] for column in origin["columns"] if column["name"] not in used]
        rules = target.get("drop", [])
        lost = {column: 0 for column in dropped}
        hits = [0] * len(rules)
        abandoned = 0
        needed = sorted(set(dropped) | {rule["column"] for rule in rules})
        if needed:
            for row in read_rows(db, origin["name"], needed, origin["primary_key"]):
                values = dict(zip(needed, row))
                struck = [index for index, rule in enumerate(rules) if matched(rule, values)]
                if struck:
                    abandoned += 1
                    for index in struck:
                        hits[index] += 1
                else:
                    for column in dropped:
                        if values[column] is not None:
                            lost[column] += 1
        cells.append({
            "source": origin["name"], "target": target["name"], "omitted": False,
            "dropped_columns": [{"name": column, "values": lost[column]} for column in dropped],
            "field_values": sum(lost.values()),
            "rules": [{**rule, "hits": hits[index]} for index, rule in enumerate(rules)],
            "rows": abandoned, "rows_copied": origin["row_count"] - abandoned,
        })
    for table in plan["omit"]:
        cells.append({"source": table, "target": None, "omitted": True, "dropped_columns": [],
                      "field_values": 0, "rules": [], "rows": origins[table]["row_count"], "rows_copied": 0})
    return {"cells": cells,
            "totals": {"field_values": sum(cell["field_values"] for cell in cells),
                       "rows": sum(cell["rows"] for cell in cells)}}
