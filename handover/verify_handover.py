#!/usr/bin/env python3
"""铸样交接件 · 独立证据核验（仅用 Python 标准库）。

不导入 tenontrace，直接重新打开快照、候选库和 evidence/*.json，
逐条核对交接结论。退出码 0 表示全部通过，1 表示有结论与证据不符。

    python3 handover/verify_handover.py
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EVID = ROOT / "evidence"
SNAP = ROOT / "snapshots"
ART = ROOT / "artifacts"
STATE = ROOT / "state" / "control.sqlite"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(name: str):
    return json.loads((EVID / name).read_text(encoding="utf-8"))


def ro_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


class Report:
    def __init__(self):
        self.checks: list[dict] = []

    def check(self, cid: str, desc: str, ok: bool, detail=None):
        self.checks.append({"id": cid, "desc": desc, "ok": bool(ok),
                            "detail": detail if detail is not None else {}})
        return ok

    @property
    def ok(self) -> bool:
        return all(c["ok"] for c in self.checks)


def _table_columns(con: sqlite3.Connection, table: str) -> dict:
    return {r["name"]: (r["type"], r["pk"]) for r in con.execute(f'PRAGMA table_info("{table}")')}


def _integrity_ok(con: sqlite3.Connection) -> tuple[bool, list]:
    integrity = [r[0] for r in con.execute("PRAGMA integrity_check(10)")]
    fk = [list(r) for r in con.execute("PRAGMA foreign_key_check")]
    return integrity == ["ok"] and not fk, {"integrity": integrity, "fk_violations": fk}


def run_verification() -> dict:
    rep = Report()

    # 0) 清单与快照摘要 -------------------------------------------------
    manifest_path = EVID / "manifest.json"
    rep.check("manifest_exists", "evidence/manifest.json 存在", manifest_path.exists())
    if not manifest_path.exists():
        return _finalize(rep)
    manifest = load_json("manifest.json")

    for key, snap in manifest["snapshots"].items():
        p = ROOT / snap["file"]
        ok = p.exists() and sha256_file(p) == snap["sha256"]
        rep.check(f"snapshot-digest-{key}", f"快照 {snap['file']} 存在且 SHA-256 与清单一致",
                  ok, {"expected": snap["sha256"], "actual": sha256_file(p) if p.exists() else None})

    bundles = {}
    for label in ("baseline-example", "plan-a", "plan-b", "probe-id-keep",
                  "probe-id-integer-key", "probe-weight-keep", "probe-weight-integer"):
        p = EVID / f"run-{label}.json"
        if not p.exists():
            rep.check(f"bundle-{label}", f"凭证包 run-{label}.json 存在", False)
            continue
        bundles[label] = load_json(f"run-{label}.json")
        rep.check(f"bundle-{label}", f"凭证包 run-{label}.json 可解析", True,
                 {"status": bundles[label]["receipt"]["status"]})

    # 1) 通过凭证的候选文件摘要必须与凭证绑定的候选摘要一致 -------------
    for label in ("baseline-example", "plan-a", "plan-b", "probe-id-keep", "probe-weight-keep"):
        b = bundles.get(label)
        if not b:
            continue
        r = b["receipt"]
        art = b.get("artifact")
        if r["status"] != "passed":
            rep.check(f"artifact-{label}", f"{label} 应为通过演练", False, {"status": r["status"]})
            continue
        p = ART / Path(art["file"]).name if art else None
        ok = bool(p and p.exists() and sha256_file(p) == r["candidate"] == art["sha256"])
        rep.check(f"artifact-digest-{label}",
                  f"{label} 候选库字节 SHA-256 等于凭证 candidate 与封存摘要",
                  ok, {"receipt_candidate": r["candidate"], "file_sha": sha256_file(p) if p and p.exists() else None})

    # 2) 基线示例：3840 与源文本 ----------------------------------------
    base_art = ART / "baseline-example-candidate.sqlite"
    if base_art.exists():
        con = ro_db(base_art)
        ok_int, int_detail = _integrity_ok(con)
        total = con.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]
        cols = _table_columns(con, "cast_piece")
        con.close()
        rep.check("baseline-3840", "基线示例候选 cast_piece.mass_mg 合计 = 3840",
                  total == 3840 and ok_int and "mass_mg" in cols,
                  {"sum_mass_mg": total, **int_detail, "columns": sorted(cols)})
    base_src = SNAP / "baseline-example.sqlite"
    if base_src.exists():
        con = ro_db(base_src)
        txt = con.execute("SELECT mass_text FROM ingot WHERE serial=401").fetchone()[0]
        con.close()
        rep.check("baseline-source-text", "基线源 ingot(serial=401).mass_text 仍为原文 '1250'",
                  txt == "1250", {"mass_text": txt})
    bb = bundles.get("baseline-example")
    if bb:
        rep.check("baseline-bundle-query", "基线凭证包记录的合计查询为 3840",
                  bb.get("queries", {}).get("sum_mass_mg") == 3840, bb.get("queries"))
        rowmap = {t["table"]: t["rows"] for t in bb["receipt"]["tables"]}
        rep.check("baseline-rowcounts", "基线凭证行数 heat_cell=3 cast_piece=4 assay_log=3",
                  rowmap == {"heat_cell": 3, "cast_piece": 4, "assay_log": 3}, rowmap)

    # 3) 方案甲：原文逐字保留，001/1 仍是两个 TEXT 主键 -----------------
    pa = ART / "plan-a-text-candidate.sqlite"
    if pa.exists():
        con = ro_db(pa)
        ok_int, int_detail = _integrity_ok(con)
        cols = _table_columns(con, "cast_piece")
        n = con.execute("SELECT count(*) FROM cast_piece").fetchone()[0]
        pair = [dict(r) for r in con.execute(
            "SELECT piece_no, typeof(mass_text) AS tc, mass_text, weight_basis "
            "FROM cast_piece WHERE piece_no IN ('001','1') ORDER BY piece_no COLLATE BINARY")]
        basis = con.execute("SELECT count(DISTINCT weight_basis) FROM cast_piece").fetchone()[0]
        con.execute(f"ATTACH '{SNAP / 'cast_handover.sqlite'}' AS src")
        mismatches = con.execute(
            "SELECT count(*) FROM src.cast_piece s JOIN cast_piece t ON s.piece_no = t.piece_no "
            "WHERE NOT (s.mass_text IS t.mass_text)").fetchone()[0]
        con.close()
        expected_pair = [
            {"piece_no": "001", "tc": "text", "mass_text": "1250", "weight_basis": "old_display_text"},
            {"piece_no": "1", "tc": "text", "mass_text": "1250", "weight_basis": "old_display_text"},
        ]
        rep.check("plan-a-text-contract",
                  "方案甲：重量列为 TEXT 且与源 mass_text 逐行 IS 相等（含 NULL）",
                  ok_int and "mass_text" in cols and "mass_mg" not in cols and n == 11
                  and mismatches == 0 and basis == 1,
                  {"rows": n, "text_mismatches": mismatches, "integrity": int_detail})
        rep.check("plan-a-001-vs-1",
                  "方案甲候选中 '001' 与 '1' 均为 TEXT 主键且展示文本各自保留",
                  pair == expected_pair, {"pair": pair})
    ba = bundles.get("plan-a")
    if ba:
        rowmap = {t["table"]: t["rows"] for t in ba["receipt"]["tables"]}
        rep.check("plan-a-receipt-passed", "方案甲凭证 status=passed 且行数 3/11/5",
                  ba["receipt"]["status"] == "passed"
                  and rowmap == {"heat_cell": 3, "cast_piece": 11, "assay_log": 5},
                  {"status": ba["receipt"]["status"], "rows": rowmap})

    # 4) 方案乙：重量只能是整数，合计 8240，与规范文本一一对应 ----------
    pb = ART / "plan-b-integer-candidate.sqlite"
    if pb.exists():
        con = ro_db(pb)
        ok_int, int_detail = _integrity_ok(con)
        cols = _table_columns(con, "cast_piece")
        total = con.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]
        nonnull = con.execute("SELECT count(mass_mg) FROM cast_piece").fetchone()[0]
        bad_type = con.execute(
            "SELECT count(*) FROM cast_piece WHERE mass_mg IS NOT NULL AND typeof(mass_mg)!='integer'").fetchone()[0]
        null_010 = con.execute("SELECT mass_mg FROM cast_piece WHERE piece_no='010'").fetchone()[0]
        basis = con.execute("SELECT DISTINCT weight_basis FROM cast_piece").fetchall()
        con.execute(f"ATTACH '{SNAP / 'cast_handover.sqlite'}' AS src")
        bad_value = con.execute(
            "SELECT count(*) FROM src.cast_piece s JOIN cast_piece t ON s.piece_no=t.piece_no "
            "WHERE s.mass_text IS NOT NULL AND t.mass_mg != CAST(s.mass_text AS INTEGER)").fetchone()[0]
        tag_gap = con.execute(
            "SELECT count(*) FROM (SELECT piece_no FROM src.cast_piece EXCEPT "
            "SELECT piece_no FROM cast_piece)").fetchone()[0]
        pair = [dict(r) for r in con.execute(
            "SELECT piece_no, typeof(piece_no) AS id_type FROM cast_piece "
            "WHERE piece_no IN ('001','1') ORDER BY piece_no COLLATE BINARY")]
        con.close()
        rep.check("plan-b-integer-contract",
                  "方案乙：mass_mg 全为 INTEGER、合计 8240、10 个非空、'010' 为空、值与规范文本一致",
                  ok_int and "mass_mg" in cols and "mass_text" not in cols and total == 8240
                  and nonnull == 10 and bad_type == 0 and null_010 is None and bad_value == 0
                  and tag_gap == 0 and [r["weight_basis"] for r in basis] == ["integer_mg_canonical"],
                  {"sum": total, "nonnull": nonnull, "bad_type": bad_type,
                   "null_010": null_010, "bad_value": bad_value, "tag_gap": tag_gap,
                   "integrity": int_detail})
        rep.check("plan-b-id-unchanged",
                  "方案乙只改重量契约：piece_no 仍是 TEXT，'001' 与 '1' 保持两个标识",
                  pair == [{"piece_no": "001", "id_type": "text"},
                           {"piece_no": "1", "id_type": "text"}], {"pair": pair})
    bb2 = bundles.get("plan-b")
    if bb2:
        rowmap = {t["table"]: t["rows"] for t in bb2["receipt"]["tables"]}
        rep.check("plan-b-receipt-passed", "方案乙凭证 status=passed 且行数 3/11/5",
                  bb2["receipt"]["status"] == "passed"
                  and rowmap == {"heat_cell": 3, "cast_piece": 11, "assay_log": 5},
                  {"status": bb2["receipt"]["status"], "rows": rowmap})

    # 5) 甲/乙对照 ------------------------------------------------------
    cmp_path = EVID / "compare-plan-a-plan-b.json"
    if cmp_path.exists():
        cmp = load_json("compare-plan-a-plan-b.json")
        states = {t["table"]: t["state"] for t in cmp["tables"]}
        rep.check("compare-ab",
                  "对照结果：heat_cell=equal、assay_log=equal、cast_piece=changed，同来源不同字节",
                  cmp["same_source"] is True and cmp["same_bytes"] is False
                  and states == {"heat_cell": "equal", "cast_piece": "changed", "assay_log": "equal"},
                  {"states": states, "same_source": cmp["same_source"], "same_bytes": cmp["same_bytes"]})

    # 6) 001/1 探针 -----------------------------------------------------
    idk = bundles.get("probe-id-keep")
    idk_art = ART / "probe-id-keep-candidate.sqlite"
    if idk and idk_art.exists():
        con = ro_db(idk_art)
        rows = [dict(r) for r in con.execute(
            "SELECT tag, typeof(tag) AS tc FROM piece_tag_keep ORDER BY tag COLLATE BINARY")]
        con.close()
        rep.check("probe-id-keep", "标识 keep 探针通过且 '001'/'1'/'002' 三个 TEXT 键并存",
                  idk["receipt"]["status"] == "passed"
                  and rows == [{"tag": "001", "tc": "text"}, {"tag": "002", "tc": "text"},
                               {"tag": "1", "tc": "text"}], {"rows": rows})
    idi = bundles.get("probe-id-integer-key")
    if idi:
        err = idi["receipt"].get("error") or {}
        details = err.get("details") or {}
        rep.check("probe-id-integer-blocked",
                  "标识整数主键探针被 cast_text 阻塞，定位到目标列 tag_id 与来源键 ['text','001']",
                  idi["receipt"]["status"] == "blocked" and err.get("code") == "cast_text"
                  and err.get("stage") == "copy" and details.get("column") == "tag_id"
                  and details.get("source_key") == [["text", "001"]],
                  {"error": err})

    wk = bundles.get("probe-weight-keep")
    wk_art = ART / "probe-weight-keep-candidate.sqlite"
    if wk and wk_art.exists():
        con = ro_db(wk_art)
        rows = {r["tag"]: (r["mass_text"], r["tc"]) for r in con.execute(
            "SELECT tag, mass_text, typeof(mass_text) AS tc FROM weight_writing_keep")}
        con.close()
        expect = {"W-DEC": ("1250.0", "text"), "W-SEP": ("1,500", "text"),
                  "W-SPC": (" 990 ", "text"), "W-TXT": ("待定", "text"),
                  "W-OK": ("1250", "text"), "W-NUL": (None, "null")}
        rep.check("probe-weight-keep", "重量原样探针保留全部六种写法（含空格/逗号/中文/NULL）",
                  wk["receipt"]["status"] == "passed" and rows == expect, {"rows": rows})
    wi = bundles.get("probe-weight-integer")
    if wi:
        err = wi["receipt"].get("error") or {}
        details = err.get("details") or {}
        rep.check("probe-weight-integer-blocked",
                  "重量整数探针在首个非规范行 W-DEC('1250.0') 被 cast_text 阻塞，定位 mass_mg",
                  wi["receipt"]["status"] == "blocked" and err.get("code") == "cast_text"
                  and err.get("stage") == "copy" and details.get("column") == "mass_mg"
                  and details.get("source_key") == [["text", "W-DEC"]],
                  {"error": err})

    # 7) 001/1 事实与朴素归一冲突 --------------------------------------
    facts_path = EVID / "id-001-vs-1-facts.json"
    if facts_path.exists():
        facts = load_json("id-001-vs-1-facts.json")
        ep = facts["equality_probes"]
        ro = facts["projection_rule_outcomes"]
        rep.check("id-facts-byte-level",
                  "事实文件记录 '001'≠'1'（默认/BINARY 比较均为假）且各一行",
                  ep["eq_default"] == 0 and ep["eq_binary"] == 0 and ep["count_001"] == 1
                  and ep["count_1"] == 1 and ep["distinct_tags"] == 11, ep)
        rep.check("id-facts-projection-rules",
                  "规则回放：keep 保留 '001'；text_integer 下 '1'→1、'001' 报 cast_text",
                  ro["keep"]["001"]["ok"] and ro["keep"]["001"]["value"] == "001"
                  and ro["text_integer"]["1"]["ok"] and ro["text_integer"]["1"]["value"] == 1
                  and (not ro["text_integer"]["001"]["ok"])
                  and ro["text_integer"]["001"]["error_code"] == "cast_text", ro)
        rep.check("id-facts-coincidence",
                  "事实文件确认两行除编号/班组外属性签名相同（疑似同一铸样）",
                  facts["pair_attribute_signature_equal_except_tag_and_shift"] is True)

    col_path = EVID / "id-normalize-collision.json"
    if col_path.exists():
        col = load_json("id-normalize-collision.json")
        failed = [a for a in col["attempts"] if not a["inserted"]]
        rep.check("id-naive-collision",
                  "朴素 int 归一使 '001' 与 '1' 竞争同一 INTEGER 主键并触发唯一约束冲突",
                  len(failed) == 1 and "UNIQUE" in failed[0]["sqlite_message"].upper()
                  and col["rows_that_loaded"] == [[1, "001"], [2, "002"]], col)

    # 8) 控制库履历可查：manifest 中七次演练记录都能按编号读回且状态一致；
    #    单独重跑某个方案会追加新记录，因此这里只要求基线履历齐全、计数不少于基线。
    if STATE.exists():
        try:
            con = ro_db(STATE)
            counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                      for t in ("cartridge", "blueprint", "rehearsal", "imprint")}
            missing = []
            for key, summary in manifest.get("runs", {}).items():
                rid = summary.get("rehearsal_id")
                row = con.execute("SELECT receipt FROM rehearsal WHERE id=?", (rid,)).fetchone()
                if row is None:
                    missing.append(f"{key}#rehearsal{rid}")
                    continue
                stored = json.loads(row[0])
                if stored.get("status") != summary.get("status"):
                    missing.append(f"{key}#status")
            con.close()
            rep.check("control-db-history",
                      "交接控制库保留 4 登记/7 计划/7 演练/5 封存基线，且清单记录可按编号读回",
                      counts["cartridge"] >= 4 and counts["blueprint"] >= 7
                      and counts["rehearsal"] >= 7 and counts["imprint"] >= 5
                      and not missing,
                      {"counts": counts, "missing": missing})
        except sqlite3.DatabaseError as exc:
            rep.check("control-db-history", "交接控制库可只读打开", False, {"sqlite": str(exc)})

    return _finalize(rep)


def _finalize(rep: Report) -> dict:
    report = {"ok": rep.ok, "total": len(rep.checks),
               "passed": sum(1 for c in rep.checks if c["ok"]),
               "failed": sum(1 for c in rep.checks if not c["ok"]),
               "checks": rep.checks}
    (EVID / "verification-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def format_report(report: dict) -> str:
    lines = ["", "=== 铸样交接件独立核验 ==="]
    for c in report["checks"]:
        mark = "PASS" if c["ok"] else "FAIL"
        lines.append(f"[{mark}] {c['id']} — {c['desc']}")
        if not c["ok"] and c.get("detail"):
            lines.append(f"       detail: {json.dumps(c['detail'], ensure_ascii=False)[:400]}")
    lines.append(f"--- {report['passed']}/{report['total']} 通过；ok={report['ok']} ---")
    return "\n".join(lines)


def main() -> int:
    report = run_verification()
    print(format_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
