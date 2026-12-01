"""旧质检报表与 STRICT 候选兼容视图的端到端核对。

在临时控制库里重建来源、冻结三类计划（忠实投影、舍弃旧列、舍弃旧表），演练并封存候选，
然后把同一份冻结的旧报表 SQL 分别跑在：
  1. 原始来源快照（旧表原名）；
  2. 下载后的候选文件（legacy_ 只读视图，表名自动改写）。
核对逐行比较值与 SQLite 存储类型，并汇总候选内 tenon_legacy_gap 的合同缺口。

复现：
    python3 -m examples.legacy_check            # 终端打印核对结论
    python3 -m examples.legacy_check --out DIR  # 额外落盘候选/来源/JSON 结论
下载后的候选是独立 SQLite 文件，可用任何 3.37+ 的 SQLite 直接打开跑报表。
"""
import argparse
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.http import make_server
from tenontrace.legacy_reports import REPORTS, reconcile, rewrite_for_views
from tenontrace.projection import CANONICAL_INTEGER
from tenontrace.sample_data import field, raw_example
from tenontrace.store import Store
from tenontrace.wire import digest, pretty


@contextmanager
def workbench(state):
    with make_server("127.0.0.1", 0, Store(Control(state)), quiet=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def request(base, path, data=None):
    if isinstance(data, (bytes, bytearray)):
        headers = {"Content-Type": "application/vnd.sqlite3"}
        payload = bytes(data)
    else:
        headers = {"Content-Type": "application/json"}
        payload = json.dumps(data).encode()
    response = urlopen(Request(base + path, data=payload, headers=headers), timeout=8)
    return json.loads(response.read())


def faithful_plan(source):
    return {"source": source, "title": "忠实投影：旧结构可完整回放", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"), field("batch_ref", "TEXT"),
            field("coating", "BLOB"), {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]}]}


def dropped_column_plan(source):
    """舍弃 furnace.note 与 ingot.batch_ref/coating：旧报表依赖的列在候选中没有数据源。"""
    plan = faithful_plan(source)
    plan["title"] = "违约计划一：旧列被投影丢弃"
    plan["targets"][0]["columns"] = [field("cell", "TEXT"), field("epoch", "INTEGER")]
    plan["targets"][1]["columns"] = [
        field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
        field("mass_mg", "INTEGER", "mass_text", cast="text_integer"),
        {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}]
    return plan


def omitted_table_plan(source):
    """整张 assay 表列入舍弃清单：最近检测左连接在候选侧无视图可用。"""
    plan = faithful_plan(source)
    plan["title"] = "违约计划二：检测表被整体舍弃"
    plan["targets"] = plan["targets"][:2]
    plan["omit"] = ["assay"]
    return plan


PLANS = [("faithful", faithful_plan), ("dropped_column", dropped_column_plan),
         ("omitted_table", omitted_table_plan)]


def extended_example():
    """在标准样例上追加非规范整数文本，暴露 text_integer 的投影边界。"""
    data = bytearray(raw_example())
    with image_connection(bytes(data)) as db:
        db.execute("PRAGMA query_only=OFF")
        db.execute("INSERT INTO furnace VALUES ('t07', 1, '边缘写法')")
        db.execute("INSERT INTO ingot VALUES (501, 't07', 1, '00990', 'jade', x'2a')")
        db.execute("INSERT INTO assay VALUES (501, 1, '首检')")
        return db.serialize()


def blocked_cast_scenario(base):
    """非规范文本 '00990' 无法通过 text_integer，演练只登记阻塞凭证、没有候选。"""
    source = request(base, "/api/cartridges", extended_example())
    plan = faithful_plan(source["digest"])
    frozen = request(base, "/api/blueprints", plan)
    rehearsal = request(base, f"/api/blueprints/{frozen['id']}/rehearse", {})
    receipt = rehearsal["receipt"]
    assert receipt["status"] == "blocked" and receipt["candidate"] is None
    error = receipt["error"]
    return {"scenario": "blocked_cast",
            "title": "投影边界：非规范整数文本在演练阶段被拒收",
            "contract_status": "blocked_before_candidate",
            "rejected_value": "00990",
            "canonical_pattern": CANONICAL_INTEGER.pattern,
            "error": {"code": error["code"], "stage": error["stage"], "details": error["details"]}}


def seal_candidate(base, plan):
    frozen = request(base, "/api/blueprints", plan)
    rehearsal = request(base, f"/api/blueprints/{frozen['id']}/rehearse", {})
    assert rehearsal["receipt"]["status"] == "passed", rehearsal["receipt"].get("error")
    sealed = request(base, f"/api/rehearsals/{rehearsal['id']}/seal", {})
    image = urlopen(Request(base + f"/api/imprints/{sealed['id']}/image"), timeout=8).read()
    assert digest(image) == sealed["checksum"]
    return sealed, image


def explain_rows(source_db, candidate_db):
    """把样例中的空引用、缺失检测和存储类型差异逐行点出来。"""
    findings = []
    null_ref = source_db.execute(
        "SELECT serial FROM ingot WHERE cell IS NULL OR epoch IS NULL ORDER BY serial").fetchall()
    findings.append({"case": "空引用（ingot.cell/epoch 为 NULL 的锭样）",
                     "source_serials": [r[0] for r in null_ref],
                     "view_serials": [r[0] for r in candidate_db.execute(
                         "SELECT serial FROM legacy_ingot WHERE cell IS NULL OR epoch IS NULL ORDER BY serial")]})
    missing = source_db.execute(
        "SELECT i.serial FROM ingot i WHERE NOT EXISTS "
        "(SELECT 1 FROM assay a WHERE a.serial=i.serial) ORDER BY i.serial").fetchall()
    try:
        view_join = candidate_db.execute(rewrite_for_views(
            "SELECT i.serial, a.reading FROM ingot i LEFT JOIN assay a "
            "ON a.serial=i.serial AND a.reading="
            "(SELECT max(reading) FROM assay WHERE serial=i.serial) "
            "WHERE i.serial IN (402,404) ORDER BY i.serial")).fetchall()
    except sqlite3.DatabaseError as exc:
        view_join = f"视图缺失，旧报表无法执行：{exc}"
    findings.append({"case": "缺失检测（没有任何 assay 行的锭样）",
                     "source_serials": [r[0] for r in missing],
                     "view_join": view_join})
    classes = source_db.execute(
        "SELECT serial, typeof(mass_text), typeof(coating) FROM ingot ORDER BY serial").fetchall()
    view_classes = candidate_db.execute(
        "SELECT serial, typeof(mass_text), typeof(coating) FROM legacy_ingot ORDER BY serial").fetchall()
    findings.append({"case": "存储类型（mass_text 应为 text，coating 为 blob/null）",
                     "source": classes, "view": view_classes,
                     "matches": classes == view_classes})
    return findings


def assert_conclusions(conclusions):
    """把核对结论固化为可重复的验收断言。"""
    by_scenario = {item["scenario"]: item for item in conclusions}
    faithful = by_scenario["faithful"]
    assert faithful["contract_status"] == "kept"
    assert all(report["runnable"] and not report["divergences"]
               and report["old_row_count"] == report["view_row_count"]
               for report in faithful["reports"])
    null_case = faithful["sample_cases"][0]
    assert null_case["source_serials"] == null_case["view_serials"] == [404]
    missing_case = faithful["sample_cases"][1]
    assert missing_case["source_serials"] == [402, 404]
    assert missing_case["view_join"] == [(402, None), (404, None)]
    assert faithful["sample_cases"][2]["matches"] is True
    dropped = by_scenario["dropped_column"]
    assert dropped["contract_status"] == "broken"
    blocked_kinds = {(g["kind"], g["source_table"], g["source_column"]) for g in dropped["blocked_gaps"]}
    assert {("dropped_column", "furnace", "note"),
            ("dropped_column", "ingot", "batch_ref"),
            ("dropped_column", "ingot", "coating")} <= blocked_kinds
    assay_report = next(r for r in dropped["reports"] if r["id"] == "latest_assay_report")
    assert assay_report["matched_rows"] == 1 and len(assay_report["divergences"]) == 3
    omitted = by_scenario["omitted_table"]
    assert omitted["contract_status"] == "broken"
    assert any(g["kind"] == "omitted_table" and g["source_table"] == "assay"
               for g in omitted["blocked_gaps"])
    assert next(r for r in omitted["reports"] if r["id"] == "latest_assay_report")["runnable"] is False
    blocked = by_scenario["blocked_cast"]
    assert blocked["error"]["code"] == "cast_text" and blocked["error"]["stage"] == "copy"


def run(out_dir=None):
    source_bytes = raw_example()
    conclusions = []
    with TemporaryDirectory(prefix="tenon-legacy-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            origin = request(base, "/api/cartridges", source_bytes)
            for label, builder in PLANS:
                sealed, image = seal_candidate(base, builder(origin["digest"]))
                with image_connection(source_bytes) as source_db, image_connection(image) as candidate_db:
                    audit = reconcile(source_db, candidate_db)
                    cases = explain_rows(source_db, candidate_db)
                    view_sql = [row[0] for row in candidate_db.execute(
                        "SELECT sql_text FROM tenon_legacy_view ORDER BY view_name")]
                conclusions.append({
                    "scenario": label, "title": builder(origin["digest"])["title"],
                    "candidate_sha256": sealed["checksum"],
                    "contract_status": audit["contract_status"],
                    "blocked_gaps": audit["ledger"]["gaps"],
                    "reports": [{k: r[k] for k in ("id", "runnable", "old_row_count",
                                                   "view_row_count", "matched_rows", "divergences")}
                                for r in audit["reports"]],
                    "sample_cases": cases,
                    "view_sql": view_sql,
                })
                if out_dir is not None:
                    target = Path(out_dir)
                    target.mkdir(parents=True, exist_ok=True)
                    (target / f"{label}-candidate.sqlite").write_bytes(image)
            conclusions.append(blocked_cast_scenario(base))
        if out_dir is not None:
            target = Path(out_dir)
            target.mkdir(parents=True, exist_ok=True)
            (target / "source.sqlite").write_bytes(source_bytes)
            (target / "legacy-report.sql").write_text(
                "\n\n".join(f"-- {r['name']}（原始 SQL，旧库直接执行）\n{r['sql'].strip()}" for r in REPORTS))
            (target / "legacy-report-views.sql").write_text(
                "\n\n".join(f"-- {r['name']}（候选库改写为 legacy_ 视图）\n{rewrite_for_views(r['sql']).strip()}"
                            for r in REPORTS))
            (target / "reconcile.json").write_text(pretty({"conclusions": conclusions}))
    assert_conclusions(conclusions)
    return conclusions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="把来源、三个候选、报表 SQL 与核对 JSON 落盘的目录")
    args = parser.parse_args()
    conclusions = run(args.out)
    for item in conclusions:
        print(f"\n### {item['scenario']} — {item['title']}")
        print(f"合同状态: {item['contract_status']}")
        if item["scenario"] == "blocked_cast":
            print(f"- 被拒收的值: {item['rejected_value']!r}（规范整数正则 {item['canonical_pattern']}）")
            print(f"- 阻塞凭证: {json.dumps(item['error'], ensure_ascii=False)}")
            continue
        print(f"候选摘要: {item['candidate_sha256']}")
        for case in item["sample_cases"]:
            print(f"- {case['case']}: {json.dumps(case, ensure_ascii=False, default=str)}")
        for report in item["reports"]:
            print(f"- 报表 {report['id']}: 可运行={report['runnable']} "
                  f"旧库 {report['old_row_count']} 行 / 视图 {report['view_row_count']} 行 / "
                  f"匹配 {report['matched_rows']} 行 / 差异 {len(report['divergences'])} 处")
        for gap in item["blocked_gaps"]:
            print(f"  缺口[{gap['severity']}/{gap['kind']}]: {gap['source_table']}."
                  f"{gap.get('source_column') or '*'} — {gap['detail']}")
    if args.out:
        print(f"\n制品目录: {args.out}（候选为独立 SQLite，可直接用 sqlite3 打开）")


if __name__ == "__main__":
    main()
