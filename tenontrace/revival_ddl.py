"""按留档旧库的目录事实重建旧形状 DDL（表、显式主键、索引、外键）。"""
from .names import quote


def _column_list(names):
    return ", ".join(quote(n) for n in names)


def create_old_table(db, table):
    fields = []
    pk = set(table["primary_key"])
    for column in table["columns"]:
        not_null = " NOT NULL" if column["not_null"] or column["name"] in pk else ""
        fields.append(f'{quote(column["name"])} {column["declared"] or "ANY"}{not_null}')
    fields.append(f"PRIMARY KEY ({_column_list(table['primary_key'])})")
    for ref in table["foreign_keys"]:
        fields.append(
            f'FOREIGN KEY ({_column_list(ref["columns"])}) REFERENCES {quote(ref["parent"])} '
            f'({_column_list(ref["references"])}) ON UPDATE {ref["on_update"]} ON DELETE {ref["on_delete"]}')
    suffix = " WITHOUT ROWID"
    if table["strict"]:
        suffix = " STRICT" + suffix
    db.execute(f'CREATE TABLE {quote(table["name"])} ({", ".join(fields)}){suffix}')


def create_old_indexes(db, table):
    for index in table["indexes"]:
        if index["origin"] != "c":
            continue  # 主键自动索引与旧库内部索引由表定义自行维护。
        unique = "UNIQUE " if index["unique"] else ""
        columns = []
        for column in index["columns"]:
            if column["expression"]:
                continue  # 表达式索引不在恢复契约内，登记目录仍保留事实。
            name = quote(column["column"])
            if column["collation"] and column["collation"] != "BINARY":
                name += f' COLLATE {column["collation"]}'
            if column["descending"]:
                name += " DESC"
            columns.append(name)
        if not columns:
            continue
        where = " WHERE 1" if index["partial"] else ""
        db.execute(f'CREATE {unique}INDEX {quote(index["name"])} ON {quote(table["name"])} '
                   f'({", ".join(columns)}){where}')


def old_insert_sql(table):
    names = [c["name"] for c in table["columns"]]
    placeholders = ",".join("?" for _ in names)
    return f'INSERT INTO {quote(table["name"])} ({_column_list(names)}) VALUES ({placeholders})'
