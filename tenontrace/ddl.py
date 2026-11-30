from .legacy_predicates import render
from .names import quote


def column_list(names):
    return ", ".join(map(quote, names))


def column_ddl(column):
    required = " NOT NULL" if column["required"] else ""
    base = f'{quote(column["name"])} {column["kind"]}{required}'
    directive = column.get("generated")
    if directive and directive["strategy"] == "preserve":
        mode = " STORED" if directive["mode"] == "stored" else " VIRTUAL"
        return f'{base} GENERATED ALWAYS AS ({directive["expression"]}){mode}'
    return base


def create_table(db, table):
    fields = [column_ddl(column) for column in table["columns"]]
    fields.append(f'PRIMARY KEY ({column_list(table["key"])})')
    for ref in table["foreign"]:
        fields.append(f'FOREIGN KEY ({column_list(ref["columns"])}) '
                      f'REFERENCES {quote(ref["table"])} ({column_list(ref["references"])})')
    db.execute(f'CREATE TABLE {quote(table["name"])} ({", ".join(fields)}) STRICT, WITHOUT ROWID')


def create_indexes(db, table):
    for index in table["indexes"]:
        unique = "UNIQUE " if index["unique"] else ""
        where = f" WHERE {render(index['where'])}" if "where" in index else ""
        db.execute(f'CREATE {unique}INDEX {quote(index["name"])} ON {quote(table["name"])} '
                   f'({column_list(index["columns"])}){where}')


def insert_sql(table):
    inserted = [f for f in table["columns"]
                if not (f.get("generated") and f["generated"]["strategy"] == "preserve")]
    columns = column_list([f["name"] for f in inserted])
    placeholders = ",".join("?" for _ in inserted)
    return f'INSERT INTO {quote(table["name"])} ({columns}) VALUES ({placeholders})'
