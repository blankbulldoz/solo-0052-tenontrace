def changes(sources, plan):
    mapped = []
    for target in plan["targets"]:
        origin = sources[target["source"]]
        columns = {f["name"]: f for f in origin["columns"]}
        used = {f["from"]["column"] for f in target["columns"] if "column" in f["from"]}
        projected_key = [next(f for f in target["columns"] if f["name"] == key)["from"] for key in target["key"]]
        source_generated = [{"column": c["name"], "mode": c["generated"]["mode"],
                             "replayable": bool(c["generated"].get("expression"))}
                            for c in origin["columns"] if "generated" in c]
        source_partial = [{"index": i["name"], "unique": i["unique"],
                           "predicate": i.get("predicate")}
                          for i in origin["indexes"] if i["partial"]]
        target_generated = [{"column": f["name"], **f["generated"]}
                            for f in target["columns"] if f.get("generated")]
        target_partial = [{"index": i["name"], "unique": i["unique"], "predicate": i.get("where")}
                          for i in target["indexes"] if "where" in i]
        mapped.append({
            "source": origin["name"], "target": target["name"], "rows": origin["row_count"],
            "dropped_columns": sorted(columns.keys() - used),
            "key_changes": projected_key != [{"column": c, "cast": "keep"} for c in origin["primary_key"]],
            "casts": [{"target": f["name"], "from": f["from"]} for f in target["columns"]
                      if f["from"].get("cast") not in {None, "keep"}],
            "source_indexes": len(origin["indexes"]), "target_indexes": len(target["indexes"]),
            "source_references": len(origin["foreign_keys"]), "target_references": len(target["foreign"]),
            "source_generated": source_generated, "target_generated": target_generated,
            "source_partial_indexes": source_partial, "target_partial_indexes": target_partial,
        })
    omitted = [{"name": n, "rows": sources[n]["row_count"]} for n in plan["omit"]]
    return {"tables": mapped, "omitted": omitted, "rows_copied": sum(t["rows"] for t in mapped),
            "rows_omitted": sum(t["rows"] for t in omitted)}
