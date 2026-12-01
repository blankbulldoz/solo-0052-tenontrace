from .bounds import ROWS, TABLES
from .catalog_columns import columns_for
from .catalog_constraints import foreign_for, indexes_for
from .errors import require
from .names import name, quote
from .rows import check_primary_rows


def catalog(db):
    records = db.execute("SELECT type,name,tbl_name FROM sqlite_schema ORDER BY name").fetchall()
    unsupported = [identifier for kind, identifier, _ in records if kind not in {"table", "index"}]
    require(not unsupported, "schema_object", "来源含未支持的结构对象。", objects=unsupported[:12])
    visible_tables = [r for r in db.execute("PRAGMA table_list") if r[0] == "main" and not r[1].startswith("sqlite_")]
    require(0 < len(visible_tables) <= TABLES, "table_budget", "表数超出工作台上限或数据库为空。")
    tables = []
    total = 0
    for _, identifier, kind, _, without_rowid, strict in sorted(visible_tables):
        require(kind == "table", "table_kind", "仅支持常规数据表。", table=identifier)
        name(identifier)
        columns, pk = columns_for(db, identifier, strict=bool(strict))
        check_primary_rows(db, identifier, pk)
        count = db.execute(f"SELECT count(*) FROM {quote(identifier)}").fetchone()[0]
        total += count
        require(total <= ROWS, "row_budget", "来源总行数超出工作台上限。")
        tables.append({"name": identifier, "columns": columns, "primary_key": pk,
                       "without_rowid": bool(without_rowid), "strict": bool(strict), "row_count": count,
                       "indexes": indexes_for(db, identifier), "foreign_keys": foreign_for(db, identifier)})
    return {"tables": tables, "total_rows": total}
