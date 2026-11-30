from collections import defaultdict

from .legacy_predicates import parse_predicate


def indexes_for(db, table):
    statements = {name: sql for name, sql in db.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type='index' AND tbl_name=?", (table,))}
    indexes = []
    for _, index, unique, origin, partial in db.execute("SELECT * FROM pragma_index_list(?)", (table,)):
        columns = []
        for _, cid, column, desc, collation, key in db.execute("SELECT * FROM pragma_index_xinfo(?)", (index,)):
            if key:
                columns.append({"column": column, "expression": cid == -2,
                                "descending": bool(desc), "collation": collation})
        entry = {"name": index, "unique": bool(unique), "origin": origin,
                 "partial": bool(partial), "columns": columns}
        if partial:
            entry["predicate"] = parse_predicate(statements.get(index) or "")
        indexes.append(entry)
    return sorted(indexes, key=lambda item: item["name"])


def foreign_for(db, table):
    groups = defaultdict(list)
    for ref_id, slot, parent, local, remote, updating, deleting, match in db.execute(
            "SELECT * FROM pragma_foreign_key_list(?)", (table,)):
        groups[ref_id].append((slot, parent, local, remote, updating, deleting, match))
    result = []
    for ref_id, fields in sorted(groups.items()):
        slots = sorted(fields)
        first = slots[0]
        result.append({"id": ref_id, "parent": first[1], "columns": [s[2] for s in slots],
                       "references": [s[3] for s in slots], "on_update": first[4], "on_delete": first[5]})
    return result
