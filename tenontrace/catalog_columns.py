from .affinity import affinity_of
from .bounds import COLUMNS
from .errors import require
from .keysets import source_key
from .names import name


def columns_for(db, table, *, strict=False):
    columns = []
    for cid, identifier, declared, nonnull, default, pk, hidden in db.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)):
        require(not hidden, "generated_column", "来源含生成列或隐藏列。", table=table)
        declared = declared or ""
        columns.append({"name": name(identifier), "declared": declared,
                        "affinity": affinity_of(declared, strict=strict),
                        "not_null": bool(nonnull), "default_sql": default, "pk_position": pk})
    require(0 < len(columns) <= COLUMNS, "column_budget", "来源列数超出工作台上限。", table=table)
    return columns, source_key(columns, message="来源表需要显式主键。", table=table)
