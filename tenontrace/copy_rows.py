import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .projection import projected
from .rows import read_rows


def copy_table(source, target, table, origin, findings):
    """Project every source row into the target without aborting on the first bad row.

    Returns the readback evidence for rows that did load and a registry mapping
    each loaded source primary key (as a tuple) to the projected row values.
    Findings are recorded on ``findings``; nothing is raised for row-level faults.
    """
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    sql = insert_sql(table)
    evidence = []
    loaded = {}
    scanned = 0
    for row in read_rows(source, table["source"], columns, keys):
        scanned += 1
        values = dict(zip(columns, row))
        source_key = tuple(row[i] for i in key_positions)
        product = []
        try:
            for field in table["columns"]:
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            target.execute(sql, product)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if isinstance(exc, DomainError):
                kind = exc.code
                details = exc.details
            else:
                kind = "target_key"
                details = {"sqlite": str(exc)}
            findings.add(kind, "fault", table=table["name"], source=table["source"],
                         source_key=list(source_key), **details)
            continue
        loaded[source_key] = product
        evidence.append(product)
    return {"scanned_rows": scanned, "loaded_rows": len(loaded), "loaded": loaded, "evidence": evidence}
