from .bounds import COLUMNS
from .errors import require
from .names import name


def columns_for(db, table):
    columns = []
    for cid, identifier, affinity, nonnull, default, pk, hidden in db.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)):
        require(not hidden, "generated_column", "来源含生成列或隐藏列。", table=table)
        columns.append({"name": name(identifier), "declared": affinity, "not_null": bool(nonnull),
                        "default_sql": default, "pk_position": pk})
    require(0 < len(columns) <= COLUMNS, "column_budget", "来源列数超出工作台上限。", table=table)
    pk = [c["name"] for c in sorted(columns, key=lambda c: c["pk_position"]) if c["pk_position"]]
    require(pk, "source_key", "来源表需要显式主键。", table=table)
    return columns, pk
