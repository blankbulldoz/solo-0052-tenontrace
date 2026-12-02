"""直接 SQL 对照证据：查询目录、同构候选复制品、Markdown/.SQL 渲染。

所有结论性查询都在这里以具名 SQL 给出，既可被 run_diagnosis.py 自动执行并落盘，
也可把导出的 direct_sql_checks.sql 交给任意 sqlite3 客户端手工复跑。

复制品（replica_*）不是工作台登记的候选，而是用 tenontrace 自己的
ddl.create_table / copy_rows.copy_table 按冻结计划原样重建的目标库，
用于在“阻塞演练不保存 candidate 字节”的情况下仍能对目标侧跑直接 SQL。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tenontrace.catalog import catalog  # noqa: E402
from tenontrace.ddl import create_indexes, create_table  # noqa: E402
from tenontrace.engine import image_connection  # noqa: E402
from tenontrace.copy_rows import copy_table  # noqa: E402
from tenontrace.wire import digest  # noqa: E402


# ---------------------------------------------------------------------------
# 具名直接 SQL（纯 SQL，不含点命令，sqlite3 CLI 与 Python 均可执行）
# ---------------------------------------------------------------------------

SQL_PRIMITIVES = """
-- 语义原语：同一对文本在 BINARY / NOCASE 下的相等性，以及前导零的数值归并
SELECT 'Grid-A' = 'grid-a' COLLATE BINARY  AS case_eq_binary,
       'Grid-A' = 'grid-a' COLLATE NOCASE  AS case_eq_nocase,
       'Grid-A' = 'GRID-A' COLLATE NOCASE  AS case_upper_eq_nocase,
       '01' = '1' COLLATE BINARY           AS zero_text_eq_binary,
       CAST('01' AS INTEGER)               AS zero_text_cast_int,
       CAST('07' AS INTEGER)               AS zero_text_cast_int_7,
       1 = CAST('01' AS INTEGER)           AS zero_numeric_eq;
"""

SQL_CASE_MATRIX_SOURCE = """
-- G1 源端逐行对照：父键携带 NOCASE 排序；显式 BINARY 谓词应判不等，NOCASE/列默认应判等
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       typeof(p.grid_code) AS p_type, typeof(c.grid_code) AS c_type,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_explicit_binary,
       (p.grid_code = c.grid_code) AS eq_column_default_collation,
       (p.grid_code COLLATE NOCASE = c.grid_code COLLATE NOCASE) AS eq_nocase
FROM charge_nc c
JOIN grid_nc p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;
"""

SQL_ZERO_MATRIX_SOURCE = """
-- G2 源端逐行对照：父 cell_no 为 INTEGER 存储，子 cell_no 为带前导零 TEXT
-- 列间比较按亲和规则做数值归并（eq_column_affinity=1）；
-- 一旦把两侧都压成规范 TEXT 再按 BINARY 比较（eq_text_binary），'01' 与 '1' 不等
SELECT c.charge_id,
       p.cell_no AS parent_cell, typeof(p.cell_no) AS p_type, hex(p.cell_no) AS p_hex,
       c.cell_no AS child_cell, typeof(c.cell_no) AS c_type, hex(c.cell_no) AS c_hex,
       (p.cell_no = c.cell_no) AS eq_column_affinity,
       (CAST(p.cell_no AS TEXT) COLLATE BINARY = c.cell_no COLLATE BINARY) AS eq_text_binary,
       (p.cell_no = CAST(c.cell_no AS INTEGER)) AS eq_numeric_coercion
FROM charge_zp c
JOIN grid_zp p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;
"""

SQL_CASE_MATRIX_TARGET = """
-- 目标侧（STRICT + 默认 BINARY，DDL 不带 COLLATE）：同一份投影文本
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;
"""

SQL_ZERO_MATRIX_TARGET_A = """
-- P0 复制品：父 cell_no STRICT INTEGER（keep），子 cell_no STRICT ANY（keep 文本 '01'）
SELECT c.charge_id,
       p.cell_no AS parent_cell, typeof(p.cell_no) AS p_type,
       c.cell_no AS child_cell, typeof(c.cell_no) AS c_type,
       (p.cell_no = c.cell_no) AS eq_column_affinity
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;
"""

SQL_ZERO_MATRIX_TARGET_B = """
-- P1 复制品：两侧键均为 STRICT TEXT/BINARY；父值经 integer_text 成为 '1'/'7'，子值保留 '01'/'07'
SELECT c.charge_id,
       p.cell_no AS parent_cell, hex(p.cell_no) AS p_hex,
       c.cell_no AS child_cell, hex(c.cell_no) AS c_hex,
       (p.cell_no COLLATE BINARY = c.cell_no COLLATE BINARY) AS eq_binary
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;
"""

SQL_COUNTS = """
SELECT 'grid_case' AS table_name, COUNT(*) AS rows FROM grid_case
UNION ALL SELECT 'charge_case', COUNT(*) FROM charge_case
UNION ALL SELECT 'grid_zero', COUNT(*) FROM grid_zero
UNION ALL SELECT 'charge_zero', COUNT(*) FROM charge_zero
UNION ALL SELECT 'key_crosswalk', COUNT(*) FROM key_crosswalk
ORDER BY table_name;
"""

SQL_CANONICAL_UNMATCHED = """
-- 新方案封存库：两条复合外键的未匹配子行必须为 0
SELECT 'charge_case->grid_case' AS fk_pair, COUNT(*) AS unmatched
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
WHERE p.grid_code IS NULL
UNION ALL
SELECT 'charge_zero->grid_zero', COUNT(*)
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
WHERE p.grid_code IS NULL;
"""

SQL_CROSSWALK = "SELECT crosswalk_id, mechanism, object_table, row_ref, source_key_json, canonical_key_json, disposition FROM key_crosswalk ORDER BY crosswalk_id;"

SQL_CASE_FIX_MATRIX = """
-- 结构修复反证库（replica_nocase_fix.sqlite）：目标父键 grid_code 显式携带 COLLATE NOCASE
-- 投影值与 P0 完全相同（keep）；原始 JOIN 走父键 NOCASE 全部匹配，
-- 而显式 BINARY 谓词仍判异——证明起作用的是排序序列而非值被改写。
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary,
       (p.grid_code = c.grid_code) AS eq_parent_default_nocase
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;
"""


def export_sql_file() -> str:
    """把上述具名查询导出为可手工复跑的 .sql（PRAGMA 部分由 runner 补充说明）。"""
    blocks = [
        ("r051 直接 SQL 对照证据（TenonTrace 场景 r051-key-drift）",
         "-- 本文件按节标注了各自的目标库；逐节执行，例如：\n"
         "--   sqlite3 out/artifacts/source_r051.sqlite            < 第 0-2 节\n"
         "--   sqlite3 out/artifacts/replica_naive.sqlite         < 第 3-4 节\n"
         "--   sqlite3 out/artifacts/replica_text_unify.sqlite    < 第 5 节\n"
         "--   sqlite3 out/artifacts/replica_nocase_fix.sqlite    < 第 6 节\n"
         "--   sqlite3 out/artifacts/imprint_canonical.sqlite    < 第 7-9 节\n"
         "-- 容器无 sqlite3 CLI 时，run_diagnosis.py 已用 Python 执行全部语句并渲染 evidence/sql_evidence.md；\n"
         "-- PRAGMA foreign_key_check / index_xinfo 的结果见同一证据文件第 1 节。\n"),
        ("0. 语义原语（可在任意库执行）", SQL_PRIMITIVES),
        ("1. 事故源库 D1：G1 大小写组逐行对照（对 source_r051.sqlite 执行）", SQL_CASE_MATRIX_SOURCE),
        ("2. 事故源库 D1：G2 前导零组逐行对照（对 source_r051.sqlite 执行）", SQL_ZERO_MATRIX_SOURCE),
        ("3. P0 同构复制品：目标大小写组（对 replica_naive.sqlite 执行）", SQL_CASE_MATRIX_TARGET),
        ("4. P0 同构复制品：目标零组类型保持（对 replica_naive.sqlite 执行）", SQL_ZERO_MATRIX_TARGET_A),
        ("5. P1 同构复制品：目标零组统一 TEXT（对 replica_text_unify.sqlite 执行）", SQL_ZERO_MATRIX_TARGET_B),
        ("6. 类 A 结构修复反证：NOCASE 目标矩阵（对 replica_nocase_fix.sqlite 执行；该库由 run_diagnosis 生成）",
         SQL_CASE_FIX_MATRIX),
        ("7. 新方案封存库 D3：行数（对 imprint_canonical.sqlite 执行）", SQL_COUNTS),
        ("8. 新方案封存库 D3：外键未匹配计数（对 imprint_canonical.sqlite 执行）", SQL_CANONICAL_UNMATCHED),
        ("9. 规范化对照表（对 source_canonical.sqlite / imprint_canonical.sqlite 执行）", SQL_CROSSWALK),
    ]
    out = []
    for title, sql in blocks:
        out.append(f"-- {'=' * 70}\n-- {title}\n-- {'=' * 70}\n{sql.strip()}\n")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 执行辅助
# ---------------------------------------------------------------------------

def _display(value):
    if isinstance(value, bytes):
        return f"x'{value.hex()}'"
    return value


def run_select(db: sqlite3.Connection, sql: str):
    cur = db.execute(sql)
    columns = [d[0] for d in cur.description] if cur.description else []
    rows = [[_display(v) for v in row] for row in cur.fetchall()]
    return {"sql": sql.strip(), "columns": columns, "rows": rows}


def run_pragma(db: sqlite3.Connection, pragma: str):
    cur = db.execute(f"PRAGMA {pragma}")
    columns = [d[0] for d in cur.description] if cur.description else []
    rows = [[_display(v) for v in row] for row in cur.fetchall()]
    return {"pragma": pragma, "columns": columns, "rows": rows}


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def source_catalog_facts(path: Path) -> dict:
    """采集源库的 DDL、外键清单、索引排序序列与 foreign_key_check。"""
    db = open_ro(path)
    try:
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        ddl = run_select(db,
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")
        fk = {t: run_pragma(db, f"foreign_key_list({t})") for t in tables}
        indexes = {}
        for t in tables:
            indexes[t] = []
            for _seq, index, unique, origin, partial in db.execute(f"PRAGMA index_list({t})"):
                xinfo = run_pragma(db, f"index_xinfo({index})")
                indexes[t].append({"index": index, "unique": bool(unique), "origin": origin,
                                   "partial": bool(partial), "xinfo": xinfo})
        fk_check = run_pragma(db, "foreign_key_check")
        return {"path": str(path), "tables": tables, "ddl": ddl,
                "foreign_keys": fk, "indexes": indexes, "foreign_key_check": fk_check}
    finally:
        db.close()


QUERY_REGISTRY = {
    "SQL_PRIMITIVES": SQL_PRIMITIVES,
    "SQL_CASE_MATRIX_SOURCE": SQL_CASE_MATRIX_SOURCE,
    "SQL_ZERO_MATRIX_SOURCE": SQL_ZERO_MATRIX_SOURCE,
    "SQL_CASE_MATRIX_TARGET": SQL_CASE_MATRIX_TARGET,
    "SQL_ZERO_MATRIX_TARGET_A": SQL_ZERO_MATRIX_TARGET_A,
    "SQL_ZERO_MATRIX_TARGET_B": SQL_ZERO_MATRIX_TARGET_B,
    "SQL_COUNTS": SQL_COUNTS,
    "SQL_CANONICAL_UNMATCHED": SQL_CANONICAL_UNMATCHED,
    "SQL_CROSSWALK": SQL_CROSSWALK,
}


def run_registry_queries(path: Path, ids: list[str]) -> list[dict]:
    db = open_ro(path)
    try:
        return [{"id": qid, **run_select(db, QUERY_REGISTRY[qid])} for qid in ids]
    finally:
        db.close()


def build_replica(plan: dict, source_bytes: bytes, out_path: Path) -> dict:
    """用工作台同一套 ddl/copy 模块按计划重建目标，落盘并返回 FK 检查事实。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with image_connection(source_bytes) as source, image_connection() as target:
        origins = {t["name"]: t for t in catalog(source)["tables"]}
        target.execute("BEGIN")
        for table in plan["targets"]:
            create_table(target, table)
        for table in plan["targets"]:
            copy_table(source, target, table, origins[table["source"]])
        for table in plan["targets"]:
            create_indexes(target, table)
        fk_findings = [
            {"table": t, "rowid": key, "parent": parent, "reference": ref}
            for t, key, parent, ref in target.execute("PRAGMA foreign_key_check").fetchall()
        ]
        target.execute("COMMIT")
        data = target.serialize()
    out_path.write_bytes(data)
    return {"path": str(out_path), "bytes": len(data), "sha256": digest(data),
            "foreign_key_check": fk_findings}


def prove_nocase_target_fix(p0_plan: dict, source_bytes: bytes, out_path: Path) -> dict:
    """类 A 结构修复反证：目标父键列保留源端 NOCASE 排序（计划契约扩展点）。

    表结构与 ddl.create_table 的产物一致（STRICT, WITHOUT ROWID、显式复合 FK），
    唯一差别是父键 grid_code 的 DDL 带 `COLLATE NOCASE`；行仍由同一 copy_table
    + 同一 keep 投影写入。若 foreign_key_check 为空，则证明“把排序序列带进目标”
    即可在不改写任何值的前提下消除大小写组孤行。
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    case_tables = {t["name"]: t for t in p0_plan["targets"] if t["name"] in ("grid_case", "charge_case")}
    with image_connection(source_bytes) as source, image_connection() as target:
        origins = {t["name"]: t for t in catalog(source)["tables"]}
        target.execute("BEGIN")
        target.execute('''
            CREATE TABLE "grid_case" (
                "grid_code" TEXT COLLATE NOCASE NOT NULL,
                "bay_no" INTEGER NOT NULL,
                "label" TEXT,
                PRIMARY KEY ("grid_code", "bay_no")
            ) STRICT, WITHOUT ROWID
        ''')
        target.execute('''
            CREATE TABLE "charge_case" (
                "charge_id" INTEGER PRIMARY KEY,
                "grid_code" TEXT NOT NULL,
                "bay_no" INTEGER NOT NULL,
                "load_ref" TEXT,
                FOREIGN KEY ("grid_code", "bay_no") REFERENCES "grid_case"("grid_code", "bay_no")
            ) STRICT
        ''')
        target.execute('CREATE INDEX "charge_case_fk" ON "charge_case" ("grid_code", "bay_no")')
        copy_table(source, target, case_tables["grid_case"], origins["grid_nc"])
        copy_table(source, target, case_tables["charge_case"], origins["charge_nc"])
        fk_findings = [
            {"table": t, "rowid": key, "parent": parent, "reference": ref}
            for t, key, parent, ref in target.execute("PRAGMA foreign_key_check").fetchall()
        ]
        matrix = run_select(target, SQL_CASE_FIX_MATRIX)
        target.execute("COMMIT")
        data = target.serialize()
    out_path.write_bytes(data)
    return {"path": str(out_path), "bytes": len(data), "sha256": digest(data),
            "foreign_key_check": fk_findings, "matrix": matrix}


def markdown_table(columns: list[str], rows: list[list]) -> str:
    if not columns:
        return "（无结果集）\n"
    header = "| " + " | ".join(columns) + " |"
    sep = "| " + " | ".join(["---"] * len(columns)) + " |"

    def cell(v):
        if v is None:
            return "`NULL`"
        if v == "":
            return '`""`'
        text = str(v).replace("|", "\\|").replace("\n", " ⏎ ")
        return f"`{text}`" if len(text) <= 80 else f"`{text[:77]}…`"

    body = ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return "\n".join([header, sep, *body]) + "\n"


def render_query_md(result: dict) -> str:
    title = result.get("id") or result.get("pragma") or "query"
    kind = "PRAGMA" if "pragma" in result else "SQL"
    stmt = result.get("pragma") and f"PRAGMA {result['pragma']};" or result["sql"]
    return (f"#### {title}（{kind}）\n\n```sql\n{stmt}\n```\n\n"
            + markdown_table(result["columns"], result["rows"]))
