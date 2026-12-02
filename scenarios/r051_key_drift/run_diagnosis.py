#!/usr/bin/env python3
"""r051 键语义漂移现场 —— 可复跑的登记 / 演练 / 直接 SQL 对照 / 封存与通道证据入口。

一条命令完成：
  1. 构造最小事故源库 D1（NOCASE 大小写组 + 整数亲和/前导零文本组）与规范化孪生源 D2；
  2. 启动真实 TenonTrace HTTP 工作台（与 examples/walkthrough 同一 make_server 入口），
     经 POST /api/cartridges 登记、POST /api/blueprints 冻结四份计划、
     POST /api/blueprints/{id}/rehearse 演练、POST .../seal 封存、
     POST /api/lanes 切换/回退；
  3. 用 tenontrace 自己的 ddl/copy/projection 模块做投影审计与目标同构复制品，
     执行具名直接 SQL，输出 evidence/sql_evidence.md 与 direct_sql_checks.sql；
  4. 生成 evidence/summary.json、evidence/row_verdicts.json、evidence/ROW_VERDICTS.md、
     evidence/run_report.md；任何预期断言失败都会以非零退出码结束。

用法：
  python3 scenarios/r051_key_drift/run_diagnosis.py
  python3 scenarios/r051_key_drift/run_diagnosis.py --keep-state /tmp/r051-control
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
for p in (str(REPO_ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import scene  # noqa: E402
import sql_checks as sq  # noqa: E402
from tenontrace.control import Control  # noqa: E402
from tenontrace.engine import image_connection  # noqa: E402
from tenontrace.errors import DomainError  # noqa: E402
from tenontrace.http import make_server  # noqa: E402
from tenontrace.projection import projected  # noqa: E402
from tenontrace.rows import read_rows  # noqa: E402
from tenontrace.catalog import catalog  # noqa: E402
from tenontrace.store import Store  # noqa: E402
from tenontrace.wire import digest  # noqa: E402


# ---------------------------------------------------------------------------
# HTTP 客户端（走真实 HTTP 入口，不直接调用 api 函数）
# ---------------------------------------------------------------------------

class HttpError(RuntimeError):
    def __init__(self, status: int, payload: bytes):
        self.status = status
        self.payload = payload
        try:
            self.body = json.loads(payload.decode("utf-8"))
        except Exception:
            self.body = {"raw": payload[:500].decode("utf-8", "replace")}
        super().__init__(f"HTTP {status}: {self.body}")

    @property
    def error(self):
        return self.body.get("error", self.body)


class Http:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def request(self, path: str, data=None, *, raw: bool = False, timeout: int = 30):
        headers = {}
        body = None
        method = "GET"
        if data is not None:
            method = "POST"
            if isinstance(data, (dict, list)):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            else:
                body = bytes(data)
                headers["Content-Type"] = "application/vnd.sqlite3"
        req = Request(self.base + path, data=body, headers=headers, method=method)
        try:
            resp = urlopen(req, timeout=timeout)
        except HTTPError as exc:
            resp = exc
        with resp:
            payload = resp.read()
            status = resp.status
        if status >= 400:
            raise HttpError(status, payload)
        return payload if raw else json.loads(payload.decode("utf-8"))

    def json(self, path: str, data=None):
        return self.request(path, data)

    def bytes(self, path: str) -> bytes:
        return self.request(path, raw=True)

    def expect_error(self, path: str, data=None, *, status: int | None = None, code: str | None = None):
        try:
            self.request(path, data)
        except HttpError as exc:
            if status is not None:
                assert exc.status == status, f"{path}: 期望 HTTP {status}，实际 {exc.status}"
            if code is not None:
                assert exc.error.get("code") == code, (
                    f"{path}: 期望错误码 {code}，实际 {exc.error.get('code')}：{exc.body}")
            return exc.error
        raise AssertionError(f"{path}: 预期失败但请求成功")


@contextmanager
def workbench(state_path: Path):
    server = make_server("127.0.0.1", 0, Store(Control(state_path)), quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True,
                              kwargs={"poll_interval": 0.05})
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield Http(base)
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


# ---------------------------------------------------------------------------
# 证据辅助
# ---------------------------------------------------------------------------

class Checks:
    def __init__(self):
        self.items = []

    def add(self, name: str, ok: bool, detail=""):
        self.items.append({"name": name, "ok": bool(ok), "detail": detail})
        flag = "PASS" if ok else "FAIL"
        print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""))
        if not ok:
            raise AssertionError(f"断言失败: {name} — {detail}")

    @property
    def all_ok(self):
        return all(i["ok"] for i in self.items)


def jsonable(value):
    if isinstance(value, bytes):
        return {"_blob_hex": value.hex()}
    if isinstance(value, (str, int, float)) or value is None:
        return value
    return repr(value)


def findings_of(receipt: dict) -> list[dict]:
    err = receipt.get("error") or {}
    details = err.get("details") or {}
    return details.get("findings", [])


def finding_table_counts(receipt: dict) -> dict:
    """凭证 findings 按目标表计数。

    工作台目标一律 STRICT+WITHOUT ROWID，而 PRAGMA foreign_key_check 对
    WITHOUT ROWID 子表返回的 rowid 列为 NULL，因此凭证只能定位到表+父表+FK 槽位；
    具体孤行的行级归属由 direct SQL 的 LEFT JOIN 矩阵给出（见 sql_evidence）。
    """
    counts: dict[str, int] = {}
    parents: dict[str, set] = {}
    for f in findings_of(receipt):
        counts[f["table"]] = counts.get(f["table"], 0) + 1
        parents.setdefault(f["table"], set()).add(f["parent"])
    return {"counts": counts, "parents": {k: sorted(v) for k, v in parents.items()}}


def orphan_ids_from_matrix(query_result: dict, id_column: str, parent_column: str) -> list:
    """从 LEFT JOIN 对照查询结果中提取父键为 NULL 的孤行子主键（charge_id）。"""
    cols = query_result["columns"]
    i_id = cols.index(id_column)
    i_parent = cols.index(parent_column)
    return sorted(row[i_id] for row in query_result["rows"] if row[i_parent] is None)


def rows_map(receipt: dict) -> dict:
    return {t["table"]: t["rows"] for t in receipt.get("tables", [])}


def save_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                    encoding="utf-8")


def projection_audit(plan: dict, source_bytes: bytes) -> list[dict]:
    """逐行投影审计：只看参与复合键 / 外键的目标列，记录源值 -> 投影值是否被改写。"""
    audit = []
    with image_connection(source_bytes) as db:
        origins = {t["name"]: t for t in catalog(db)["tables"]}
        for table in plan["targets"]:
            origin = origins[table["source"]]
            columns = [c["name"] for c in origin["columns"]]
            key_cols = set(table["key"]) | {c for ref in table.get("foreign", []) for c in ref["columns"]}
            for row in read_rows(db, table["source"], columns, origin["primary_key"]):
                values = dict(zip(columns, row))
                row_pk = [jsonable(values[k]) for k in origin["primary_key"]]
                for field in table["columns"]:
                    if field["name"] not in key_cols:
                        continue
                    rule = field["from"]
                    source_value = None
                    if "column" in rule:
                        source_value = jsonable(values[rule["column"]])
                    try:
                        projected_value = projected(field, values, key=field["name"] in table["key"])
                        error = None
                    except DomainError as exc:
                        projected_value = None
                        error = {"code": exc.code, "message": str(exc), "details": exc.details}
                    changed = None
                    if error is None and "column" in rule:
                        changed = json.dumps(source_value, ensure_ascii=False, sort_keys=True) != \
                                  json.dumps(jsonable(projected_value), ensure_ascii=False, sort_keys=True)
                    audit.append({
                        "target_table": table["name"], "target_column": field["name"],
                        "source_table": table["source"], "row_pk": row_pk,
                        "projection": rule, "target_kind": field["kind"],
                        "source_value": source_value,
                        "projected_value": jsonable(projected_value),
                        "value_changed": changed, "error": error,
                    })
    return audit


def render_audit_md(audit: list[dict], title: str) -> str:
    lines = [f"### {title}", "",
             "| 目标表 | 键列 | 源行主键 | 投影规则 | 源值(type) | 投影值(type) | 改写? | 错误 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for a in audit:
        src = a["source_value"]
        out = a["projected_value"]
        src_s = json.dumps(src, ensure_ascii=False) if not isinstance(src, str) else f'"{src}"'
        out_s = json.dumps(out, ensure_ascii=False) if out is not None else "—"
        rule = a["projection"]
        rule_s = (f"keep:{rule['column']}" if rule.get("cast", "keep") == "keep" and "column" in rule
                  else f"{rule.get('cast')}:{rule.get('column')}" if "column" in rule
                  else f"literal:{rule.get('literal')!r}")
        err = a["error"]["code"] if a["error"] else ""
        changed = {True: "**是**", False: "否", None: "—"}[a["value_changed"]]
        lines.append("| {tt} | {tc} | {pk} | {rule} | `{src}` | `{out}` | {chg} | {err} |".format(
            tt=a["target_table"], tc=a["target_column"], pk=json.dumps(a["row_pk"], ensure_ascii=False),
            rule=rule_s, src=src_s[:60], out=out_s[:60], chg=changed, err=err))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 行级裁定矩阵（地面真值 + 实际演练结果交叉核对）
# ---------------------------------------------------------------------------

VERDICT_INVENTORY = [
    {"row": "charge_nc:101", "group": "case", "mechanism": "父键 NOCASE 排序（collation 语义）",
     "source_key_child": ["grid-a", 1], "source_key_parent": ["Grid-A", 1],
     "note": "子为小写，父为规范首大写；源 FK 经父索引 NOCASE 判同键"},
    {"row": "charge_nc:102", "group": "case", "mechanism": "父键 NOCASE 排序（collation 语义）",
     "source_key_child": ["GRID-A", 1], "source_key_parent": ["Grid-A", 1],
     "note": "子为全大写；同上"},
    {"row": "charge_nc:103", "group": "case-control", "mechanism": "逐字一致对照",
     "source_key_child": ["Grid-A", 1], "source_key_parent": ["Grid-A", 1],
     "note": "大小写完全一致，BINARY 也匹配；任何计划都不应报孤行"},
    {"row": "charge_nc:104", "group": "case", "mechanism": "父键 NOCASE 排序（collation 语义）",
     "source_key_child": ["grid-b", 2], "source_key_parent": ["Grid-B", 2],
     "note": "第二炉格的小写引用"},
    {"row": "charge_zp:201", "group": "zero", "mechanism": "父 INTEGER 亲和 vs 子前导零 TEXT（数值归并语义）",
     "source_key_child": ["ZPLANT", "01"], "source_key_parent": ["ZPLANT", 1],
     "note": "子键含前导零文本 '01'，父键存储整数 1；源 FK 沿父键亲和归并判同"},
    {"row": "charge_zp:202", "group": "zero", "mechanism": "父 INTEGER 亲和 vs 子前导零 TEXT（数值归并语义）",
     "source_key_child": ["ZPLANT", "07"], "source_key_parent": ["ZPLANT", 7],
     "note": "子键 '07'，父键整数 7"},
    {"row": "charge_zp:203", "group": "zero-control", "mechanism": "规范文本对照",
     "source_key_child": ["ZPLANT", "1"], "source_key_parent": ["ZPLANT", 1],
     "note": "无前导零规范写法；P0 亲和与 P1 BINARY 下都匹配"},
]

CASE_ORPHAN_IDS = {101, 102, 104}   # charge_nc/charge_case 中依赖 NOCASE 的子行
ZERO_ORPHAN_IDS = {201, 202}       # charge_zp/charge_zero 中带前导零的子行（P1 才成孤）


def build_verdicts(orphans: dict, p2: dict) -> list[dict]:
    """orphans: {p0_case:set(ids), p0_zero:set(ids), p1_case:set(ids), p1_zero:set(ids)}
    行级孤行集合来自直接 SQL LEFT JOIN 矩阵（WITHOUT ROWID 凭证 rowid 为 NULL）。"""
    verdicts = []
    for item in VERDICT_INVENTORY:
        row = item["row"]
        child_id = int(row.split(":")[1])
        if item["group"].startswith("case"):
            hit0 = child_id in orphans["p0_case"]
            hit1 = child_id in orphans["p1_case"]
            if item["group"] == "case-control":
                verdict = "对照行：键值逐字节相同，A/B 两类机制都不适用"
                applies = []
                class_label = "control"
                hit0 = hit1 = False
            else:
                assert hit0 and hit1, f"大小写行 {row} 应在 P0/P1 SQL 对照中均为孤行"
                verdict = ("A 类·比较语义随结构重建改变：源父键索引携带 COLLATE NOCASE，"
                           "计划契约与 STRICT 目标 DDL 不承载排序序列，目标缺省 BINARY 判异；"
                           "投影为 keep，源/目标键字节完全一致（见 projection_audit），排除投影改值")
                applies = ["P0_naive", "P1_text_unify"]
                class_label = "A-collation"
        else:
            hit0 = child_id in orphans["p0_zero"]
            hit1 = child_id in orphans["p1_zero"]
            if item["group"] == "zero-control":
                assert not hit0 and not hit1
                verdict = "对照行：规范十进制写法，亲和归并与 BINARY 比较都判同"
                applies = []
                class_label = "control"
            else:
                assert not hit0, f"零组行 {row} 在类型保持的 P0 中不应为孤行"
                assert hit1, f"零组行 {row} 在统一 TEXT 的 P1 SQL 对照中应为孤行"
                assert p2["stage"] == "copy" and p2["code"] == "cast_text"
                verdict = ("B 类·投影改写触发：P1 用 integer_text 把父键 cell_no 整数 1/7 改写为 "
                           "规范文本 '1'/'7'，子键 keep 保留 '01'/'07'；两侧统一为 STRICT TEXT/BINARY 后，"
                           "源端赖以同键的跨亲和数值归并不再触发，遂成孤行。P0 保持父 INTEGER/子 ANY-TEXT "
                           "的类型语义即通过，证明数据与源检查无误，差异由投影+类型口径选择引入；"
                           "P2 证明现有 text_integer 规则拒绝非规范前导零写法")
                applies = ["P1_text_unify"]
                class_label = "B-projection"
        verdicts.append({**item, "class": class_label,
                         "p0_orphan": bool(hit0), "p1_orphan": bool(hit1),
                         "verdict": verdict, "applies_plans": applies})
    return verdicts


def render_verdicts_md(verdicts: list[dict]) -> str:
    lines = ["# r051 行级裁定（哪类解释适用于哪些行）", "",
             "P0 = 朴素忠实计划（keep，零组保持源类型）；P1 = 键统一 TEXT 事故计划。",
             "行级孤行集合由直接 SQL LEFT JOIN 矩阵确定（WITHOUT ROWID 目标的 "
             "`PRAGMA foreign_key_check` 不返回行 id）。", "",
             "| 行 | 组 | 源端同键机制 | P0 | P1 | 裁定类别 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for v in verdicts:
        p0 = "孤行" if v["p0_orphan"] else "匹配"
        p1 = "孤行" if v["p1_orphan"] else "匹配"
        lines.append(f"| `{v['row']}` | {v['group']} | {v['mechanism']} | {p0} | {p1} | `{v['class']}` |")
    lines.append("")
    lines.append("## 逐行裁定全文")
    lines.append("")
    for v in verdicts:
        lines.append(f"### `{v['row']}` — `{v['class']}`")
        lines.append("")
        lines.append(f"- 源键（子）：`{json.dumps(v['source_key_child'], ensure_ascii=False)}`；"
                     f"源键（父）：`{json.dumps(v['source_key_parent'], ensure_ascii=False)}`")
        lines.append(f"- 现场说明：{v['note']}")
        lines.append(f"- 裁定：{v['verdict']}")
        lines.append(f"- 适用计划：{', '.join(v['applies_plans']) if v['applies_plans'] else '无（对照行）'}")
        lines.append("")
    lines.append("机器可读版本：`evidence/row_verdicts.json`；SQL 逐行数值：`evidence/sql_evidence.md`；"
                 "投影前后值：`evidence/projection_audit.md`。")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(HERE / "out"))
    parser.add_argument("--evidence-dir", default=str(HERE / "evidence"))
    parser.add_argument("--keep-state", default=None, help="保留控制库到指定目录（默认每次临时库）")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    ev_dir = Path(args.evidence_dir)
    art_dir = out_dir / "artifacts"
    (ev_dir / "receipts").mkdir(parents=True, exist_ok=True)
    (ev_dir / "plans").mkdir(parents=True, exist_ok=True)
    art_dir.mkdir(parents=True, exist_ok=True)

    checks = Checks()
    started = datetime.now(timezone.utc).isoformat()
    print(f"== r051 诊断开始 {started} | SQLite {sqlite3.sqlite_version} | Python {sys.version.split()[0]}")

    # 1) 构造两份快照 -------------------------------------------------------
    incident_bytes = scene.build_incident_source()
    canonical_bytes = scene.build_canonical_source()
    (art_dir / "source_r051.sqlite").write_bytes(incident_bytes)
    (art_dir / "source_canonical.sqlite").write_bytes(canonical_bytes)
    d1, d2 = digest(incident_bytes), digest(canonical_bytes)
    print(f"事故源 D1 sha256={d1} ({len(incident_bytes)} bytes)")
    print(f"规范源 D2 sha256={d2} ({len(canonical_bytes)} bytes)")
    checks.add("scene.sources_built", len(incident_bytes) > 100 and len(canonical_bytes) > 100)
    checks.add("scene.d1_header", incident_bytes[:16] == b"SQLite format 3\x00" and incident_bytes[18:20] == b"\x01\x01")

    state_ctx = None
    if args.keep_state:
        state_path = Path(args.keep_state) / "control.sqlite"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_cm = None
    else:
        td = tempfile.TemporaryDirectory(prefix="r051-control-")
        state_path = Path(td.name) / "control.sqlite"
        state_ctx = td

    report = {"started_utc": started, "sqlite_version": sqlite3.sqlite_version,
              "python_version": sys.version.split()[0], "digests": {"incident_d1": d1, "canonical_d2": d2},
              "checks": [], "records": {}}

    try:
        with workbench(state_path) as http:
            # 2) 登记（走 POST /api/cartridges 原始字节入口）-------------------
            reg1 = http.json("/api/cartridges", incident_bytes)
            reg1_again = http.json("/api/cartridges", incident_bytes)
            reg2 = http.json("/api/cartridges", canonical_bytes)
            checks.add("register.d1_digest", reg1["digest"] == d1, reg1["digest"][:16])
            checks.add("register.idempotent", reg1 == reg1_again and reg1_again["digest"] == d1,
                       f"catalog tables={reg1['catalog']['total_rows']} rows")
            checks.add("register.d2_digest", reg2["digest"] == d2)
            catalog1 = http.json(f"/api/cartridges/{d1}")
            catalog2 = http.json(f"/api/cartridges/{d2}")
            save_json(ev_dir / "catalog_d1.json", catalog1)
            save_json(ev_dir / "catalog_d2.json", catalog2)

            img1 = http.bytes(f"/api/cartridges/{d1}/image")
            img2 = http.bytes(f"/api/cartridges/{d2}/image")
            (art_dir / "registered_source_r051.sqlite").write_bytes(img1)
            (art_dir / "registered_source_canonical.sqlite").write_bytes(img2)
            checks.add("register.d1_image_bytes_match", digest(img1) == d1 == digest(incident_bytes))
            checks.add("register.d2_image_bytes_match", digest(img2) == d2)

            tables1 = {t["name"]: t for t in catalog1["catalog"]["tables"]}
            pk_index_cols = []
            for idx in tables1["grid_nc"]["indexes"]:
                pk_index_cols += [c for c in idx["columns"] if c["column"] == "grid_code"]
            checks.add("catalog.captures_nocase_collation",
                       any(c.get("collation") == "NOCASE" for c in pk_index_cols),
                       json.dumps(pk_index_cols, ensure_ascii=False))
            checks.add("catalog.composite_pk", tables1["grid_nc"]["primary_key"] == ["grid_code", "bay_no"]
                       and tables1["charge_zp"]["primary_key"] == ["charge_id"])
            fk_nc = tables1["charge_nc"]["foreign_keys"][0]
            checks.add("catalog.composite_fk", fk_nc["columns"] == ["grid_code", "bay_no"]
                       and fk_nc["references"] == ["grid_code", "bay_no"] and fk_nc["parent"] == "grid_nc")

            # 3) 冻结四份计划 ------------------------------------------------
            plans = {
                "P0_naive": scene.plan_naive(d1),
                "P1_text_unify": scene.plan_text_unify(d1),
                "P2_cast_guard": scene.plan_zero_cast_guard(d1),
                "P3_canonical": scene.plan_canonical(d2),
            }
            blueprints = {}
            for name, plan in plans.items():
                bp = http.json("/api/blueprints", plan)
                blueprints[name] = bp
                save_json(ev_dir / "plans" / f"{name}_blueprint.json", bp)
                save_json(ev_dir / "plans" / f"{name}_plan.json", plan)
                checks.add(f"freeze.{name}", bp["plan"]["title"] == plan["title"] and bp["id"] > 0,
                           f"blueprint_id={bp['id']}")
            report["records"]["blueprints"] = {k: v["id"] for k, v in blueprints.items()}
            # 演练/复制品/审计一律使用服务端冻结并规范化后的计划（from 必含 cast 字段）
            frozen_plans = {name: bp["plan"] for name, bp in blueprints.items()}

            # 4) 演练 --------------------------------------------------------
            rehearsals = {}
            for name in ("P0_naive", "P1_text_unify", "P2_cast_guard"):
                rec = http.json(f"/api/blueprints/{blueprints[name]['id']}/rehearse", {})
                rehearsals[name] = rec
                save_json(ev_dir / "receipts" / f"{name}_rehearsal.json", rec)
            r3a = http.json(f"/api/blueprints/{blueprints['P3_canonical']['id']}/rehearse", {})
            r3b = http.json(f"/api/blueprints/{blueprints['P3_canonical']['id']}/rehearse", {})
            rehearsals["P3_canonical_a"] = r3a
            rehearsals["P3_canonical_b"] = r3b
            save_json(ev_dir / "receipts" / "P3_canonical_a_rehearsal.json", r3a)
            save_json(ev_dir / "receipts" / "P3_canonical_b_rehearsal.json", r3b)
            report["records"]["rehearsals"] = {k: v["id"] for k, v in rehearsals.items()}

            rec0, rec1, rec2 = rehearsals["P0_naive"]["receipt"], rehearsals["P1_text_unify"]["receipt"], rehearsals["P2_cast_guard"]["receipt"]
            counts0 = finding_table_counts(rec0)
            counts1 = finding_table_counts(rec1)
            checks.add("rehearse.P0_blocked_fk_integrity",
                       rec0["status"] == "blocked" and rec0["error"]["code"] == "foreign_key"
                       and rec0["error"]["stage"] == "integrity" and rec0["candidate"] is None,
                       f"findings={findings_of(rec0)}")
            checks.add("rehearse.P0_case_rows_only",
                       counts0["counts"] == {"charge_case": 3} and counts0["parents"] == {"charge_case": ["grid_case"]},
                       json.dumps(counts0, ensure_ascii=False))

            checks.add("rehearse.P1_blocked_fk_integrity",
                       rec1["status"] == "blocked" and rec1["error"]["code"] == "foreign_key"
                       and rec1["error"]["stage"] == "integrity",
                       f"findings={findings_of(rec1)}")
            checks.add("rehearse.P1_case_and_zero_rows",
                       counts1["counts"] == {"charge_case": 3, "charge_zero": 2}
                       and counts1["parents"] == {"charge_case": ["grid_case"], "charge_zero": ["grid_zero"]},
                       json.dumps(counts1, ensure_ascii=False))

            checks.add("rehearse.P2_blocked_cast_text_copy",
                       rec2["status"] == "blocked" and rec2["error"]["stage"] == "copy"
                       and rec2["error"]["code"] == "cast_text",
                       json.dumps(rec2["error"].get("details", {}), ensure_ascii=False)[:400])
            p2_details = rec2["error"].get("details", {})
            checks.add("rehearse.P2_names_zero_row_and_column",
                       p2_details.get("column") == "cell_no"
                       and p2_details.get("source_key") == [["integer", "201"]],
                       json.dumps({k: p2_details.get(k) for k in ("column", "target", "source", "source_key")},
                                   ensure_ascii=False))

            checks.add("rehearse.P3_passed", r3a["receipt"]["status"] == "passed"
                       and r3a["receipt"]["candidate"] is not None,
                       json.dumps(rows_map(r3a["receipt"]), ensure_ascii=False))
            expected_rows = {"grid_case": 2, "charge_case": 4, "grid_zero": 2,
                             "charge_zero": 3, "key_crosswalk": 9}
            checks.add("rehearse.P3_row_counts", rows_map(r3a["receipt"]) == expected_rows,
                       json.dumps(rows_map(r3a["receipt"]), ensure_ascii=False))

            compare = http.json(f"/api/rehearsals/compare?left={r3a['id']}&right={r3b['id']}")
            save_json(ev_dir / "compare_canonical_runs.json", compare)
            states = {t["table"]: t["state"] for t in compare["tables"]}
            checks.add("compare.canonical_runs_content_equal",
                       compare["same_source"] and all(s == "equal" for s in states.values()),
                       json.dumps(states, ensure_ascii=False))
            report["compare_canonical"] = {"same_bytes": compare["same_bytes"], "states": states}

            # 5) 封存与封存资格 -----------------------------------------------
            seal = http.json(f"/api/rehearsals/{r3a['id']}/seal", {})
            seal_again = http.json(f"/api/rehearsals/{r3a['id']}/seal", {})
            save_json(ev_dir / "imprint_canonical.json", seal)
            checks.add("seal.idempotent_same_id", seal["id"] == seal_again["id"], f"imprint_id={seal['id']}")
            checks.add("seal.checksum_binds_candidate", seal["checksum"] == r3a["receipt"]["candidate"])
            blocked_seal_error = http.expect_error(f"/api/rehearsals/{rehearsals['P0_naive']['id']}/seal", {},
                                                   status=400, code="seal_blocked")
            report["records"]["blocked_seal_rejected"] = blocked_seal_error["code"]

            imprint_bytes = http.bytes(f"/api/imprints/{seal['id']}/image")
            (art_dir / "imprint_canonical.sqlite").write_bytes(imprint_bytes)
            checks.add("seal.imprint_image_digest", digest(imprint_bytes) == seal["checksum"])

            # 6) 通道：登记 -> 切换 -> 代数冲突 -> 回退 -> 再回退冲突 -> 历史/镜像
            lane = http.json("/api/lanes", {"name": scene.LANE_NAME, "source": d2})
            checks.add("lane.created_gen0_origin_source",
                       lane["generation"] == 0 and lane["active"] == d2 and lane["origin"] == d2,
                       f"lane={lane['name']}")
            activated = http.json(f"/api/lanes/{lane['name']}/activate",
                                  {"generation": 0, "imprint": seal["id"]})
            checks.add("lane.activated_gen1_candidate",
                       activated["generation"] == 1 and activated["active"] == seal["checksum"],
                       f"active={activated['active'][:16]}")
            http.expect_error(f"/api/lanes/{lane['name']}/activate",
                              {"generation": 1, "imprint": seal["id"]}, status=409,
                              code="wrong_predecessor")
            rolled = http.json(f"/api/lanes/{lane['name']}/rollback", {"generation": 1})
            checks.add("lane.rollback_gen2_restores_source",
                       rolled["generation"] == 2 and rolled["active"] == d2 and rolled["head"] is None)
            http.expect_error(f"/api/lanes/{lane['name']}/rollback", {"generation": 2},
                              status=409, code="no_predecessor")
            history = http.json(f"/api/lanes/{lane['name']}")
            save_json(ev_dir / "lane_history.json", history)
            actions = [e["action"] for e in history["events"]]
            checks.add("lane.history_actions", actions == ["rollback", "activate"], json.dumps(actions))
            lane_img = http.bytes(f"/api/lanes/{lane['name']}/image")
            (art_dir / "lane_restored_source.sqlite").write_bytes(lane_img)
            checks.add("lane.restored_image_matches_d2", digest(lane_img) == d2)

            workspace = http.json("/api/workspace")
            save_json(ev_dir / "workspace.json", workspace)
            counts = {k: len(v) for k, v in workspace.items()}
            checks.add("workspace.overview_records",
                       counts["cartridges"] >= 2 and counts["blueprints"] >= 4
                       and counts["rehearsals"] >= 5 and counts["imprints"] >= 1 and counts["lanes"] >= 1,
                       json.dumps(counts, ensure_ascii=False))

            report["records"]["imprint_id"] = seal["id"]
            report["records"]["lane"] = {"name": lane["name"], "final_generation": rolled["generation"]}
            report["findings"] = {
                "P0_naive": {"receipt_findings": findings_of(rec0), "counts": counts0},
                "P1_text_unify": {"receipt_findings": findings_of(rec1), "counts": counts1},
                "P2_cast_guard": {"stage": rec2["error"]["stage"], "code": rec2["error"]["code"],
                                  "details": p2_details},
                "P3_canonical_rows": rows_map(r3a["receipt"]),
            }

        # 7) 投影审计（同一投影模块，逐行；使用冻结规范化计划）----------------
        audits = {}
        for name, src in (("P0_naive", incident_bytes),
                          ("P1_text_unify", incident_bytes),
                          ("P2_cast_guard", incident_bytes),
                          ("P3_canonical", canonical_bytes)):
            audits[name] = projection_audit(frozen_plans[name], src)
        save_json(ev_dir / "projection_audit.json", audits)

        # 8) 目标同构复制品 + 直接 SQL 证据 -----------------------------------
        rep0 = sq.build_replica(frozen_plans["P0_naive"], incident_bytes, art_dir / "replica_naive.sqlite")
        rep1 = sq.build_replica(frozen_plans["P1_text_unify"], incident_bytes,
                                art_dir / "replica_text_unify.sqlite")
        rep0_counts = {}
        for f in rep0["foreign_key_check"]:
            rep0_counts[f["table"]] = rep0_counts.get(f["table"], 0) + 1
        rep1_counts = {}
        for f in rep1["foreign_key_check"]:
            rep1_counts[f["table"]] = rep1_counts.get(f["table"], 0) + 1
        checks.add("replica.P0_fk_counts_match_receipt", rep0_counts == counts0["counts"],
                   f"replica={rep0_counts} receipt={counts0['counts']}")
        checks.add("replica.P1_fk_counts_match_receipt", rep1_counts == counts1["counts"],
                   f"replica={rep1_counts} receipt={counts1['counts']}")
        report["replica"] = {"P0": rep0, "P1": rep1}

        # 8.0) 类 A 结构修复反证：目标键携带 NOCASE（不改写值）即通过
        nocase_fix = sq.prove_nocase_target_fix(
            frozen_plans["P0_naive"], incident_bytes,
            art_dir / "replica_nocase_fix.sqlite")
        checks.add("fix.nocase_collation_target_fk_clean",
                   nocase_fix["foreign_key_check"] == [],
                   json.dumps(nocase_fix["foreign_key_check"], ensure_ascii=False))
        default_matches = {row[0]: row[4] for row in nocase_fix["matrix"]["rows"]}
        checks.add("fix.nocase_matrix_all_matched_under_parent_collation",
                   all(v == 1 for v in default_matches.values()), json.dumps(default_matches))
        binary_still_differs = {row[0]: row[3] for row in nocase_fix["matrix"]["rows"]}
        checks.add("fix.nocase_matrix_binary_still_distinguishes_variants",
                   binary_still_differs.get(103) == 1 and binary_still_differs.get(101) == 0
                   and binary_still_differs.get(102) == 0 and binary_still_differs.get(104) == 0,
                   json.dumps(binary_still_differs))
        report["nocase_fix_proof"] = {"foreign_key_check": nocase_fix["foreign_key_check"],
                                      "matrix": nocase_fix["matrix"], "sha256": nocase_fix["sha256"]}

        facts_d1 = sq.source_catalog_facts(art_dir / "source_r051.sqlite")
        facts_d2 = sq.source_catalog_facts(art_dir / "source_canonical.sqlite")
        sql_evidence = {
            "source_d1_facts": facts_d1,
            "source_d2_facts": {k: v for k, v in facts_d2.items() if k in ("path", "tables", "foreign_key_check")},
            "nocase_fix_proof": nocase_fix,
            "queries": {
                "source_d1": sq.run_registry_queries(
                    art_dir / "source_r051.sqlite",
                    ["SQL_PRIMITIVES", "SQL_CASE_MATRIX_SOURCE", "SQL_ZERO_MATRIX_SOURCE"]),
                "replica_p0": sq.run_registry_queries(
                    art_dir / "replica_naive.sqlite",
                    ["SQL_CASE_MATRIX_TARGET", "SQL_ZERO_MATRIX_TARGET_A"]),
                "replica_p1": sq.run_registry_queries(
                    art_dir / "replica_text_unify.sqlite",
                    ["SQL_CASE_MATRIX_TARGET", "SQL_ZERO_MATRIX_TARGET_B"]),
                "imprint_canonical": sq.run_registry_queries(
                    art_dir / "imprint_canonical.sqlite",
                    ["SQL_COUNTS", "SQL_CANONICAL_UNMATCHED", "SQL_CROSSWALK"]),
            },
        }
        save_json(ev_dir / "sql_evidence.json", sql_evidence)

        # 8.1) 从直接 SQL 矩阵提取行级孤行集合（凭证 rowid 对 WITHOUT ROWID 为 NULL）
        rp0 = {qry["id"]: qry for qry in sql_evidence["queries"]["replica_p0"]}
        rp1 = {qry["id"]: qry for qry in sql_evidence["queries"]["replica_p1"]}
        orphans = {
            "p0_case": set(orphan_ids_from_matrix(rp0["SQL_CASE_MATRIX_TARGET"], "charge_id", "parent_code")),
            "p0_zero": set(orphan_ids_from_matrix(rp0["SQL_ZERO_MATRIX_TARGET_A"], "charge_id", "parent_cell")),
            "p1_case": set(orphan_ids_from_matrix(rp1["SQL_CASE_MATRIX_TARGET"], "charge_id", "parent_code")),
            "p1_zero": set(orphan_ids_from_matrix(rp1["SQL_ZERO_MATRIX_TARGET_B"], "charge_id", "parent_cell")),
        }
        report["sql_orphan_ids"] = {k: sorted(v) for k, v in orphans.items()}
        checks.add("sql.P0_case_orphan_rows", orphans["p0_case"] == CASE_ORPHAN_IDS,
                   json.dumps(sorted(orphans["p0_case"])))
        checks.add("sql.P0_zero_rows_all_match", orphans["p0_zero"] == set(),
                   json.dumps(sorted(orphans["p0_zero"])))
        checks.add("sql.P1_case_orphan_rows", orphans["p1_case"] == CASE_ORPHAN_IDS,
                   json.dumps(sorted(orphans["p1_case"])))
        checks.add("sql.P1_zero_orphan_rows", orphans["p1_zero"] == ZERO_ORPHAN_IDS,
                   json.dumps(sorted(orphans["p1_zero"])))

        (HERE / "direct_sql_checks.sql").write_text(sq.export_sql_file(), encoding="utf-8")
        (ev_dir / "direct_sql_checks.sql").write_text(sq.export_sql_file(), encoding="utf-8")

        # 渲染 sql_evidence.md
        md = ["# r051 直接 SQL 对照证据（自动生成）", "",
              f"- 生成时间（UTC）：{started}",
              f"- SQLite 运行库：{sqlite3.sqlite_version}（Python sqlite3 模块）",
              "- 源 D1：`out/artifacts/source_r051.sqlite`（经登记入口回读，摘要见 summary.json）",
              "- P0 同构复制品：`out/artifacts/replica_naive.sqlite`（tenontrace.ddl/copy 同代码重建）",
              "- P1 同构复制品：`out/artifacts/replica_text_unify.sqlite`",
              "- 新方案封存库 D3：`out/artifacts/imprint_canonical.sqlite`（/api/imprints 下载，摘要与凭证一致）",
              "- 手工复跑：`python3 scenarios/r051_key_drift/run_diagnosis.py` 或对各库执行 `direct_sql_checks.sql`",
              "", "## 1. 源库目录事实（DDL / 外键 / 索引排序序列 / foreign_key_check）", ""]
        md.append("### 1.1 D1 建表 SQL（注意 `COLLATE NOCASE` 与列亲和）\n")
        md.append("```sql\n" + "\n\n".join(r[1] for r in facts_d1["ddl"]["rows"]) + "\n```\n")
        md.append("### 1.2 D1 `PRAGMA foreign_key_check`（源库自己的检查，应为空）\n")
        md.append(sq.render_query_md(facts_d1["foreign_key_check"]))
        index_no = 0
        for t, idx_list in facts_d1["indexes"].items():
            for idx in idx_list:
                index_no += 1
                md.append(f"### 1.3.{index_no} 索引 `{idx['index']}` on `{t}` "
                           f"(unique={idx['unique']}, origin={idx['origin']}) —— xinfo 末列为 collation\n")
                md.append(sq.markdown_table(idx["xinfo"]["columns"], idx["xinfo"]["rows"]))
        md.append("## 2. 语义原语与源端逐行对照\n")
        for q in sql_evidence["queries"]["source_d1"]:
            md.append(sq.render_query_md(q))
        md.append("## 3. P0 朴素忠实目标侧（与 HTTP 阻塞凭证 findings 一致）\n")
        for q in sql_evidence["queries"]["replica_p0"]:
            md.append(sq.render_query_md(q))
        md.append(f"P0 复制品 `PRAGMA foreign_key_check`：`{json.dumps(rep0['foreign_key_check'], ensure_ascii=False)}`\n")
        md.append("## 4. P1 统一 TEXT 事故目标侧\n")
        for q in sql_evidence["queries"]["replica_p1"]:
            md.append(sq.render_query_md(q))
        md.append(f"P1 复制品 `PRAGMA foreign_key_check`：`{json.dumps(rep1['foreign_key_check'], ensure_ascii=False)}`\n")
        md.append("## 5. 类 A 结构修复反证：目标父键携带 `COLLATE NOCASE`（值不改写）\n")
        md.append("用同一套 keep 投影值、同一 STRICT/WITHOUT ROWID 形状，仅在目标父键 DDL 上恢复 "
                  "`COLLATE NOCASE`（对应计划契约扩展点：目标键列可选 collation），"
                  "落盘为 `out/artifacts/replica_nocase_fix.sqlite`。\n")
        md.append(f"`PRAGMA foreign_key_check`：`{json.dumps(nocase_fix['foreign_key_check'], ensure_ascii=False)}`（应为空）\n")
        md.append(sq.render_query_md(nocase_fix["matrix"]))
        md.append("解释：`eq_binary` 列对大小写变体仍为 0（BINARY 字节不同），但 "
                  "`eq_parent_default_nocase` 全部为 1 且 FK 检查为空——证明差异纯粹来自排序序列，"
                  "把源键排序语义带入目标即可修复类 A 行，无需任何值投影。\n")
        md.append("## 6. 新方案封存库 D3（通过凭证绑定字节；规范化孪生源 + keep）\n")
        for q in sql_evidence["queries"]["imprint_canonical"]:
            md.append(sq.render_query_md(q))
        (ev_dir / "sql_evidence.md").write_text("\n".join(md), encoding="utf-8")

        # 投影审计 markdown
        audit_md = ["# r051 键投影审计（自动生成）", "",
                    "只列出参与复合主键/外键的目标列；`value_changed=是` 即投影真正改写了键值。", ""]
        for name in ("P0_naive", "P1_text_unify", "P2_cast_guard", "P3_canonical"):
            audit_md.append(render_audit_md(audits[name], name))
        (ev_dir / "projection_audit.md").write_text("\n".join(audit_md), encoding="utf-8")

        # 9) 行级裁定 --------------------------------------------------------
        p2_info = {"stage": rec2["error"]["stage"], "code": rec2["error"]["code"]}
        verdicts = build_verdicts(orphans, p2_info)
        save_json(ev_dir / "row_verdicts.json", verdicts)
        (ev_dir / "ROW_VERDICTS.md").write_text(render_verdicts_md(verdicts), encoding="utf-8")

    finally:
        if state_ctx is not None:
            state_ctx.cleanup()

    # 10) 汇总与运行报告 ----------------------------------------------------
    report["finished_utc"] = datetime.now(timezone.utc).isoformat()
    report["checks"] = checks.items
    report["all_checks_passed"] = checks.all_ok
    save_json(ev_dir / "summary.json", report)

    run_md = ["# r051 演练运行报告", "",
              f"- 开始：{started}", f"- 结束：{report['finished_utc']}",
              f"- SQLite：{sqlite3.sqlite_version} / Python {sys.version.split()[0]}",
              f"- 全部断言通过：**{checks.all_ok}**（{len(checks.items)} 项）", "",
              "| 检查 | 结果 | 细节 |", "| --- | --- | --- |"]
    for item in checks.items:
        run_md.append(f"| {item['name']} | {'PASS' if item['ok'] else 'FAIL'} | {str(item['detail'])[:160]} |")
    run_md += ["", "## 产物", "",
               "- `evidence/summary.json` — 全部编号、摘要、findings 与断言",
               "- `evidence/receipts/*.json` — 四份演练的完整凭证（含阻塞错误细节）",
               "- `evidence/plans/*_plan.json` — 冻结计划原文",
               "- `evidence/sql_evidence.md` / `sql_evidence.json` — 直接 SQL 对照（含 NOCASE 修复反证）",
               "- `evidence/projection_audit.md` / `.json` — 逐行投影前后值",
               "- `evidence/row_verdicts.json` / `ROW_VERDICTS.md` — 行级 A/B 裁定",
               "- `evidence/lane_history.json` / `compare_canonical_runs.json` / `workspace.json`",
               "- `direct_sql_checks.sql` — 可手工复跑的 SQL",
               "- `out/artifacts/*.sqlite` — 源库 D1/D2、登记回读镜像、P0/P1 同构复制品、"
               "NOCASE 修复反证库、P3 封存库 D3、回退镜像"]
    (ev_dir / "run_report.md").write_text("\n".join(run_md) + "\n", encoding="utf-8")

    print(f"\n== 完成：{len(checks.items)} 项断言全部通过；证据目录 {ev_dir}")
    print(f"   摘要：{ev_dir / 'summary.json'}")
    return 0 if checks.all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
