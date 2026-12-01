"""旧质检报表：冻结的旧 SQL、视图改写与双库逐行核对。

报表 SQL 保持旧结构（炉格统计 + 左连接最近检测）原样，只在访问候选库时把旧表名改写为
``legacy_`` 前缀的兼容视图。核对同时比较值与 SQLite 存储类型（typeof），因此空引用、
缺失检测和 TEXT/INTEGER/BLOB 存储差异都会显式暴露。
"""
import sqlite3

from .legacy import META_GAPS, META_VIEWS, VIEW_PREFIX

# 报表一：按炉格统计锭样，并左连接每根锭样的最近一次检测。
FURNACE_REPORT = """
SELECT f.cell AS cell,
       f.epoch AS epoch,
       count(i.serial) AS piece_count,
       coalesce(sum(CAST(i.mass_text AS INTEGER)), 0) AS mass_total,
       max(i.serial) AS latest_serial
FROM furnace f
LEFT JOIN ingot i ON i.cell = f.cell AND i.epoch = f.epoch
GROUP BY f.cell, f.epoch
ORDER BY f.cell, f.epoch
"""

# 报表二：每根锭样左连接其最近一次化验，保留空引用与缺失检测行。
LATEST_ASSAY_REPORT = """
SELECT i.serial AS serial,
       i.cell AS cell,
       i.epoch AS epoch,
       i.mass_text AS mass_text,
       i.batch_ref AS batch_ref,
       i.coating AS coating,
       a.reading AS latest_reading,
       a.memo AS latest_memo
FROM ingot i
LEFT JOIN assay a
       ON a.serial = i.serial
      AND a.reading = (SELECT max(reading) FROM assay WHERE serial = i.serial)
ORDER BY i.serial
"""

REPORTS = [
    {"id": "furnace_report", "name": "炉格统计与最近检测", "sql": FURNACE_REPORT},
    {"id": "latest_assay_report", "name": "锭样最近化验左连接", "sql": LATEST_ASSAY_REPORT},
]

# 旧报表直接引用的旧表名；改写时只替换完整标识符。
REPORT_TABLES = ("furnace", "ingot", "assay")


def rewrite_for_views(sql):
    rewritten = sql
    for table in REPORT_TABLES:
        rewritten = rewritten.replace(" " + table, " " + VIEW_PREFIX + table)
        rewritten = rewritten.replace("(" + table, "(" + VIEW_PREFIX + table)
    return rewritten


def _typed_rows(db, sql):
    columns = [item[0] for item in db.execute(sql).description]
    typed = []
    for row in db.execute(sql):
        typed.append([[_storage_class(value), value] for value in row])
    return {"columns": columns, "rows": typed}


def _storage_class(value):
    if value is None:
        return "null"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "real"
    if type(value) is bytes:
        return "blob"
    return "text"


def run_report(db, sql, *, use_views):
    return _typed_rows(db, rewrite_for_views(sql) if use_views else sql)


def compare_report(source_db, candidate_db, report):
    old = run_report(source_db, report["sql"], use_views=False)
    try:
        view = run_report(candidate_db, report["sql"], use_views=True)
    except sqlite3.DatabaseError as exc:
        return {"id": report["id"], "name": report["name"], "runnable": False,
                "error": str(exc), "old_columns": old["columns"], "view_columns": None,
                "old_row_count": len(old["rows"]), "view_row_count": None,
                "matched_rows": 0, "divergences": [{"kind": "missing_relation",
                                                    "detail": "兼容视图缺失，旧报表无法在候选上执行。"}],
                "old_sample": [_jsonable(row) for row in old["rows"][:4]], "view_sample": None}
    divergences = []
    if old["columns"] != view["columns"]:
        divergences.append({"kind": "column_shape", "old": old["columns"], "view": view["columns"]})
    for index, (left, right) in enumerate(zip(old["rows"], view["rows"])):
        if left != right:
            divergences.append({"kind": "row", "row_index": index,
                                "old": _jsonable(left), "view": _jsonable(right)})
    if len(old["rows"]) != len(view["rows"]):
        divergences.append({"kind": "row_count", "old": len(old["rows"]), "view": len(view["rows"])})
    return {"id": report["id"], "name": report["name"], "runnable": True,
            "error": None,
            "old_columns": old["columns"], "view_columns": view["columns"],
            "old_row_count": len(old["rows"]), "view_row_count": len(view["rows"]),
            "matched_rows": sum(1 for pair in zip(old["rows"], view["rows"]) if pair[0] == pair[1]),
            "divergences": divergences,
            "old_sample": [_jsonable(row) for row in old["rows"][:4]],
            "view_sample": [_jsonable(row) for row in view["rows"][:4]]}


def _jsonable(typed_row):
    return [[kind, _scalar(value)] for kind, value in typed_row]


def _scalar(value):
    if type(value) is bytes:
        return "x'" + value.hex() + "'"
    return value


def _dicts(cursor):
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def gap_ledger(db):
    rows = _dicts(db.execute(
        f"SELECT id,severity,kind,source_table,source_column,target_table,target_column,detail "
        f"FROM {META_GAPS} ORDER BY id"))
    views = _dicts(db.execute(
        f"SELECT view_name,source_table,target_table FROM {META_VIEWS} ORDER BY view_name"))
    return {"views": views, "gaps": rows,
            "blocked_count": sum(1 for row in rows if row["severity"] == "blocked"),
            "warning_count": sum(1 for row in rows if row["severity"] == "warning")}


def reconcile(source_db, candidate_db):
    results = [compare_report(source_db, candidate_db, report) for report in REPORTS]
    ledger = gap_ledger(candidate_db)
    contract_kept = ledger["blocked_count"] == 0 and all(
        item["runnable"] and not item["divergences"] for item in results)
    return {"contract_status": "kept" if contract_kept else "broken",
            "reports": results, "ledger": ledger}
