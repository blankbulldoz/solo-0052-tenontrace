import copy

from . import blueprints
from .bounds import COLUMNS, TABLES
from .errors import require
from .names import label, name
from .shapes import array, choice, object_fields, unique_names

OPS = {"drop_table": 0, "rekey": 1, "relink": 2}


def edit_for(raw):
    object_fields(raw, ("op", "table"), ("key", "parent", "columns", "references"))
    edit = {"op": choice(raw["op"], OPS), "table": name(raw["table"])}
    if edit["op"] == "drop_table":
        object_fields(raw, ("op", "table"))
    elif edit["op"] == "rekey":
        object_fields(raw, ("op", "table", "key"))
        edit["key"] = unique_names(raw["key"], 1, COLUMNS)
    else:
        object_fields(raw, ("op", "table", "parent", "columns", "references"))
        edit["parent"] = name(raw["parent"])
        edit["columns"] = unique_names(raw["columns"], 1, COLUMNS)
        edit["references"] = unique_names(raw["references"], 1, COLUMNS)
        require(len(edit["columns"]) == len(edit["references"]), "reference_arity", "外键两侧列数不同。")
    return edit


def apply(plan, edits):
    targets = {table["name"]: table for table in copy.deepcopy(plan["targets"])}
    order = [table["name"] for table in plan["targets"]]
    omitted = set(plan["omit"])
    dropped, rekeyed = [], []
    for edit in sorted(edits, key=lambda item: (OPS[item["op"]], item["table"], item.get("parent", ""))):
        target = targets.get(edit["table"])
        require(target is not None, "derive_target", "调整指向不存在或已舍弃的目标表。", table=edit["table"])
        if edit["op"] == "drop_table":
            dropped.append({"table": target["name"], "source": target["source"]})
            omitted.add(target["source"])
            order.remove(edit["table"])
            del targets[edit["table"]]
        elif edit["op"] == "rekey":
            require(edit["key"] != target["key"], "derive_noop", "新键与原键相同。", table=edit["table"])
            rekeyed.append({"table": edit["table"], "from": target["key"], "to": edit["key"]})
            target["key"] = edit["key"]
        else:
            require(edit["parent"] in targets, "derive_parent", "外键父表须为保留的目标表。", parent=edit["parent"])
            matches = [index for index, ref in enumerate(target["foreign"]) if ref["table"] == edit["parent"]]
            require(len(matches) == 1, "derive_reference", "需要唯一确定指向父表的既有外键。",
                    table=edit["table"], parent=edit["parent"])
            ref = {"columns": edit["columns"], "table": edit["parent"], "references": edit["references"]}
            require(target["foreign"][matches[0]] != ref, "derive_noop", "新外键与原有声明相同。", table=edit["table"])
            target["foreign"][matches[0]] = ref
    derived = {"source": plan["source"], "targets": [targets[item] for item in order], "omit": sorted(omitted)}
    return derived, dropped, rekeyed


def report(entry, derived, dropped, rekeyed, rows_by_table):
    origin = {table["name"]: table for table in entry["plan"]["targets"]}
    survivors = {table["name"]: table for table in derived["targets"]}
    changed_keys = {item["table"] for item in rekeyed}
    carried, reconfirmed, unresolved = [], [], []
    for target in derived["targets"]:
        before = origin[target["name"]]
        mappings = {field["name"]: field["from"] for field in before["columns"]}
        kept_refs = []
        for ref in target["foreign"]:
            item = {"table": target["name"], "parent": ref["table"],
                    "columns": ref["columns"], "references": ref["references"]}
            if ref not in before["foreign"]:
                reconfirmed.append(item)
                continue
            parent = survivors.get(ref["table"])
            keys = [] if parent is None else [parent["key"]] + [i["columns"] for i in parent["indexes"] if i["unique"]]
            if parent is None:
                unresolved.append({**item, "reason": "parent_dropped"})
            elif ref["table"] in changed_keys and ref["references"] not in keys:
                unresolved.append({**item, "reason": "parent_rekeyed"})
            else:
                kept_refs.append(item)
        carried.append({
            "table": target["name"],
            "columns": [f["name"] for f in target["columns"] if mappings.get(f["name"]) == f["from"]],
            "indexes": [i["name"] for i in target["indexes"] if i in before["indexes"]],
            "references": kept_refs,
        })
    return {"base": entry["id"], "carried": carried, "rekeyed": rekeyed,
            "dropped": [{**item, "rows": rows_by_table[item["source"]]} for item in dropped],
            "reconfirmed": reconfirmed, "unresolved": unresolved}


def derive(store, identity, payload):
    object_fields(payload, (), ("title", "edits"))
    entry = store.blueprint(identity)
    edits = [edit_for(raw) for raw in array(payload.get("edits", []), 0, 3 * TABLES)]
    marks = set()
    for edit in edits:
        mark = (edit["op"], edit["table"], edit.get("parent"))
        require(mark not in marks, "edit_conflict", "同一目标的调整重复。", table=edit["table"])
        marks.add(mark)
    derived, dropped, rekeyed = apply(entry["plan"], edits)
    derived["title"] = label(payload.get("title", entry["plan"]["title"]))
    catalog = store.cartridge(derived["source"])["catalog"]
    rows = {table["name"]: table["row_count"] for table in catalog["tables"]}
    result = report(entry, derived, dropped, rekeyed, rows)
    require(not result["unresolved"], "derive_unresolved", "仍有引用需要重新确认，派生未冻结。", report=result)
    record = blueprints.prepare(store, derived)
    return {"base": entry["id"], "blueprint": record, "report": result}
