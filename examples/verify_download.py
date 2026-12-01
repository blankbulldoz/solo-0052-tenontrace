"""独立核对器：下载候选后在任何 Python 3.11+ 环境直接运行。

用法：
    python3 verify_download.py faithful-candidate.sqlite source.sqlite

脚本不导入 tenontrace 包，只读打开两个独立 SQLite 文件：
  - 候选库通过 legacy_ 只读视图跑旧质检报表；
  - 来源库用原始表名跑同一份 SQL；
  - 逐行比较值与 typeof 存储类型，并打印候选内的合同缺口台账。
"""
import sqlite3
import sys

FURNACE_REPORT = """
SELECT f.cell AS cell, f.epoch AS epoch, count(i.serial) AS piece_count,
       coalesce(sum(CAST(i.mass_text AS INTEGER)), 0) AS mass_total,
       max(i.serial) AS latest_serial
FROM {p}furnace f
LEFT JOIN {p}ingot i ON i.cell = f.cell AND i.epoch = f.epoch
GROUP BY f.cell, f.epoch ORDER BY f.cell, f.epoch
"""

LATEST_ASSAY_REPORT = """
SELECT i.serial, i.cell, i.epoch, i.mass_text, i.batch_ref, i.coating,
       a.reading AS latest_reading, a.memo AS latest_memo
FROM {p}ingot i
LEFT JOIN {p}assay a ON a.serial = i.serial
      AND a.reading = (SELECT max(reading) FROM {p}assay WHERE serial = i.serial)
ORDER BY i.serial
"""


def typed(db, sql):
    cols = [d[0] for d in db.execute(sql).description]
    return cols, [[[type_name(v), v.hex() if isinstance(v, bytes) else v] for v in row]
                  for row in db.execute(sql)]


def type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "integer"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "real"
    if isinstance(value, bytes):
        return "blob"
    return "text"


def main():
    candidate_path, source_path = sys.argv[1], sys.argv[2]
    reports = [("炉格统计", FURNACE_REPORT), ("最近检测左连接", LATEST_ASSAY_REPORT)]
    source = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    candidate = sqlite3.connect(f"file:{candidate_path}?mode=ro", uri=True)
    print(f"候选库: {candidate_path}")
    print("对象清单:", [r[0] for r in candidate.execute(
        "SELECT name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name")])
    for title, template in reports:
        old_cols, old_rows = typed(source, template.format(p=""))
        try:
            new_cols, new_rows = typed(candidate, template.format(p="legacy_"))
        except sqlite3.DatabaseError as exc:
            print(f"\n[{title}] 报表无法运行: {exc}")
            continue
        same = old_cols == new_cols and old_rows == new_rows
        print(f"\n[{title}] 列形状一致={old_cols == new_cols} 逐行（含存储类型）一致={same} "
              f"旧库 {len(old_rows)} 行 / 视图 {len(new_rows)} 行")
        for row in new_rows:
            print("  ", row)
    print("\n合同缺口台账 tenon_legacy_gap:")
    for row in candidate.execute(
            "SELECT severity,kind,source_table,source_column,detail FROM tenon_legacy_gap ORDER BY id"):
        print("  ", row)
    print("\n核对结论 tenon_legacy_reconcile:")
    for row in candidate.execute(
            "SELECT report_id,contract_status,runnable,matched_rows,divergence_count "
            "FROM tenon_legacy_reconcile ORDER BY report_id"):
        print("  ", row)
    for statement in ("UPDATE legacy_ingot SET mass_text='x' WHERE serial=401",
                      "DELETE FROM legacy_furnace WHERE cell='r04'",
                      "INSERT INTO legacy_assay VALUES (999,1,'x')"):
        try:
            candidate.execute(statement)
            print(f"只读校验失败（视图可写）: {statement}")
        except sqlite3.DatabaseError as exc:
            print(f"只读校验通过: {statement} -> {exc}")
    source.close()
    candidate.close()


if __name__ == "__main__":
    main()
