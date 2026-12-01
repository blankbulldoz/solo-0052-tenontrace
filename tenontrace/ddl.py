"""目标候选的 DDL：STRICT、WITHOUT ROWID，按冻结计划逐列生成。

跨运行时演练需要在同一份合同里表达「只在某个 SQLite 能力下建得成的结构」，
而基线只有列、主键、外键和普通/唯一索引。这里加入三处显式能力点：

* 目标列的 ``check``：一段只引用本表目标列的谓词，例如 ``unistr(cell) IS NOT NULL``。
  旧运行时会在此处报 ``no such function``，正是归入 ``runtime_blocked`` 的证据。
* 目标索引的 ``expression``：用表达式而非普通列建索引，能力门槛与上面相同。
* 目标列的 ``generated``：一个由本表目标列计算的 STORED 生成列。行值由 SQLite
  在写入时求值；不同运行时对同一表达式的语义可能不同，这正是数据结果分叉的来源。

三处都是计划显式声明的，缺省时生成的 DDL 与基线逐字节一致。
"""
import sqlite3

from .errors import DomainError, require
from .names import quote

TEXT_LIMIT = 400
FORBIDDEN = (";", "--", "/*", "*/", "pragma", "attach", "insert ", "update ",
             "delete ", "drop ", "create ", "alter ", "replace ")


def _guard(value, code, label):
    require(isinstance(value, str) and 0 < len(value) <= TEXT_LIMIT, code, f"{label}长度超出范围。")
    lowered = value.lower()
    require(not any(token in lowered for token in FORBIDDEN), code, f"{label}包含不允许的片段。", value=value)
    require("(" in value and ")" in value, code, f"{label}需要是函数调用或带括注的谓词。", value=value)
    return value


def parse_check(value):
    """列级 check：只接受引用本表列的谓词，不允许语句分隔符或写操作。"""
    return _guard(value, "target_check", "check 谓词")


def parse_expression(value):
    """表达式索引：同样限制为单个确定性表达式。"""
    return _guard(value, "target_expression", "表达式索引")


def parse_generated(value):
    """生成列表达式：与 check 相同的语法边界，但不允许引用其它生成列。"""
    return _guard(value, "target_generated", "生成列表达式")


def table_ddl(table):
    fields = []
    for column in table["columns"]:
        required = " NOT NULL" if column["required"] else ""
        check = f' CHECK ({column["check"]})' if column.get("check") else ""
        generated = ""
        rule = column["from"]
        if rule.get("generated"):
            stored = "STORED" if rule.get("stored", True) else "VIRTUAL"
            generated = f' GENERATED ALWAYS AS ({rule["generated"]}) {stored}'
        fields.append(f'{quote(column["name"])} {column["kind"]}{required}{check}{generated}')
    fields.append(f'PRIMARY KEY ({", ".join(map(quote, table["key"]))})')
    for ref in table["foreign"]:
        fields.append(f'FOREIGN KEY ({", ".join(map(quote, ref["columns"]))}) '
                      f'REFERENCES {quote(ref["table"])} ({", ".join(map(quote, ref["references"]))})')
    return ", ".join(fields)


def _feature_error(exc):
    """SQLite 说「没有这个函数/语法不认识」时，是运行时能力而非计划错误。"""
    lowered = str(exc).lower()
    markers = ("no such function", "unknown function", "syntax error", "unrecognized token")
    return any(marker in lowered for marker in markers)


def create_table(db, table):
    sql = f'CREATE TABLE {quote(table["name"])} ({table_ddl(table)}) STRICT, WITHOUT ROWID'
    try:
        db.execute(sql)
    except sqlite3.OperationalError as exc:
        code = "runtime_feature" if _feature_error(exc) else "target_ddl"
        raise DomainError(code, "目标结构无法建成。",
                          details={"table": table["name"], "stage": "schema",
                                   "sqlite": str(exc), "sql": sql}) from None


def index_sql(table, index):
    unique = "UNIQUE " if index["unique"] else ""
    body = index["expression"] if index.get("expression") else ", ".join(map(quote, index["columns"]))
    return f'CREATE {unique}INDEX {quote(index["name"])} ON {quote(table["name"])} ({body})'


def create_indexes(db, table):
    for index in table["indexes"]:
        sql = index_sql(table, index)
        try:
            db.execute(sql)
        except sqlite3.OperationalError as exc:
            code = "runtime_feature" if _feature_error(exc) else "target_index"
            raise DomainError(code, "目标索引无法建成。",
                              details={"table": table["name"], "index": index["name"],
                                       "stage": "index", "sqlite": str(exc), "sql": sql}) from None


def insert_columns(table):
    """生成列不参与 INSERT：DDL 里有，计划的列对象里没有 ``generated`` 标记。"""
    return [f["name"] for f in table["columns"] if not f["from"].get("generated")]


def insert_sql(table):
    names = insert_columns(table)
    columns = ", ".join(map(quote, names))
    placeholders = ",".join("?" for _ in names)
    return f'INSERT INTO {quote(table["name"])} ({columns}) VALUES ({placeholders})'
