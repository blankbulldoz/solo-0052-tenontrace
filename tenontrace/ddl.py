from .names import quote


def column_list(names):
    return ", ".join(map(quote, names))


def create_table(db, table):
    fields = []
    for column in table["columns"]:
        required = " NOT NULL" if column["required"] else ""
        fields.append(f'{quote(column["name"])} {column["kind"]}{required}')
    fields.append(f'PRIMARY KEY ({column_list(table["key"])})')
    for ref in table["foreign"]:
        fields.append(f'FOREIGN KEY ({column_list(ref["columns"])}) '
                      f'REFERENCES {quote(ref["table"])} ({column_list(ref["references"])})')
    db.execute(f'CREATE TABLE {quote(table["name"])} ({", ".join(fields)}) STRICT, WITHOUT ROWID')


def create_indexes(db, table, only=None):
    for index in table["indexes"]:
        if only is not None and index["name"] != only:
            continue
        unique = "UNIQUE " if index["unique"] else ""
        db.execute(f'CREATE {unique}INDEX {quote(index["name"])} ON {quote(table["name"])} '
                   f'({column_list(index["columns"])})')


def insert_sql(table):
    columns = column_list([f["name"] for f in table["columns"]])
    placeholders = ",".join("?" for _ in table["columns"])
    return f'INSERT INTO {quote(table["name"])} ({columns}) VALUES ({placeholders})'
