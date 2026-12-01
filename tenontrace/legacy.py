"""旧结构只读兼容视图与投影缺口台账。

旧质检报表的 SQL 不能改，因此通过演练的 STRICT 候选在交付时附带一组与来源同名结构的
只读视图：视图名固定为 ``legacy_<旧表名>``，列顺序、列名与来源表一致，值通过投影的
逆规则还原。无法从目标数据还原的信息（舍弃表、未投影列、不可逆转换、名称碰撞）登记为
合同缺口，随候选一起封存，独立 SQLite 也能直接核对。
"""
from .names import quote

META_VIEWS = "tenon_legacy_view"
META_GAPS = "tenon_legacy_gap"
VIEW_PREFIX = "legacy_"

# 缺口严重级别：blocked 表示旧报表依赖的信息在候选中已永久丢失。
SEVERITIES = {"blocked", "warning"}


def literal_sql(value):
    if value is None:
        return "NULL"
    if type(value) in (int, float):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def inverse_expression(field):
    """目标列还原为旧列值的 SQL 表达式；无法纯 SQL 还原时返回 None。"""
    rule = field["from"]
    if "literal" in rule:
        return literal_sql(rule["literal"])
    column = quote(field["name"])
    cast = rule.get("cast", "keep")
    if cast == "keep":
        return column
    if cast == "integer_text":
        # 旧整数 -> 目标文本：文本即规范十进制写法，直接读回即为整数语义。
        return f"CAST({column} AS INTEGER)"
    if cast == "text_integer":
        # 旧文本 -> 目标整数：只有规范十进制写法可无损还原，前导零等写法永久丢失。
        return f"CAST({column} AS TEXT)"
    if cast == "integer_real":
        # 旧整数 -> 目标实数：仅在可精确表示时可还原。
        return f"CAST({column} AS INTEGER)"
    return None


def _gap(severity, kind, *, source_table, source_column=None, target_table=None, target_column=None, detail):
    return {"severity": severity, "kind": kind, "source_table": source_table,
            "source_column": source_column, "target_table": target_table,
            "target_column": target_column, "detail": detail}


def build_binding(plan, source_tables):
    """依据冻结计划构造兼容视图定义与缺口清单，不触碰任何数据库。"""
    targets_by_source = {table["source"]: table for table in plan["targets"]}
    views, gaps = [], []
    for origin in source_tables:
        source_name = origin["name"]
        target = targets_by_source.get(source_name)
        if target is None:
            gaps.append(_gap("blocked", "omitted_table", source_table=source_name,
                             detail=f"来源表 {source_name} 在计划中被显式舍弃，旧报表对该表的任何读取都无视图可用。"))
            continue
        view_name = VIEW_PREFIX + source_name
        if view_name in {t["name"] for t in plan["targets"]}:
            gaps.append(_gap("blocked", "view_name_collision", source_table=source_name,
                             target_table=view_name,
                             detail=f"目标表已占用名称 {view_name}，兼容视图无法在同一库中创建。"))
            continue
        select_items = []
        for column in origin["columns"]:
            source_column = column["name"]
            field = next((f for f in target["columns"]
                          if "column" in f["from"] and f["from"]["column"] == source_column), None)
            if field is None:
                gaps.append(_gap("blocked", "dropped_column", source_table=source_name,
                                 source_column=source_column, target_table=target["name"],
                                 detail=f"旧列 {source_name}.{source_column} 未参与任何投影，候选中不存在可还原的数据。"))
                select_items.append(f"NULL AS {quote(source_column)}")
                continue
            expression = inverse_expression(field)
            if expression is None:
                gaps.append(_gap("blocked", "inverse_unsupported", source_table=source_name,
                                 source_column=source_column, target_table=target["name"],
                                 target_column=field["name"],
                                 detail="该投影规则没有可用的 SQL 逆转换。"))
                select_items.append(f"NULL AS {quote(source_column)}")
                continue
            cast = field["from"].get("cast", "keep")
            if cast == "text_integer":
                gaps.append(_gap("warning", "text_normalized", source_table=source_name,
                                 source_column=source_column, target_table=target["name"],
                                 target_column=field["name"],
                                 detail="文本转整数只接受规范十进制写法；前导零、空白或小数写法在投影时即被拒绝，"
                                        "已入库的值可还原数值，但原始文本写法无法恢复。"))
            if cast == "integer_real":
                gaps.append(_gap("warning", "real_precision", source_table=source_name,
                                 source_column=source_column, target_table=target["name"],
                                 target_column=field["name"],
                                 detail="整数转实数要求精确表示；超出 REAL 精度的整数在演练阶段即被拒绝，"
                                        "已入库的值可还原为同一整数。"))
            if "literal" in field["from"]:
                gaps.append(_gap("warning", "literal_column", source_table=source_name,
                                 source_column=source_column, target_table=target["name"],
                                 target_column=field["name"],
                                 detail="该旧列在目标中由显式字面值填充，视图只能回放同一常量，不包含逐行原始值。"))
            select_items.append(f"{expression} AS {quote(source_column)}")
        sql = (f"CREATE VIEW {quote(view_name)} AS SELECT "
               + ", ".join(select_items)
               + f" FROM {quote(target['name'])}")
        views.append({"view_name": view_name, "source_table": source_name,
                      "target_table": target["name"], "sql_text": sql,
                      "columns": [c["name"] for c in origin["columns"]]})
    return {"views": views, "gaps": gaps,
            "blocked": [g for g in gaps if g["severity"] == "blocked"],
            "warnings": [g for g in gaps if g["severity"] == "warning"]}


META_DDL = f"""
CREATE TABLE {META_VIEWS} (
    view_name TEXT PRIMARY KEY,
    source_table TEXT NOT NULL,
    target_table TEXT NOT NULL,
    sql_text TEXT NOT NULL
);
CREATE TABLE {META_GAPS} (
    id INTEGER PRIMARY KEY,
    severity TEXT NOT NULL CHECK(severity IN ('blocked','warning')),
    kind TEXT NOT NULL,
    source_table TEXT NOT NULL,
    source_column TEXT,
    target_table TEXT,
    target_column TEXT,
    detail TEXT NOT NULL
);
"""


def attach(db, binding):
    """在已通过校验的候选连接上创建元数据表与只读兼容视图。"""
    db.executescript(META_DDL)
    for view in binding["views"]:
        db.execute(view["sql_text"])
        db.execute(f"INSERT INTO {META_VIEWS}(view_name,source_table,target_table,sql_text) VALUES (?,?,?,?)",
                   (view["view_name"], view["source_table"], view["target_table"], view["sql_text"]))
    for index, gap in enumerate(binding["gaps"], start=1):
        db.execute(
            f"INSERT INTO {META_GAPS}(id,severity,kind,source_table,source_column,target_table,target_column,detail)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (index, gap["severity"], gap["kind"], gap["source_table"], gap["source_column"],
             gap["target_table"], gap["target_column"], gap["detail"]))
    return binding
