from .bounds import COLUMNS
from .errors import require
from .names import name

GENERATED_MODES = {2: "virtual", 3: "stored"}


def columns_for(db, table):
    columns = []
    for cid, identifier, affinity, nonnull, default, pk, hidden in db.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)):
        require(hidden in (0, 2, 3), "hidden_column", "来源含工作台无法解释的隐藏列。", table=table)
        column = {"name": name(identifier), "declared": affinity, "not_null": bool(nonnull),
                  "default_sql": default, "pk_position": pk}
        if hidden in (2, 3):
            column["generated"] = {"mode": GENERATED_MODES[hidden], "expression": generated_sql(db, table, identifier)}
        columns.append(column)
    require(0 < len(columns) <= COLUMNS, "column_budget", "来源列数超出工作台上限。", table=table)
    pk = [c["name"] for c in sorted(columns, key=lambda c: c["pk_position"]) if c["pk_position"]]
    require(pk, "source_key", "来源表需要显式主键。", table=table)
    require(not any(c["name"] in pk and "generated" in c for c in columns),
            "generated_key", "SQLite 不允许生成列进入主键，来源结构无法迁移。", table=table)
    return columns, pk


def generated_sql(db, table, column):
    """从建表语句中提取生成列表达式，提取失败时回退为不可重放标记。"""
    create_sql = db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()[0]
    if not create_sql:
        return None
    for definition in split_columns(create_sql):
        head = definition.strip().split(None, 1)
        if head and head[0].strip('"') == column:
            upper = definition.upper()
            start = upper.find(" AS ")
            if start < 0:
                return None
            expression = definition[start + 4:].strip()
            for suffix in (" VIRTUAL", " STORED"):
                if expression.upper().endswith(suffix):
                    expression = expression[:-len(suffix)].strip()
            return unwrap(expression)
    return None


def unwrap(expression):
    """去掉包裹整个表达式的最外层一对括号，保留函数调用自身的括号。"""
    if not (expression.startswith("(") and expression.endswith(")")):
        return expression.strip()
    depth = 0
    for index, char in enumerate(expression[:-1]):
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
            if depth == 0:
                return expression.strip()
    return expression[1:-1].strip()


def split_columns(create_sql):
    """按顶层逗号拆建表语句，跳过括号与引号内部，避免切开函数参数。"""
    open_paren = create_sql.find("(")
    close_paren = create_sql.rfind(")")
    if open_paren < 0 or close_paren <= open_paren:
        return []
    body = create_sql[open_paren + 1:close_paren]
    parts, start, depth, quote = [], 0, 0, None
    for index, char in enumerate(body):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:index])
            start = index + 1
    parts.append(body[start:])
    return parts
