from .errors import require
from .names import quote
from .wire import scalar


def read_rows(db, table, columns, primary_key, *, limit=None):
    selected = ",".join(map(quote, columns))
    ordering = ",".join(quote(key) + " COLLATE BINARY" for key in primary_key)
    tail = "" if limit is None else " LIMIT ?"
    args = () if limit is None else (limit,)
    return db.execute(f"SELECT {selected} FROM {quote(table)} ORDER BY {ordering}{tail}", args)


def sample(db, table, limit=16):
    names = [column["name"] for column in table["columns"]]
    return {
        "columns": names,
        "rows": [[scalar(value) for value in row] for row in read_rows(
            db, table["name"], names, table["primary_key"], limit=limit)],
        "total": table["row_count"],
    }


def check_primary_rows(db, table, keys):
    predicate = " OR ".join(f"{quote(key)} IS NULL" for key in keys)
    missing = db.execute(f"SELECT 1 FROM {quote(table)} WHERE {predicate} LIMIT 1").fetchone()
    require(missing is None, "source_null_key", "来源主键包含空值。", table=table)
