def changes(sources, plan):
    mapped = []
    for target in plan["targets"]:
        origin = sources[target["source"]]
        columns = {f["name"]: f for f in origin["columns"]}
        used = set()
        for f in target["columns"]:
            if "column" in f["from"]:
                used.add(f["from"]["column"])
            elif "surrogate" in f["from"]:
                used.update(f["from"]["columns"])
        projected_key = [next(f for f in target["columns"] if f["name"] == key)["from"] for key in target["key"]]
        mapped.append({
            "source": origin["name"], "target": target["name"], "rows": origin["row_count"],
            "dropped_columns": sorted(columns.keys() - used),
            "key_changes": projected_key != [{"column": c, "cast": "keep"} for c in origin["primary_key"]],
            "casts": [{"target": f["name"], "from": f["from"]} for f in target["columns"]
                      if f["from"].get("cast") not in {None, "keep"}],
            "source_indexes": len(origin["indexes"]), "target_indexes": len(target["indexes"]),
            "source_references": len(origin["foreign_keys"]), "target_references": len(target["foreign"]),
        })
    omitted = [{"name": n, "rows": sources[n]["row_count"]} for n in plan["omit"]]
    return {"tables": mapped, "omitted": omitted, "rows_copied": sum(t["rows"] for t in mapped),
            "rows_omitted": sum(t["rows"] for t in omitted)}
