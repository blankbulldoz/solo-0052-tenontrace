"""铸样交接件证据流水线。

用榫谱自带的库内 API（与 HTTP 接口同一套实现）完成：
建快照 → 登记源目录 → 冻结计划 → 演练 → 封存 → 导出候选 → 采集取证 JSON。

所有产物落在 ``handover/snapshots``、``handover/artifacts``、``handover/evidence``，
控制库落在 ``handover/state/control.sqlite``，接手人也可以用
``python3 -m tenontrace --state handover/state/control.sqlite`` 打开工作台复核。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import datetime as _dt
from pathlib import Path

# 让本脚本无论从哪里启动都能导入仓库里的 tenontrace。
ROOT = Path(__file__).resolve().parents[1]          # /workspace/handover
WORKSPACE = ROOT.parent                              # /workspace
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from tenontrace.cartridges import register          # noqa: E402
from tenontrace.blueprints import prepare           # noqa: E402
from tenontrace.rehearsal import execute             # noqa: E402
from tenontrace.imprints import seal                # noqa: E402
from tenontrace.receipts import compare             # noqa: E402
from tenontrace.control import Control              # noqa: E402
from tenontrace.store import Store                  # noqa: E402
from tenontrace.wire import digest                  # noqa: E402
from tenontrace.sample_data import raw_example, example_blueprint  # noqa: E402

from kit.sources import SNAPSHOTS                   # noqa: E402

SNAP_DIR = ROOT / "snapshots"
ART_DIR = ROOT / "artifacts"
EVID_DIR = ROOT / "evidence"
FROZEN_DIR = EVID_DIR / "frozen"
PLAN_DIR = ROOT / "plans"
STATE_DB = ROOT / "state" / "control.sqlite"

for directory in (SNAP_DIR, ART_DIR, EVID_DIR, FROZEN_DIR, STATE_DB.parent):
    directory.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 基础工具

def sha256_file(path: Path) -> str:
    return digest(path.read_bytes())


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def _json_safe(value):
    if isinstance(value, (bytes, bytearray)):
        return {"__blob_hex__": bytes(value).hex()}
    if isinstance(value, sqlite3.Row):
        return {k: _json_safe(v) for k, v in dict(value).items()}
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fresh_control() -> Control:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(STATE_DB) + suffix)
        if p.exists():
            p.unlink()
    return Control(STATE_DB)


def open_control() -> Control:
    return Control(STATE_DB)


# ---------------------------------------------------------------- 快照

def build_snapshots() -> dict:
    """构造三份现场快照 + 内置示例源快照，写文件并返回摘要。"""
    info = {}
    for key, (filename, title, builder, _usage) in SNAPSHOTS.items():
        data = builder()
        path = SNAP_DIR / filename
        path.write_bytes(data)
        info[key] = {
            "key": key, "file": str(path.relative_to(ROOT)), "title": title,
            "bytes": len(data), "sha256": digest(data),
        }
    # 仓库自带示例的原始快照也落一份，保证基线样例可独立打开。
    baseline = raw_example()
    bpath = SNAP_DIR / "baseline-example.sqlite"
    bpath.write_bytes(baseline)
    info["baseline_example"] = {
        "key": "baseline_example", "file": str(bpath.relative_to(ROOT)),
        "title": "内置锭样示例原始快照", "bytes": len(baseline), "sha256": digest(baseline),
    }
    return info


def _snapshot_bytes(info: dict) -> bytes:
    return (ROOT / info["file"]).read_bytes()


# ---------------------------------------------------------------- 计划回放

def bind_plan(plan_filename: str, source_digest: str) -> dict:
    payload = json.loads((PLAN_DIR / plan_filename).read_text(encoding="utf-8"))
    payload["source"] = source_digest
    return payload


def run_plan_file(store: Store, plan_filename: str, source_digest: str,
                  label: str, artifact_name: str | None = None,
                  *, do_seal: bool = True) -> dict:
    """冻结一份 plans/ 下的计划并演练；通过则封存并导出候选库。"""
    payload = bind_plan(plan_filename, source_digest)
    blueprint = prepare(store, payload)
    rehearsal = execute(store, blueprint["id"])
    receipt = rehearsal["receipt"]

    bundle = {
        "label": label,
        "plan_file": f"plans/{plan_filename}",
        "blueprint_id": blueprint["id"],
        "rehearsal_id": rehearsal["id"],
        "source_digest": source_digest,
        "frozen_plan": blueprint["plan"],
        "impact": blueprint.get("impact"),
        "receipt": receipt,
        "seal": None,
        "artifact": None,
    }
    write_json(FROZEN_DIR / f"{label}.plan.json", blueprint["plan"])

    if receipt["status"] == "passed" and artifact_name:
        candidate_bytes = store.image(receipt["candidate"])
        artifact_path = ART_DIR / artifact_name
        artifact_path.write_bytes(candidate_bytes)
        assert digest(candidate_bytes) == receipt["candidate"], "候选导出摘要不一致"
        bundle["artifact"] = {
            "file": str(artifact_path.relative_to(ROOT)),
            "bytes": len(candidate_bytes),
            "sha256": digest(candidate_bytes),
        }
        if do_seal:
            imprint = seal(store, rehearsal["id"])
            bundle["seal"] = {
                "imprint_id": imprint["id"],
                "checksum": imprint["checksum"],
                "certificate": imprint["certificate"],
            }
    write_json(EVID_DIR / f"run-{label}.json", _json_safe(bundle))
    return bundle


def register_catalog(store: Store, key: str, info: dict) -> dict:
    cartridge = register(store, info["title"], _snapshot_bytes(info))
    assert cartridge["digest"] == info["sha256"]
    write_json(EVID_DIR / f"catalog-{key}.json", _json_safe(cartridge["catalog"]))
    return cartridge


# ---------------------------------------------------------------- 001 / 1 取证

def collect_id_facts(field_info: dict, id_info: dict) -> dict:
    """直接打开源快照，采集 001/1 的字节级与关系级事实（不经计划、不经转换）。"""
    field_path = ROOT / field_info["file"]
    con = sqlite3.connect(f"file:{field_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        table_info = [dict(r) for r in con.execute("PRAGMA table_info(cast_piece)")]
        pair_rows = [dict(r) for r in con.execute(
            "SELECT piece_no, cell, epoch, mass_text, batch_ref, coating, shift, "
            "typeof(piece_no) AS storage_class, length(piece_no) AS char_len, "
            "hex(piece_no) AS hex_bytes "
            "FROM cast_piece WHERE piece_no IN ('001','1') "
            "ORDER BY piece_no COLLATE BINARY")]
        probes = dict(con.execute(
            "SELECT ('001' = '1') AS eq_default, "
            "('001' IS '1') AS is_distinct, "
            "('001' < '1') AS lt_default_collation, "
            "('001' COLLATE BINARY = '1') AS eq_binary, "
            "(SELECT count(*) FROM cast_piece WHERE piece_no='001') AS count_001, "
            "(SELECT count(*) FROM cast_piece WHERE piece_no='1') AS count_1, "
            "(SELECT count(DISTINCT piece_no) FROM cast_piece) AS distinct_tags, "
            "(SELECT count(*) FROM cast_piece) AS cast_rows").fetchone())
        assay_links = [dict(r) for r in con.execute(
            "SELECT piece_no, reading, memo FROM assay "
            "WHERE piece_no IN ('001','1') ORDER BY piece_no COLLATE BINARY, reading")]
        pair_attrs = [dict(r) for r in con.execute(
            "SELECT piece_no, cell, epoch, mass_text, batch_ref, coating, shift "
            "FROM cast_piece WHERE piece_no IN ('001','1') ORDER BY piece_no COLLATE BINARY")]
    finally:
        con.close()

    # 两行除编号与登记班组外是否完全同值（coating 为 BLOB，按 hex 比较）。
    def sig(row: dict) -> tuple:
        coating = row["coating"]
        return (row["cell"], row["epoch"], row["mass_text"], row["batch_ref"],
                coating.hex() if isinstance(coating, (bytes, bytearray)) else coating)
    same_except_tag_shift = len(pair_attrs) == 2 and sig(pair_attrs[0]) == sig(pair_attrs[1])

    id_path = ROOT / id_info["file"]
    con2 = sqlite3.connect(f"file:{id_path}?mode=ro", uri=True)
    con2.row_factory = sqlite3.Row
    try:
        tag_rows = [dict(r) for r in con2.execute(
            "SELECT tag, typeof(tag) AS storage_class, length(tag) AS char_len, "
            "hex(tag) AS hex_bytes, tag_format, recorded_by FROM piece_tag "
            "ORDER BY tag COLLATE BINARY")]
    finally:
        con2.close()

    # 直接调用工作台的投影规则，记录两种规则对这两个文本的机械结果。
    from tenontrace.projection import converted
    from tenontrace.errors import DomainError
    rule_results = {}
    for rule in ("keep", "text_integer"):
        per_tag = {}
        for tag in ("001", "1"):
            try:
                per_tag[tag] = {"ok": True, "value": converted(tag, rule)}
            except DomainError as exc:
                per_tag[tag] = {"ok": False, "error_code": exc.code,
                                "message": str(exc), "details": exc.payload()["details"]}
        rule_results[rule] = per_tag

    facts = {
        "generated_at": utc_now(),
        "question": "带 001 与 1 的现场，它们在展示和用于核对的标识上是否应该相同？",
        "main_field_source": field_info["file"],
        "identifier_column": "cast_piece.piece_no（声明类型 TEXT，来源主键）",
        "column_declaration": table_info,
        "pair_rows_raw": _json_safe(pair_rows),
        "equality_probes": _json_safe(probes),
        "assay_links_for_pair": _json_safe(assay_links),
        "pair_attribute_signature_equal_except_tag_and_shift": same_except_tag_shift,
        "dedicated_id_scene_rows": _json_safe(tag_rows),
        "projection_rule_outcomes": _json_safe(rule_results),
        "mechanical_findings": [
            "源目录事实：piece_no 声明为 TEXT 且是显式主键；'001' 与 '1' 是不同字节串"
            "（hex 303031 vs 31，长度 3 vs 1），BINARY 排序下 '001' < '1'。",
            "SQLite 默认比较与 BINARY 排序均判定二者不相等；源表中各有 1 行，"
            "化验表分别挂载在 ('001', reading) 与 ('1', reading) 两个复合主键下。",
            "两行的炉位/epoch/重量文本/批次/涂层签名完全相同，仅编号与登记班组不同，"
            "提示可能是同一铸样的两次挂牌，但这属于业务身份事实，源目录与凭证不能裁定。",
            "keep 投影（方案甲口径）逐字保留二者：目标库中仍是两个不同 TEXT 主键，"
            "展示与旧屏幕一致，核对标识按原文区分。",
            "text_integer 投影（方案乙对编号同样要求整数时）只接受规范十进制：'1'→1，"
            "'001' 触发 cast_text 阻塞；若用 Python int() 朴素归一，二者都变成 1，"
            "在 INTEGER PRIMARY KEY 上发生唯一键冲突（见 id-normalize-collision.json）。",
        ],
    }
    write_json(EVID_DIR / "id-001-vs-1-facts.json", _json_safe(facts))
    return facts


def naive_normalization_demo() -> dict:
    """演示“业务裁定 001 与 1 同一、按数值归一”这一分支的机械后果。"""
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE normalized_piece (piece_id INTEGER PRIMARY KEY, tag TEXT)")
    attempts = []
    for tag in ("001", "1", "002"):
        normalized = int(tag)  # 朴素数值归一；榫谱内置 text_integer 因前导零直接拒绝
        try:
            con.execute("INSERT INTO normalized_piece(piece_id, tag) VALUES (?, ?)",
                        (normalized, tag))
            attempts.append({"tag": tag, "normalized_id": normalized, "inserted": True})
        except sqlite3.IntegrityError as exc:
            attempts.append({
                "tag": tag, "normalized_id": normalized, "inserted": False,
                "error_type": type(exc).__name__, "sqlite_message": str(exc),
                "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None),
            })
    rows = [list(r) for r in con.execute(
        "SELECT piece_id, tag FROM normalized_piece ORDER BY piece_id")]
    con.close()
    result = {
        "generated_at": utc_now(),
        "branch": "若业务确认 '001' 与 '1' 是同一铸样并要求按数值作为核对标识",
        "method": "对文本编号做 int(tag) 朴素归一后写入 INTEGER PRIMARY KEY 目标",
        "attempts": attempts,
        "rows_that_loaded": rows,
        "mechanical_result": "001 与 1 都归一为 1，第二条插入触发 UNIQUE/PRIMARY KEY 冲突；"
                            "因此归一不能只靠投影规则，必须先有业务批准的编号对照表/合并清洗。",
    }
    write_json(EVID_DIR / "id-normalize-collision.json", result)
    return result


# ---------------------------------------------------------------- 全流程

def run_all(*, fresh: bool = True) -> dict:
    snapshots = build_snapshots()
    control = fresh_control() if fresh else open_control()
    store = Store(control)

    # 1) 内置示例方案基线（= 口径二在规范文本上的已验证实现）。
    baseline_info = snapshots["baseline_example"]
    baseline_cart = register_catalog(store, "baseline_example", baseline_info)
    baseline_payload = example_blueprint(baseline_cart["digest"])
    # 复用同一套回放器：把内置计划写成临时载荷直接执行。
    baseline_blueprint = prepare(store, baseline_payload)
    baseline_reh = execute(store, baseline_blueprint["id"])
    baseline_receipt = baseline_reh["receipt"]
    baseline_bundle = {
        "label": "baseline-example",
        "plan_file": "tenontrace/sample_data.py::example_blueprint（仓库自带示例方案）",
        "blueprint_id": baseline_blueprint["id"],
        "rehearsal_id": baseline_reh["id"],
        "source_digest": baseline_cart["digest"],
        "frozen_plan": baseline_blueprint["plan"],
        "receipt": baseline_receipt,
        "seal": None, "artifact": None,
        "queries": {},
    }
    if baseline_receipt["status"] == "passed":
        data = store.image(baseline_receipt["candidate"])
        bp = ART_DIR / "baseline-example-candidate.sqlite"
        bp.write_bytes(data)
        imp = seal(store, baseline_reh["id"])
        baseline_bundle["artifact"] = {"file": str(bp.relative_to(ROOT)),
                                       "bytes": len(data), "sha256": digest(data)}
        baseline_bundle["seal"] = {"imprint_id": imp["id"], "checksum": imp["checksum"],
                                   "certificate": imp["certificate"]}
        with sqlite3.connect(f"file:{bp}?mode=ro", uri=True) as db:
            baseline_bundle["queries"]["sum_mass_mg"] = db.execute(
                "SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]
            baseline_bundle["queries"]["fk_check"] = db.execute(
                "PRAGMA foreign_key_check").fetchall()
        with sqlite3.connect(f"file:{SNAP_DIR / 'baseline-example.sqlite'}?mode=ro", uri=True) as db:
            baseline_bundle["queries"]["source_mass_text_401"] = db.execute(
                "SELECT mass_text FROM ingot WHERE serial=401").fetchone()[0]
    write_json(EVID_DIR / "run-baseline-example.json", _json_safe(baseline_bundle))
    write_json(FROZEN_DIR / "baseline-example.plan.json", baseline_blueprint["plan"])

    # 2) 主现场登记 + 两份官方方案。
    field_info = snapshots["cast_handover"]
    field_cart = register_catalog(store, "cast_handover", field_info)
    plan_a = run_plan_file(store, "plan-a-text-preserve.json", field_cart["digest"],
                           "plan-a", artifact_name="plan-a-text-candidate.sqlite")
    plan_b = run_plan_file(store, "plan-b-integer-only.json", field_cart["digest"],
                           "plan-b", artifact_name="plan-b-integer-candidate.sqlite")

    # 3) 两份方案对照（同一来源、同构目标表名，只有重量契约不同）。
    compare_report = None
    if plan_a["receipt"]["status"] == "passed" and plan_b["receipt"]["status"] == "passed":
        compare_report = compare(plan_a["receipt"], plan_b["receipt"])
        write_json(EVID_DIR / "compare-plan-a-plan-b.json", _json_safe(compare_report))

    # 4) 标识与重量写法探针。
    id_info = snapshots["id_crosswalk"]
    id_cart = register_catalog(store, "id_crosswalk", id_info)
    probe_id_keep = run_plan_file(store, "probe-id-keep.json", id_cart["digest"],
                                  "probe-id-keep",
                                  artifact_name="probe-id-keep-candidate.sqlite")
    probe_id_int = run_plan_file(store, "probe-id-integer-key.json", id_cart["digest"],
                                 "probe-id-integer-key")
    weight_info = snapshots["weight_edges"]
    weight_cart = register_catalog(store, "weight_edges", weight_info)
    probe_w_keep = run_plan_file(store, "probe-weight-keep.json", weight_cart["digest"],
                                 "probe-weight-keep",
                                 artifact_name="probe-weight-keep-candidate.sqlite")
    probe_w_int = run_plan_file(store, "probe-weight-integer.json", weight_cart["digest"],
                                "probe-weight-integer")

    # 5) 001/1 事实采集 + 朴素归一冲突演示。
    id_facts = collect_id_facts(field_info, id_info)
    collision = naive_normalization_demo()

    manifest = {
        "package": "tenontrace-handover-cast-sample",
        "generated_at": utc_now(),
        "command": "python3 handover/run_handover.py all",
        "python": sys.version.split()[0],
        "sqlite_runtime": sqlite3.sqlite_version,
        "state_db": str(STATE_DB.relative_to(ROOT)),
        "snapshots": snapshots,
        "runs": {
            "baseline_example": _run_summary(baseline_bundle),
            "plan_a_text_preserve": _run_summary(plan_a),
            "plan_b_integer_only": _run_summary(plan_b),
            "probe_id_keep": _run_summary(probe_id_keep),
            "probe_id_integer_key": _run_summary(probe_id_int),
            "probe_weight_keep": _run_summary(probe_w_keep),
            "probe_weight_integer": _run_summary(probe_w_int),
        },
        "compare_plan_a_plan_b": "evidence/compare-plan-a-plan-b.json" if compare_report else None,
        "evidence_files": sorted(p.name for p in EVID_DIR.glob("*.json")),
        "key_numbers": {
            "baseline_example_sum_mass_mg": baseline_bundle["queries"].get("sum_mass_mg"),
            "field_plan_b_sum_mass_mg": _safe_sum(ART_DIR / "plan-b-integer-candidate.sqlite"),
            "field_cast_rows": 11,
            "pair_001_and_1_attribute_signature_equal":
                id_facts["pair_attribute_signature_equal_except_tag_and_shift"],
            "naive_normalization_collision":
                any(not a["inserted"] for a in collision["attempts"]),
        },
    }
    write_json(EVID_DIR / "manifest.json", manifest)
    write_report(manifest, baseline_bundle, plan_a, plan_b,
                 probe_id_keep, probe_id_int, probe_w_keep, probe_w_int,
                 id_facts, collision, compare_report)
    return manifest


def _run_summary(bundle: dict) -> dict:
    r = bundle["receipt"]
    return {
        "label": bundle["label"],
        "blueprint_id": bundle["blueprint_id"],
        "rehearsal_id": bundle["rehearsal_id"],
        "imprint_id": (bundle["seal"] or {}).get("imprint_id"),
        "status": r["status"],
        "error_code": (r.get("error") or {}).get("code"),
        "candidate_sha256": r.get("candidate"),
        "artifact": bundle["artifact"],
        "table_rows": [{"table": t["table"], "rows": t["rows"],
                        "content_sha256": t["content_sha256"]} for t in r["tables"]],
    }


def _safe_sum(candidate: Path):
    if not candidate.exists():
        return None
    with sqlite3.connect(f"file:{candidate}?mode=ro", uri=True) as db:
        return db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]


def run_single(name: str) -> dict:
    """单独运行一个入口（plan-a / plan-b / probes / baseline / build）。"""
    snapshots = build_snapshots()
    store = Store(open_control())
    if name == "build":
        return snapshots
    if name == "baseline":
        info = snapshots["baseline_example"]
        cart = register_catalog(store, "baseline_example", info)
        bp = prepare(store, example_blueprint(cart["digest"]))
        reh = execute(store, bp["id"])
        bundle = {"label": "baseline-example", "receipt": reh["receipt"],
                  "blueprint_id": bp["id"], "rehearsal_id": reh["id"],
                  "seal": None, "artifact": None}
        if reh["receipt"]["status"] == "passed":
            data = store.image(reh["receipt"]["candidate"])
            p = ART_DIR / "baseline-example-candidate.sqlite"
            p.write_bytes(data)
            imp = seal(store, reh["id"])
            bundle["artifact"] = {"file": str(p.relative_to(ROOT)), "sha256": digest(data)}
            bundle["seal"] = {"imprint_id": imp["id"]}
        write_json(EVID_DIR / "run-baseline-example.json", _json_safe(bundle))
        return bundle
    if name == "plan-a":
        info = snapshots["cast_handover"]
        cart = register_catalog(store, "cast_handover", info)
        return run_plan_file(store, "plan-a-text-preserve.json", cart["digest"],
                             "plan-a", artifact_name="plan-a-text-candidate.sqlite")
    if name == "plan-b":
        info = snapshots["cast_handover"]
        cart = register_catalog(store, "cast_handover", info)
        return run_plan_file(store, "plan-b-integer-only.json", cart["digest"],
                             "plan-b", artifact_name="plan-b-integer-candidate.sqlite")
    if name == "probes":
        id_info = snapshots["id_crosswalk"]
        id_cart = register_catalog(store, "id_crosswalk", id_info)
        a = run_plan_file(store, "probe-id-keep.json", id_cart["digest"], "probe-id-keep",
                          artifact_name="probe-id-keep-candidate.sqlite")
        b = run_plan_file(store, "probe-id-integer-key.json", id_cart["digest"],
                          "probe-id-integer-key")
        w_info = snapshots["weight_edges"]
        w_cart = register_catalog(store, "weight_edges", w_info)
        c = run_plan_file(store, "probe-weight-keep.json", w_cart["digest"], "probe-weight-keep",
                          artifact_name="probe-weight-keep-candidate.sqlite")
        d = run_plan_file(store, "probe-weight-integer.json", w_cart["digest"],
                          "probe-weight-integer")
        facts = collect_id_facts(snapshots["cast_handover"], id_info)
        collision = naive_normalization_demo()
        return {"id_keep": a["receipt"]["status"], "id_int": b["receipt"]["status"],
                "w_keep": c["receipt"]["status"], "w_int": d["receipt"]["status"],
                "collision": any(not x["inserted"] for x in collision["attempts"]),
                "pair_equal_signature":
                    facts["pair_attribute_signature_equal_except_tag_and_shift"]}
    raise ValueError(f"未知入口: {name}")


# ---------------------------------------------------------------- 报告

def _status_line(bundle: dict) -> str:
    r = bundle["receipt"]
    if r["status"] == "passed":
        rows = ", ".join(f"{t['table']}={t['rows']}行" for t in r["tables"])
        return f"通过（{rows}；候选 `{r['candidate'][:12]}…`）"
    err = r.get("error") or {}
    d = err.get("details") or {}
    key = d.get("source_key")
    key_txt = f"，来源键 {key}" if key else ""
    col = d.get("column")
    col_txt = f"，目标列 {col}" if col else ""
    return f"阻塞 `{err.get('code')}` @ {err.get('stage')}{col_txt}{key_txt}"


def write_report(manifest, baseline, plan_a, plan_b, pid_keep, pid_int,
                 pw_keep, pw_int, id_facts, collision, compare_report) -> None:
    L: list[str] = []
    L.append("# 铸样迁移交接件 · 自动取证报告\n")
    L.append(f"- 生成时间（UTC）：{manifest['generated_at']}")
    L.append(f"- 运行命令：`{manifest['command']}`")
    L.append(f"- Python {manifest['python']} / SQLite {manifest['sqlite_runtime']}")
    L.append(f"- 控制库：`{manifest['state_db']}`（可用 `python3 -m tenontrace --state {manifest['state_db']}` 打开工作台）\n")

    L.append("## 1. 快照与摘要\n")
    L.append("| 快照 | 文件 | 字节 | SHA-256（前 16） |")
    L.append("| --- | --- | --- | --- |")
    for key, s in manifest["snapshots"].items():
        L.append(f"| {key} | `{s['file']}` | {s['bytes']} | `{s['sha256'][:16]}` |")
    L.append("")

    L.append("## 2. 七次演练结果（凭证）\n")
    L.append("| 演练 | 计划 | 结果 |")
    L.append("| --- | --- | --- |")
    for label, b in [("基线·仓库示例方案", baseline),
                     ("方案甲·原文保留", plan_a),
                     ("方案乙·整数重量", plan_b),
                     ("探针·001/1 文本键", pid_keep),
                     ("探针·001/1 整数键", pid_int),
                     ("探针·重量写法原样", pw_keep),
                     ("探针·重量写法整数", pw_int)]:
        L.append(f"| {label} | `{b['plan_file']}` | {_status_line(b)} |")
    L.append("")

    L.append("## 3. 已确认的关键数字\n")
    kn = manifest["key_numbers"]
    L.append(f"- 仓库示例方案（`mass_text`→`mass_mg`，`text_integer`）封存候选中 "
             f"`sum(mass_mg) = {kn['baseline_example_sum_mass_mg']}`（README 基线值 3840）。")
    L.append(f"- 主交接现场方案乙候选 `cast_piece` 的 `sum(mass_mg) = {kn['field_plan_b_sum_mass_mg']}`"
             f"（10 个规范文本重量；`'010'` 重量为空不计入）。")
    L.append(f"- 主现场行数：furnace=3、cast_piece={kn['field_cast_rows']}、assay=5。")
    L.append(f"- `'001'` 与 `'1'` 两行除编号/班组外属性签名相同："
             f"**{kn['pair_001_and_1_attribute_signature_equal']}**。")
    L.append(f"- 朴素数值归一（`int()`）下 001 与 1 主键冲突被复现："
             f"**{kn['naive_normalization_collision']}**。\n")

    if compare_report:
        L.append("## 4. 方案甲 vs 方案乙 凭证对照（tenontrace.receipts.compare）\n")
        L.append(f"- 同一来源：`{compare_report['same_source']}`；候选字节相同：`{compare_report['same_bytes']}`")
        L.append("\n| 目标表 | 对照状态 | 说明 |")
        L.append("| --- | --- | --- |")
        for t in compare_report["tables"]:
            note = ""
            if t["state"] == "equal":
                note = "行数与内容指纹、结构摘要完全一致"
            elif t["state"] == "changed":
                note = ("内容/结构证据不同：主表重量列契约不同（TEXT 原文 vs INTEGER 毫克）"
                        "且 weight_basis 字面值不同")
            L.append(f"| `{t['table']}` | **{t['state']}** | {note} |")
        L.append("")

    L.append("## 5. 001 与 1 的机械事实\n")
    for finding in id_facts["mechanical_findings"]:
        L.append(f"- {finding}")
    L.append("\n明细见 `evidence/id-001-vs-1-facts.json` 与 "
             "`evidence/id-normalize-collision.json`。\n")

    L.append("## 6. 证据文件\n")
    for name in manifest["evidence_files"]:
        L.append(f"- `evidence/{name}`")
    L.append("- `artifacts/*.sqlite`：通过凭证封存后导出的独立候选库（摘要与凭证一致）。")
    L.append("- `evidence/frozen/*.plan.json`：实际冻结进控制库的完整计划。\n")

    (EVID_DIR / "evidence-report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
