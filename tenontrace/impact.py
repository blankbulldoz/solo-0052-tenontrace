def changes(sources, plan):
    mapped = []
    references = {label: definition for label, definition in plan.get("references", {}).items()}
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
            "backfills": [{"target": f["name"], "column": f["from"]["column"],
                           "reference": f["from"]["fill"]["reference"],
                           "key": references[f["from"]["fill"]["reference"]]["key"],
                           "when": f["from"]["fill"]["when"],
                           "unresolved": f["from"]["fill"]["unresolved"]}
                          for f in target["columns"] if "fill" in f["from"]],
            "source_indexes": len(origin["indexes"]), "target_indexes": len(target["indexes"]),
            "source_references": len(origin["foreign_keys"]), "target_references": len(target["foreign"]),
        })
    omitted = [{"name": n, "rows": sources[n]["row_count"]} for n in plan["omit"]]
    summary = [{"name": label, "key": definition["key"], "entries": len(definition["entries"]),
                "markers": sum(1 for entry in definition["entries"] if entry["markers"])}
               for label, definition in references.items()]
    return {"tables": mapped, "omitted": omitted, "references": summary,
            "rows_copied": sum(t["rows"] for t in mapped), "rows_omitted": sum(t["rows"] for t in omitted)}
