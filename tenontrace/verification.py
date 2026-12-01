"""Post-copy candidate verification.

Unique index collisions are detected with explicit ``GROUP BY`` queries so the
report can name every participating source row before any index is created.
Foreign-key violations are split into two classes:

* ``fault`` — a real orphan whose referenced parent key does not exist in the
  frozen source image at all, independently confirmable;
* ``contingent`` — the parent row exists in the source but was itself rejected
  during the copy, so this child only looks orphaned as a downstream effect.

Key comparisons use the canonical wire encoding, so a projected integer and a
source text digit compare equal once they carry the same logical value.
"""
from .ddl import column_list
from .names import quote
from .rows import read_rows
from .wire import scalar


def _logical_key(values):
    # Compare logical values so a source text digit and a projected integer
    # (the whole point of an integer cast) still resolve to the same parent.
    return tuple(_logical_scalar(value) for value in values)


def _logical_scalar(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        return value
    if isinstance(value, bool):
        return int(value)
    return str(value)


def check_unique(target, table, copied, findings):
    """Record a target_unique finding for every row participating in a collision."""
    for index in table["indexes"]:
        if not index["unique"]:
            continue
        cols = index["columns"]
        quoted = column_list(cols)
        rows = target.execute(
            f"SELECT {quoted}, count(*) FROM {quote(table['name'])} GROUP BY {quoted} HAVING count(*) > 1"
        ).fetchall()
        positions = [_column_position(table, column) for column in cols]
        for grouped in rows:
            value = tuple(grouped[:len(cols)])
            if any(part is None for part in value):
                continue  # SQLite treats NULLs as distinct, so no collision.
            colliding = sorted(
                source_key for source_key, product in copied["loaded"].items()
                if tuple(product[i] for i in positions) == value)
            for source_key in colliding:
                findings.add("target_unique", "fault", table=table["name"], source=table["source"],
                             source_key=list(source_key), index=index["name"],
                             index_columns=cols, value=list(value),
                             colliding_keys=[list(key) for key in colliding])


def _column_position(table, column):
    return next(i for i, field in enumerate(table["columns"]) if field["name"] == column)


def _origin_position(origin, column):
    return next(i for i, field in enumerate(origin["columns"]) if field["name"] == column)


def _source_keys(source_db, origin):
    positions = [_origin_position(origin, key) for key in origin["primary_key"]]
    all_keys = set()
    for row in read_rows(source_db, origin["name"],
                         [column["name"] for column in origin["columns"]], origin["primary_key"]):
        all_keys.add(_logical_key(row[i] for i in positions))
    return all_keys


def check_foreign(target, source, plan, copied, origins, findings):
    """Find rows whose foreign-key values match no loaded parent row.

    ``PRAGMA foreign_key_check`` cannot name the child key of a WITHOUT ROWID
    table (it reports NULL), so violations are detected directly with a
    parent-missing join; NULL references never violate and are excluded.
    """
    targets = {table["name"]: table for table in plan["targets"]}
    source_keys = {table["name"]: _source_keys(source, origins[table["source"]]) for table in plan["targets"]}
    for child in plan["targets"]:
        for ref in child["foreign"]:
            parent = targets[ref["table"]]
            missing = " AND ".join(
                f"child.{quote(column)} IS NOT NULL" for column in ref["columns"])
            join = " AND ".join(
                f'child.{quote(local)} IS parent.{quote(remote)}'
                for local, remote in zip(ref["columns"], ref["references"]))
            parent_null = " AND ".join(
                f"parent.{quote(column)} IS NULL" for column in ref["references"])
            rows = target.execute(
                f"SELECT child.* FROM {quote(child['name'])} AS child "
                f"LEFT JOIN {quote(parent['name'])} AS parent ON {join} "
                f"WHERE {missing} AND {parent_null}"
            ).fetchall()
            pk_positions = [_column_position(child, column) for column in child["key"]]
            child_positions = [_column_position(child, column) for column in ref["columns"]]
            for stored in rows:
                pk = tuple(stored[i] for i in pk_positions)
                referenced = tuple(stored[i] for i in child_positions)
                details = {"parent_table": parent["name"], "parent_source": parent["source"],
                           "columns": ref["columns"], "references": ref["references"],
                           "referenced_key": [scalar(value)[1] for value in referenced]}
                if _logical_key(referenced) in source_keys[parent["name"]]:
                    details["reason"] = "parent_row_rejected"
                    findings.add("foreign_key", "contingent", table=child["name"],
                                 source=child["source"], source_key=list(pk), **details)
                else:
                    details["reason"] = "parent_absent_in_source"
                    findings.add("foreign_key", "fault", table=child["name"],
                                 source=child["source"], source_key=list(pk), **details)
