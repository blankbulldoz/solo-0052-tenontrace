#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
铸样迁移评审包 · 离线复算器（仅依赖 Python 标准库 + sqlite3）。

职责：
  1. 校验包内 SHA256SUMS.txt / MANIFEST.json 声明的字节指纹；
  2. 打开源库与候选库，执行 integrity_check / foreign_key_check 与结构核对；
  3. 逐条执行 sql/ 下的审计 SQL 与探针 SQL（文件内用 ATTACH 挂 src/tgt，
     相对路径以包根目录为基准），把结果与 data/frozen_expected.json 对账；
  4. 重算各表内容指纹，并核对 data/snapshots/*.csv 冻结行快照；
  5. 生成 reports/audit_report.md 与 reports/audit_report.json。

退出码：0 = 全部声明结果复算一致；1 = 存在不一致或校验失败。

第三方只需：python3 scripts/run_audit.py   （或 bash scripts/run_audit.sh）
不需要 TenonTrace 工程、不需要网络、不需要 sqlite3 命令行。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sqlite3
import sys
from pathlib import Path

PACK_DEFAULT = Path(__file__).resolve().parent.parent
SQL_DIR = "sql"
DATA_DIR = "data"
REPORT_DIR = "reports"


# --------------------------------------------------------------------------- #
# SQL 脚本切分（识别引号、标识符引号、行/块注释，按分号切语句）
# --------------------------------------------------------------------------- #
def split_sql(text: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    i, n = 0, len(text)
    state = "normal"  # normal | single | double | line_comment | block_comment
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "normal":
            if ch == "-" and nxt == "-":
                state = "line_comment"
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block_comment"
                buf.append(ch)
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                state = "single"
            elif ch == '"':
                state = "double"
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
                i += 1
                continue
            buf.append(ch)
        elif state == "single":
            buf.append(ch)
            if ch == "'":
                if nxt == "'":  # 转义的单引号 ''
                    buf.append(nxt)
                    i += 2
                    continue
                state = "normal"
        elif state == "double":
            buf.append(ch)
            if ch == '"':
                if nxt == '"':
                    buf.append(nxt)
                    i += 2
                    continue
                state = "normal"
        elif state == "line_comment":
            buf.append(ch)
            if ch == "\n":
                state = "normal"
        elif state == "block_comment":
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 2
                state = "normal"
                continue
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def execute_sql_file(conn: sqlite3.Connection, sql_path: Path) -> list[dict]:
    """执行一个 SQL 文件，返回所有产生结果集的语句的列与行。"""
    text = sql_path.read_text(encoding="utf-8")
    results: list[dict] = []
    for stmt in split_sql(text):
        cur = conn.execute(stmt)
        if cur.description is not None:
            results.append({
                "columns": [d[0] for d in cur.description],
                "rows": [list(row) for row in cur.fetchall()],
            })
    return results


def run_sql_file_standalone(pack: Path, sql_rel: str) -> list[dict]:
    """每个 SQL 文件用独立内存连接执行（文件自带 ATTACH src/tgt）。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("PRAGMA query_only=ON")
        return execute_sql_file(conn, pack / sql_rel)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 指纹与 CSV 快照
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _cell_tagged(value) -> bytes:
    if value is None:
        return b"n:"
    if isinstance(value, bool):
        return b"b:" + (b"1" if value else b"0")
    if isinstance(value, int):
        return b"i:" + str(value).encode("utf-8")
    if isinstance(value, float):
        return b"f:" + repr(value).encode("utf-8")
    if isinstance(value, bytes):
        return b"x:" + value.hex().encode("ascii")
    return b"t:" + str(value).encode("utf-8")


def table_fingerprint(db_path: Path, table: str, key_cols: list[str]) -> dict:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        order = ", ".join(f'"{k}"' for k in key_cols)
        rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}').fetchall()
        h = hashlib.sha256()
        for row in rows:
            h.update(b"\x1f".join(_cell_tagged(v) for v in row))
            h.update(b"\x1e")
        return {"rows": len(rows), "content_sha256": h.hexdigest()}
    finally:
        conn.close()


def table_columns(db_path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    finally:
        conn.close()


def pragma_facts(db_path: Path) -> dict:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check")]
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        columns = {t: [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')] for t in tables}
        fk_lists = {
            t: [list(r) for r in conn.execute(f'PRAGMA foreign_key_list("{t}")').fetchall()]
            for t in tables
        }
        return {"integrity_check": integrity, "foreign_key_check_rows": len(fk_violations),
                "foreign_key_check_detail": [list(r) for r in fk_violations],
                "columns": columns, "foreign_key_list": fk_lists}
    finally:
        conn.close()


def render_csv_cell(value, declared_type: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return "x" + value.hex()
    if declared_type == "BLOB":
        return "x" + bytes(value).hex()
    return str(value)


def read_csv_snapshot(pack: Path, spec: dict) -> dict:
    csv_path = pack / spec["csv"]
    db_path = pack / spec["db"]
    table = spec["table"]
    key_cols = spec["key"]
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        csv_rows = list(reader)
    cols = table_columns(db_path, table)
    if header != cols:
        return {"ok": False, "reason": f"CSV 表头 {header} 与库列 {cols} 不一致"}
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        pragma = {r[1]: r[2] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        order = ", ".join(f'"{k}"' for k in key_cols)
        db_rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}').fetchall()
    finally:
        conn.close()
    if len(csv_rows) != len(db_rows):
        return {"ok": False, "reason": f"CSV 行数 {len(csv_rows)} != 库行数 {len(db_rows)}"}
    converted: list[list] = []
    for raw in csv_rows:
        row: list = []
        for name, text in zip(cols, raw):
            dtype = (pragma.get(name) or "").upper()
            if text == "":
                row.append(None)
            elif dtype == "BLOB":
                if not text.startswith("x"):
                    return {"ok": False, "reason": f"BLOB 单元格式异常: {text!r}"}
                row.append(bytes.fromhex(text[1:]))
            elif dtype == "INTEGER":
                row.append(int(text))
            elif dtype == "REAL":
                row.append(float(text))
            else:
                row.append(text)
        converted.append(row)
    if converted != [list(r) for r in db_rows]:
        for idx, (a, b) in enumerate(zip(converted, db_rows)):
            if a != list(b):
                return {"ok": False, "reason": f"第 {idx + 1} 行不一致: CSV={a!r} DB={list(b)!r}"}
        return {"ok": False, "reason": "行集合不一致"}
    return {"ok": True, "rows": len(db_rows)}


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.sql_results: dict[str, list[dict]] = {}
        self.pragma: dict[str, dict] = {}
        self.fingerprints: dict[str, dict] = {}
        self.csv_checks: list[dict] = []
        self.hash_checks: list[dict] = []
        self.failures: list[str] = []

    def gate(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            self.failures.append(f"{name}: {detail}")
        return bool(ok)


def verify_checksums(pack: Path, rep: Report) -> None:
    sums_path = pack / "SHA256SUMS.txt"
    if not sums_path.exists():
        rep.gate("SHA256SUMS.txt 存在", False, "缺少 SHA256SUMS.txt")
        return
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "  " in line:
            expected, rel = line.split("  ", 1)
        elif " *" in line:
            expected, rel = line.split(" *", 1)
        else:
            parts = line.split()
            if len(parts) != 2:
                continue
            expected, rel = parts
        rel = rel.strip().lstrip("./")
        path = pack / rel
        if not path.exists():
            rep.hash_checks.append({"file": rel, "ok": False, "detail": "文件缺失"})
            rep.gate(f"指纹 {rel}", False, "文件缺失")
            continue
        actual = sha256_file(path)
        ok = actual == expected.lower()
        rep.hash_checks.append({"file": rel, "expected": expected.lower(), "actual": actual, "ok": ok})
        rep.gate(f"字节指纹 {rel}", ok, "" if ok else f"期望 {expected} 实际 {actual}")
    manifest_path = pack / "MANIFEST.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for item in manifest.get("files", []):
            path = pack / item["path"]
            if path.exists():
                actual = sha256_file(path)
                rep.gate(f"MANIFEST 指纹 {item['path']}", actual == item["sha256"],
                         f"MANIFEST 声明 {item['sha256']} 实际 {actual}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="铸样迁移评审包离线复算器")
    parser.add_argument("--pack", default=str(PACK_DEFAULT), help="交付包根目录（默认为脚本上级目录）")
    args = parser.parse_args(argv)
    pack = Path(args.pack).resolve()
    os.chdir(pack)  # 使 SQL 文件中的相对 ATTACH 路径 data/... 生效

    rep = Report()
    print(f"[1/5] 校验字节指纹：{pack}")
    verify_checksums(pack, rep)

    expected_path = pack / DATA_DIR / "frozen_expected.json"
    if not expected_path.exists():
        print("缺少 data/frozen_expected.json，无法对账。", file=sys.stderr)
        return 1
    frozen = json.loads(expected_path.read_text(encoding="utf-8"))

    print("[2/5] 打开源库与候选库，执行完整性/引用/结构核对")
    for side, spec in frozen.get("pragma_checks", {}).items():
        db_path = pack / spec["file"]
        facts = pragma_facts(db_path)
        rep.pragma[side] = {"file": spec["file"], **facts}
        rep.gate(f"{side} integrity_check=ok", facts["integrity_check"] == ["ok"],
                 str(facts["integrity_check"]))
        rep.gate(f"{side} foreign_key_check 无违规", facts["foreign_key_check_rows"] == 0,
                 f"{facts['foreign_key_check_rows']} 行违规")
        for table, cols in spec.get("columns", {}).items():
            actual_cols = facts["columns"].get(table)
            rep.gate(f"{side} 列结构 {table}", actual_cols == cols,
                     f"期望 {cols} 实际 {actual_cols}")

    print("[3/5] 执行审计 SQL 与探针 SQL，并与冻结声明对账")
    sql_expected = frozen.get("sql_results", {})
    sql_dir = pack / SQL_DIR
    sql_files = sorted(p.name for p in sql_dir.glob("*.sql"))
    if not sql_files:
        rep.gate("sql/ 下存在 SQL 文件", False, "未找到 .sql")
    for name in sql_files:
        rel = f"{SQL_DIR}/{name}"
        try:
            results = run_sql_file_standalone(pack, rel)
        except sqlite3.Error as exc:
            rep.gate(f"SQL 执行 {name}", False, f"sqlite 错误: {exc}")
            continue
        rep.sql_results[name] = results
        want = sql_expected.get(name)
        if want is None:
            rep.gate(f"冻结结果 {name}", False, "frozen_expected 中无该文件声明")
            continue
        if results != want:
            rep.gate(f"结果复算一致 {name}", False,
                     "结果集与 data/frozen_expected.json 不一致（数据或 SQL 可能被改动）")
        else:
            rep.gate(f"结果复算一致 {name}", True, f"{sum(len(r['rows']) for r in results)} 行")
        if name.startswith("audit_"):
            for rs in results:
                if "verdict" not in rs["columns"]:
                    continue
                vi = rs["columns"].index("verdict")
                verdicts = [row[vi] for row in rs["rows"]]
                bad = [v for v in verdicts if v != "PASS"]
                rep.gate(f"审计判定全 PASS {name}", not bad,
                         f"非 PASS 判定: {bad}" if bad else f"{len(verdicts)} 项检查全部 PASS")

    print("[4/5] 重算内容指纹并核对 CSV 冻结快照")
    for key, spec in frozen.get("table_fingerprints", {}).items():
        side, table = key.split(":", 1)
        db_file = frozen["pragma_checks"][side]["file"]
        fp = table_fingerprint(pack / db_file, table, spec["key"])
        rep.fingerprints[key] = fp
        rep.gate(f"内容指纹 {key}", fp == {"rows": spec["rows"], "content_sha256": spec["content_sha256"]},
                 f"期望 {spec['content_sha256']} 实际 {fp['content_sha256']}")
    for spec in frozen.get("csv_snapshots", []):
        outcome = read_csv_snapshot(pack, spec)
        rep.csv_checks.append({"csv": spec["csv"], **outcome})
        rep.gate(f"CSV 快照一致 {spec['csv']}", outcome["ok"], outcome.get("reason", f"{outcome.get('rows')} 行"))

    print("[5/5] 生成报告")
    report_dir = pack / REPORT_DIR
    report_dir.mkdir(exist_ok=True)
    (report_dir / "audit_report.json").write_text(
        json.dumps({
            "pack": frozen.get("material", {}),
            "overall_pass": not rep.failures,
            "checks": rep.checks,
            "hash_checks": rep.hash_checks,
            "pragma": rep.pragma,
            "sql_results": rep.sql_results,
            "fingerprints": rep.fingerprints,
            "csv_checks": rep.csv_checks,
            "failures": rep.failures,
        }, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8")
    md = render_markdown(pack, frozen, rep)
    (report_dir / "audit_report.md").write_text(md, encoding="utf-8")

    passed = sum(1 for c in rep.checks if c["ok"])
    total = len(rep.checks)
    print(f"\n复算检查 {passed}/{total} 通过。")
    for failure in rep.failures:
        print("  FAIL -", failure)
    print(f"报告已写入 {report_dir / 'audit_report.md'}")
    print("结论：", "PASS —— 第三方仅凭本包即可复现全部声明结果。" if not rep.failures
          else "FAIL —— 存在不一致，请查看 reports/audit_report.md。")
    return 0 if not rep.failures else 1


def md_table(columns: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(columns) + " |",
           "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in rows:
        cells = []
        for v in row:
            if v is None:
                cells.append("NULL")
            elif isinstance(v, (dict, list)):
                cells.append(json.dumps(v, ensure_ascii=False))
            else:
                cells.append(str(v).replace("\n", " ").replace("|", "\\|"))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def render_markdown(pack: Path, frozen: dict, rep: Report) -> str:
    material = frozen.get("material", {})
    lines = [
        "# 铸样迁移评审包 · 离线复算报告",
        "",
        f"- 材料：{material.get('title', '铸样迁移评审离线复算材料')}",
        f"- 材料日期：{material.get('material_date', '')}　评审窗口：{material.get('review_window', '')}",
        f"- 复算器：`scripts/run_audit.py`（Python 标准库，离线）",
        f"- 总体结论：**{'PASS —— 全部声明结果复算一致' if not rep.failures else 'FAIL —— 存在不一致'}**",
        "",
        "## 1. 字节指纹校验",
        "",
        f"共校验 {len(rep.hash_checks)} 个交付文件（SHA256SUMS.txt + MANIFEST.json）。",
        "",
    ]
    if rep.hash_checks:
        lines += [md_table(["文件", "SHA-256（前 16 位）", "结果"],
                           [[h["file"], h["actual"][:16], "OK" if h["ok"] else "MISMATCH"]
                            for h in rep.hash_checks]), ""]
    lines += ["## 2. 数据库完整性与引用 PRAGMA", ""]
    for side, facts in rep.pragma.items():
        lines += [
            f"### {side}：`{facts['file']}`",
            "",
            f"- `PRAGMA integrity_check`：{', '.join(facts['integrity_check'])}",
            f"- `PRAGMA foreign_key_check` 违规行数：{facts['foreign_key_check_rows']}",
            f"- 列结构：",
            "",
            md_table(["表", "列"], [[t, ", ".join(cs)] for t, cs in facts["columns"].items()]),
            "",
        ]
    lines += ["## 3. 两条审计 SQL 的判定网格", ""]
    for name in sorted(n for n in rep.sql_results if n.startswith("audit_")):
        results = rep.sql_results[name]
        lines += [f"### `sql/{name}`", ""]
        for rs in results:
            lines.append(md_table(rs["columns"], rs["rows"]))
            lines.append("")
    lines += ["## 4. 三条现场探针结果（冻结快照）", ""]
    for name in sorted(n for n in rep.sql_results if n.startswith("probe_")):
        results = rep.sql_results[name]
        lines += [f"### `sql/{name}`", ""]
        for rs in results:
            lines.append(md_table(rs["columns"], rs["rows"]))
            lines.append("")
    lines += ["## 5. 表内容指纹与 CSV 冻结投影", ""]
    fp_rows = [[k, str(v["rows"]), v["content_sha256"]] for k, v in rep.fingerprints.items()]
    if fp_rows:
        lines += [md_table(["表（库:表）", "行数", "内容指纹 content_sha256"], fp_rows), ""]
    csv_rows = [[c["csv"], "OK" if c["ok"] else "MISMATCH", c.get("rows", c.get("reason", ""))]
                for c in rep.csv_checks]
    if csv_rows:
        lines += [md_table(["CSV 快照", "结果", "行数/原因"], csv_rows), ""]
    lines += ["## 6. 检查汇总", ""]
    lines += [md_table(["检查项", "结果", "细节"],
                       [[c["check"], "PASS" if c["ok"] else "FAIL", c["detail"]] for c in rep.checks]),
              ""]
    if rep.failures:
        lines += ["## 失败项", ""] + [f"- {f}" for f in rep.failures] + [""]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
