from .errors import DomainError
from .projection import CANONICAL_INTEGER, RECOVER_CAST, converted
from .wire import scalar

EXAMPLES = 5


def changes(sources, plan, read=None):
    mapped = []
    for target in plan["targets"]:
        origin = sources[target["source"]]
        columns = {f["name"]: f for f in origin["columns"]}
        used = {f["from"]["column"] for f in target["columns"] if "column" in f["from"]}
        projected_key = [next(f for f in target["columns"] if f["name"] == key)["from"] for key in target["key"]]
        mapped.append({
            "source": origin["name"], "target": target["name"], "rows": origin["row_count"],
            "dropped_columns": sorted(columns.keys() - used),
            "key_changes": projected_key != [{"column": c, "cast": "keep"} for c in origin["primary_key"]],
            "casts": [{"target": f["name"], "from": f["from"]} for f in target["columns"]
                      if f["from"].get("cast") not in {None, "keep"}],
            "source_indexes": len(origin["indexes"]), "target_indexes": len(target["indexes"]),
            "source_references": len(origin["foreign_keys"]), "target_references": len(target["foreign"]),
            "cast_review": cast_review(target, origin, read),
        })
    omitted = [{"name": n, "rows": sources[n]["row_count"]} for n in plan["omit"]]
    return {"tables": mapped, "omitted": omitted, "rows_copied": sum(t["rows"] for t in mapped),
            "rows_omitted": sum(t["rows"] for t in omitted)}


def cast_review(target, origin, read):
    fields = [f for f in target["columns"] if f["from"].get("cast") == RECOVER_CAST]
    if read is None or not fields:
        return []
    return [review_field(target, field, origin, read) for field in fields]


def review_field(target, field, origin, read):
    columns, rows = read(origin["name"])
    source_pos = columns.index(field["from"]["column"])
    key_pos = [columns.index(key) for key in origin["primary_key"]]
    by_name = {f["name"]: f for f in target["columns"]}
    keysets = [keyset for keyset in [target["key"]] + [i["columns"] for i in target["indexes"] if i["unique"]]
               if field["name"] in keyset]
    canonical = recovered = invalid_count = 0
    invalid = []
    seen = {}
    for row in rows:
        text = row[source_pos]
        if text is None:
            continue
        try:
            number = converted(text, RECOVER_CAST)
        except DomainError:
            invalid_count += 1
            if len(invalid) < EXAMPLES:
                invalid.append({"key": [scalar(row[i]) for i in key_pos], "value": scalar(text)})
            continue
        if CANONICAL_INTEGER.fullmatch(text):
            canonical += 1
        else:
            recovered += 1
        for index, keyset in enumerate(keysets):
            parts = []
            for member in keyset:
                if member == field["name"]:
                    parts.append(number)
                    continue
                rule = by_name[member]["from"]
                if "literal" in rule:
                    parts.append(rule["literal"])
                    continue
                try:
                    parts.append(converted(row[columns.index(rule["column"])], rule["cast"]))
                except DomainError:
                    break
            else:
                seen.setdefault((index, tuple(parts)), set()).add(text)
    collisions = []
    for index, keyset in enumerate(keysets):
        for (marker, parts), texts in seen.items():
            if marker == index and len(texts) > 1:
                collisions.append({"keyset": keyset, "integer": parts[keyset.index(field["name"])],
                                   "texts": sorted(texts),
                                   "scope": {m: scalar(v) for m, v in zip(keyset, parts) if m != field["name"]}})
    if invalid_count:
        verdict = "invalid_values"
        message = f"{invalid_count} 行无法转换为整数，演练将阻塞。"
    elif collisions:
        verdict = "needs_identity"
        message = "同一目标键范围内不同旧文本折叠为同一整数，直接切换会错绑引用；请在目标键中保留区分列或保留原文列。"
    else:
        verdict = "direct"
        if recovered:
            message = f"可以直接切换；{recovered} 行非规范写法的原表示将记入演练凭证的伴随材料。"
        else:
            message = "可以直接切换；全部值为规范写法，效果等同严格转换。"
        if not keysets:
            message += "该列不参与目标键，折叠不影响引用。"
    return {"target": field["name"], "from": field["from"], "verdict": verdict,
            "canonical": canonical, "recovered": recovered,
            "invalid_count": invalid_count, "invalid": invalid,
            "collision_count": len(collisions), "collisions": collisions[:EXAMPLES],
            "message": message}
