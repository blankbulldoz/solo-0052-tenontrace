"""跨 SQLite 运行时演练矩阵：同一份迁移合同，多个样本 × 多个运行时。

矩阵里每个「格子」= 一个样本 × 一个运行时。一格的结果只能是四类之一：

===============  ==========================================================
``passed``         样本满足合同，运行时能建出结构，数据投影与其他格一致。
``sample_blocked`` 样本或冻结计划不满足合同（缺列、缺表、约束冲突…）。
``runtime_blocked`` 运行时不支持计划要用的 SQLite 能力（函数、语法、编译项）。
``divergent``      结构建成、投影成功，但逐表内容指纹与其他格不同。
===============  ==========================================================

每个格子都由目标解释器独立执行（``<python> -B -m examples.matrix run ...``），
不在编排进程里偷跑，所以两套 Python 所带的 SQLite 才是真正并排的两行。一次
矩阵写出：

* ``matrix.json``：每格的样本绑定（来源摘要、目录、计划摘要）、运行时画像
  （Python/SQLite 版本、source id、能力探测、编译项）和演练证据（逐表行数与
  内容指纹、候选摘要、阻塞详情），外加逐表并排比较；
* ``evidence/<sample>@<runtime>.json``：单格证据，重跑后可直接与旧的格子对读；
* 终端摘要：按样本 × 运行时列出结论与原因，再列出目标表内容指纹差异。

用法（在项目根目录）::

    python3 -m examples.matrix samples
    python3 -m examples.matrix capabilities --python /path/to/other/python
    python3 -m examples.matrix run --sample ingot --runtime local --out /tmp/one
    python3 -m examples.matrix matrix --runtime local --runtime /path/to/python --out /tmp/matrix
    python3 -m examples.matrix inspect --matrix /tmp/matrix/matrix.json

``matrix`` 结束时如果任何格与样本声明的期望结论不符，返回非零退出码。
"""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from tenontrace import blueprints, cartridges, rehearsal
from tenontrace.capabilities import classify
from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.errors import DomainError
from tenontrace.store import Store

MATRIX_FORMAT = 1
RUNNER = Path(__file__).resolve()
PROJECT = RUNNER.parent.parent
PROBE_CODE = ("import json;from tenontrace.capabilities import runtime;"
              "print(json.dumps(runtime().as_json(), ensure_ascii=False))")

# ---------------------------------------------------------------------------
# 样本：来源 DDL + 目标合同 + 期望结论。
#
#   sql       建库脚本；缺能力的运行时会在执行时失败
#   requires  计划显式声明的能力（与 capabilities.CAPABILITIES 对齐）
#   outcome   与其他运行时同跑时的期望结论；divergent 的样本单独跑时可为 passed
# ---------------------------------------------------------------------------

SAMPLES = {
    "ingot": {
        "title": "锭样三表",
        "notes": "复合键、数字文本、空引用与二进制涂层；两个运行时都应通过。",
        "requires": [],
        "outcome": "passed",
        "sql": """
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               mass_text TEXT, batch_ref TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading),
                                FOREIGN KEY (serial) REFERENCES ingot(serial));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', x'00F3'),
                                     (402, 'r04', 4, '1500', 'slate', NULL),
                                     (403, 's12', 4, '990', 'opal', x'11'),
                                     (404, NULL, 4, '100', NULL, NULL);
            INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');
        """,
    },
    "missing_column": {
        "title": "缺字段样本",
        "notes": "来源只有 serial/label，合同却要投影不存在的 batch_ref：冻结计划时被拒。",
        "requires": [],
        "outcome": "sample_blocked",
        "sql": """
            CREATE TABLE label_card (serial INTEGER PRIMARY KEY, label TEXT);
            INSERT INTO label_card VALUES (1, '甲'), (2, '乙');
        """,
    },
    "generated_source": {
        "title": "生成列来源",
        "notes": "来源自带 STORED 生成列；工作台按 README 约定拒绝接入，结论为样本不满足。",
        "requires": [],
        "outcome": "sample_blocked",
        "sql": """
            CREATE TABLE coil_lot (
                cell TEXT NOT NULL, epoch INTEGER NOT NULL, mass_mg INTEGER NOT NULL,
                mass_kg REAL GENERATED ALWAYS AS (round(mass_mg / 1000.0, 2)) STORED,
                PRIMARY KEY (cell, epoch)) STRICT, WITHOUT ROWID;
            INSERT INTO coil_lot (cell, epoch, mass_mg) VALUES
                ('r04', 3, 1250), ('s12', 4, 2675), ('s12', 5, 565), ('s12', 6, 605);
        """,
    },
    "unistr_index": {
        "title": "unistr 表达式索引",
        "notes": "3.50 起才有 unistr()；合同在目标列 check 与表达式索引里使用它，旧运行时建表即失败。",
        "requires": ["unistr"],
        "outcome": "runtime_blocked",
        "outcome_by_capability": {"unistr": {"yes": "passed", "no": "runtime_blocked"}},
        "sql": """
            CREATE TABLE parts (serial INTEGER PRIMARY KEY, label TEXT, lot TEXT);
            INSERT INTO parts VALUES (1, '一号', 'A'), (2, '二号', NULL);
        """,
    },
    "generated_target": {
        "title": "生成列目标",
        "notes": "来源只有 mass_mg；目标用 STORED 生成列 round(mass_mg/1000.0, 2) 求千克数。"
                 "两个运行时都能建成，但 565/605 的舍入不同，内容指纹会分叉。",
        "requires": ["round"],
        "semantic_probe": "round_half_even",
        "outcome": "divergent",
        "sql": """
            CREATE TABLE lot (serial INTEGER PRIMARY KEY, mass_mg INTEGER NOT NULL);
            INSERT INTO lot VALUES (1, 1250), (2, 2675), (3, 565), (4, 605);
        """,
    },
}

CONTRACTS = {
    "ingot": {
        "title": "锭样三表迁移",
        "targets": [
            {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "note", "kind": "TEXT", "from": {"column": "note"}}],
             "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
            {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "mass_mg", "kind": "INTEGER", "from": {"column": "mass_text", "cast": "text_integer"}},
                {"name": "batch_ref", "kind": "TEXT", "from": {"column": "batch_ref"}},
                {"name": "coating", "kind": "BLOB", "from": {"column": "coating"}},
                {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
             "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
             "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
            {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "reading", "kind": "INTEGER", "from": {"column": "reading"}},
                {"name": "memo", "kind": "TEXT", "from": {"column": "memo"}}],
             "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
        ],
        "omit": [],
    },
    "missing_column": {
        "title": "缺字段迁移",
        "targets": [
            {"name": "piece", "source": "label_card", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "batch_ref", "kind": "TEXT", "from": {"column": "batch_ref"}},
                {"name": "label", "kind": "TEXT", "from": {"column": "label"}}]},
        ],
        "omit": [],
    },
    "generated_source": {
        "title": "生成列来源迁移",
        "targets": [
            {"name": "coil", "source": "coil_lot", "key": ["cell", "epoch"], "columns": [
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "mass_mg", "kind": "INTEGER", "from": {"column": "mass_mg"}},
                {"name": "mass_kg", "kind": "REAL", "from": {"column": "mass_kg"}}]},
        ],
        "omit": [],
    },
    "unistr_index": {
        "title": "unistr 表达式索引迁移",
        "targets": [
            {"name": "part", "source": "parts", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "label", "kind": "TEXT", "from": {"column": "label"},
                 "check": 'unistr("label") IS NOT NULL'},
                {"name": "lot", "kind": "TEXT", "from": {"column": "lot"}}],
             "indexes": [{"name": "part_label", "columns": ["label"],
                          "expression": 'unistr("label")'}]},
        ],
        "omit": [],
    },
    "generated_target": {
        "title": "生成列千克数迁移",
        "targets": [
            {"name": "coil", "source": "lot", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "mass_mg", "kind": "INTEGER", "from": {"column": "mass_mg"}},
                {"name": "mass_kg", "kind": "REAL",
                 "from": {"generated": 'round("mass_mg" / 1000.0, 2)'}}]},
        ],
        "omit": [],
    },
}

SAMPLE_NAMES = list(SAMPLES)
DEFAULT_RUNTIMES = ["local"]


# ---------------------------------------------------------------------------
# 单格执行：先构造来源字节与目录，再冻结合同、演练、归类。
# ---------------------------------------------------------------------------

def build_source(sample):
    with image_connection() as db:
        db.executescript(SAMPLES[sample]["sql"])
        return db.serialize()


def source_ddl(sample):
    with image_connection() as db:
        try:
            db.executescript(SAMPLES[sample]["sql"])
        except Exception:
            return []
        return [row[0] for row in db.execute(
            "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type DESC, name")]


def catalog_of(data):
    with image_connection(data) as db:
        tables = []
        for scope, name, kind, *_ in db.execute("PRAGMA table_list").fetchall():
            if scope != "main" or name.startswith("sqlite_"):
                continue
            count = db.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            tables.append({"name": name, "kind": kind, "rows": count})
    return {"tables": tables, "rows": sum(item["rows"] for item in tables if item["kind"] == "table")}


def local_profile():
    from tenontrace.capabilities import runtime

    profile = runtime().as_json()
    profile["python"] = sys.version.split()[0]
    profile["interpreter"] = "local"
    profile["executable"] = sys.executable
    profile["workspace"] = str(PROJECT)
    return profile


def evaluate(store, sample, source):
    """冻结合同 → 演练 → 归类结论。store 已登记该样本字节。"""
    contract = {**CONTRACTS[sample], "source": source}
    result = {"sample": sample, "source_sha256": source, "contract": contract,
              "status": None, "failure": None, "evidence": None}
    try:
        blueprint = blueprints.prepare(store, contract)
    except DomainError as exc:
        result.update(status="sample_blocked",
                      failure={"phase": "freeze", "kind": "sample_blocked", **exc.payload()})
        return result
    result["blueprint"] = blueprint["id"]
    try:
        entry = rehearsal.execute(store, blueprint["id"])
    except DomainError as exc:
        result.update(status="sample_blocked",
                      failure={"phase": "rehearse", "kind": "sample_blocked", **exc.payload()})
        return result
    proof = entry["receipt"]
    result["plan_sha256"] = proof["plan_sha256"]
    result["evidence"] = {
        "rehearsal": entry["id"], "candidate": proof["candidate"],
        "tables": [{"table": t["table"], "rows": t["rows"], "content_sha256": t["content_sha256"],
                    "schema_sha256": t["schema_sha256"]} for t in proof["tables"]],
    }
    if proof["status"] == "passed":
        result["status"] = "passed"
    else:
        error = proof["error"]
        status = classify(DomainError(error["code"], error.get("message", "")))
        result.update(status=status, failure={"phase": "rehearse", "kind": status, **error})
    return result


def cell(sample, *, title=None):
    """在本进程内执行一格：新控制库、本格样本字节、合同与演练证据。

    控制库放在临时目录里，退出即丢弃；格子的全部证据都在返回值里，不依赖
    控制库仍然存在。
    """
    profile = local_profile()
    definition = {"title": SAMPLES[sample]["title"], "notes": SAMPLES[sample]["notes"],
                  "requires": list(SAMPLES[sample]["requires"])}
    result = {"sample": sample, "runtime": "local", "runtime_profile": profile,
              "sample_definition": definition, "source_sha256": None,
              "status": None, "failure": None, "evidence": None}
    try:
        data = build_source(sample)
    except Exception as exc:  # sqlite3.DatabaseError 的子类名跨版本不同
        return {**result, "status": "runtime_blocked",
                "failure": {"phase": "build", "kind": "runtime_blocked", "code": "sample_build",
                            "message": "本运行时无法生成该样本。", "sqlite": str(exc)},
                "sample_definition": {**definition, "ddl": source_ddl(sample)}}
    result["sample_definition"] = {**definition, "ddl": source_ddl(sample)}
    result["source_sha256"] = hashlib.sha256(data).hexdigest()
    result["catalog"] = catalog_of(data)
    with tempfile.TemporaryDirectory(prefix="tenon-cell-") as holder:
        store = Store(Control(Path(holder) / "control.sqlite"))
        try:
            cartridges.register(store, title or SAMPLES[sample]["title"], data)
        except DomainError as exc:
            # 工作台按 README 约定拒绝接入（视图、生成列等）：样本不满足合同。
            return {**result, "status": "sample_blocked",
                    "failure": {"phase": "catalog", "kind": "sample_blocked", **exc.payload()}}
        result.update(evaluate(store, sample, result["source_sha256"]))
    return result


# ---------------------------------------------------------------------------
# 编排：每个格子交给目标解释器执行；本地运行也走子进程，保持同一路径。
# ---------------------------------------------------------------------------

def spawn_worker(sample, python):
    label = "local" if python in (None, "local") else python
    interpreter = sys.executable if label == "local" else python
    with tempfile.TemporaryDirectory(prefix="tenon-worker-") as tmp:
        try:
            finished = subprocess.run(
                [interpreter, "-B", "-m", "examples.matrix", "run", "--sample", sample,
                 "--runtime", "local", "--out", tmp, "--json"],
                cwd=PROJECT, capture_output=True, text=True)
        except OSError as exc:
            raise SystemExit(f"运行时 {label} 无法启动：{exc}") from None
        if finished.returncode not in (0, 1) or not finished.stdout.strip():
            return {"sample": sample, "runtime": label, "status": "runtime_blocked",
                    "runtime_profile": {"interpreter": label, "python": "?", "sqlite": "?",
                                        "capabilities": {}, "compile_options": []},
                    "sample_definition": {"title": SAMPLES[sample]["title"]},
                    "source_sha256": None, "failure": {
                        "phase": "worker", "kind": "runtime_blocked", "code": "worker_failed",
                        "message": "该解释器无法执行本格。", "sqlite": finished.stderr.strip()[-400:]}}
        result = json.loads(finished.stdout)
        result["runtime"] = label
        result["runtime_profile"]["interpreter"] = label
        if label != "local":
            result["runtime_profile"]["executable"] = interpreter
        return result


def mark_divergence(results):
    """同一来源字节在不同格上建成功但目标内容不同 → divergent。"""
    for result in results:
        if result["status"] != "passed" or not result.get("evidence"):
            continue
        peers = [other for other in results
                 if other is not result and other.get("evidence")
                 and other["status"] in {"passed", "divergent"}
                 and other["source_sha256"] == result["source_sha256"]]
        for table in result["evidence"]["tables"]:
            matches = [other for other in peers for candidate in other["evidence"]["tables"]
                       if candidate["table"] == table["table"]
                       and candidate["content_sha256"] != table["content_sha256"]]
            if matches:
                differing = sorted({f"{other['sample']}@{other['runtime']}" for other in matches})
                result["status"] = "divergent"
                result["failure"] = {"phase": "compare", "kind": "divergent", "code": "content_diverged",
                                     "message": "同一来源在不同运行时投影出不同内容。",
                                     "details": {"tables": [table["table"]],
                                                 "semantic_requirement": SAMPLES[result["sample"]].get("semantic_probe"),
                                                 "runtime_difference": explain(result, matches)}}
                table["diverges_from"] = differing
    return results


def explain(result, peers):
    """并排列出本格与对照格的运行时能力差异，解释内容为何不同。"""
    mine = result["runtime_profile"].get("capabilities", {})
    rows = []
    for peer in {id(item): item for item in peers}.values():
        theirs = peer["runtime_profile"].get("capabilities", {})
        differing = sorted(name for name in set(mine) | set(theirs) if mine.get(name) != theirs.get(name))
        rows.append({"peer": f"{peer['sample']}@{peer['runtime']}",
                     "sqlite": [result["runtime_profile"].get("sqlite"), peer["runtime_profile"].get("sqlite")],
                     "capabilities": {name: [mine.get(name), theirs.get(name)] for name in differing}})
    return rows


def compare(results):
    """按目标表并排比较所有产出内容的格。"""
    entries = [r for r in results if r.get("evidence") and r["evidence"]["tables"]]
    tables = {}
    for item in entries:
        for table in item["evidence"]["tables"]:
            tables.setdefault(table["table"], {})[f"{item['sample']}@{item['runtime']}"] = {
                "rows": table["rows"], "content_sha256": table["content_sha256"]}
    rows = []
    for name in sorted(tables):
        cells = tables[name]
        distinct = len({value["content_sha256"] for value in cells.values()})
        rows.append({"table": name, "cells": cells, "distinct": distinct,
                     "state": "equal" if distinct <= 1 else "changed"})
    return {"cells": len(results),
            "passed": sum(r["status"] == "passed" for r in results),
            "divergent": sum(r["status"] == "divergent" for r in results),
            "blocked": sum(r["status"] in {"sample_blocked", "runtime_blocked"} for r in results),
            "tables": rows}


def write_report(results, out):
    out = Path(out)
    (out / "evidence").mkdir(parents=True, exist_ok=True)
    for result in results:
        stem = f"{result['sample']}@{result['runtime'].replace('/', '_')}"
        path = out / "evidence" / f"{stem}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        result["evidence_file"] = str(path.relative_to(out))
    payload = {"format": MATRIX_FORMAT, "project": "tenontrace", "cells": results,
               "comparison": compare(results)}
    (out / "matrix.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                                     encoding="utf-8")
    return payload


def inspect(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cells = payload["cells"]
    runtimes = list(dict.fromkeys(item["runtime"] for item in cells))
    samples = list(dict.fromkeys(item["sample"] for item in cells))
    grid = {}
    for item in cells:
        grid.setdefault(item["sample"], {})[item["runtime"]] = {
            "status": item["status"], "reason": reason(item)}
    return {"samples": samples, "runtimes": runtimes, "grid": grid,
            "comparison": payload.get("comparison", {"tables": []}), "cells": cells}


def reason(item):
    """一句话说明该格为什么属于四类中的某一类。"""
    failure = item.get("failure") or {}
    if item["status"] == "passed":
        return "合同满足，内容指纹与其他格一致"
    if item["status"] == "divergent":
        tables = failure.get("details", {}).get("tables", [])
        return f"结构建成但 {', '.join(tables)} 的内容与其他运行时不同"
    if not failure:
        return "—"
    if item["status"] == "runtime_blocked":
        sqlite = failure.get("sqlite") or failure.get("details", {}).get("sqlite") or failure.get("message", "")
        if failure.get("phase") == "build":
            return f"本运行时无法生成样本：{sqlite}"
        caps = failure.get("capabilities") or {}
        absent = caps.get("absent") or []
        suffix = f"（缺少 {', '.join(absent)}）" if absent else ""
        return f"运行时不支持计划所需结构/能力{suffix}：{sqlite}"
    return f"{failure.get('phase')} 阶段违反合同：{failure.get('code')} — {failure.get('message')}"


def render_cell(result):
    profile = result.get("runtime_profile", {})
    lines = [f"[{result['sample']} @ {result['runtime']}] "
             f"SQLite {profile.get('sqlite', '?')} · Python {profile.get('python', '?')}",
             f"  结论：{result['status']} — {reason(result)}"]
    if result.get("source_sha256"):
        lines.append(f"  来源 {result['source_sha256'][:16]} · 行 {result.get('catalog', {}).get('rows', '—')}")
    if result.get("failure"):
        details = result["failure"].get("details") or {}
        sqlite = details.get("sqlite") or result["failure"].get("sqlite")
        if sqlite and sqlite not in reason(result):
            lines.append(f"  SQLite：{sqlite}")
        caps = result["failure"].get("capabilities")
        if caps:
            lines.append(f"  计划需要 {caps['required']['build']}；本运行时缺少 {caps['absent']}")
        divergence = details.get("runtime_difference")
        if divergence:
            for peer in divergence:
                pairs = "；".join(f"{name} {left}→{right}" for name, (left, right)
                                 in peer["capabilities"].items())
                lines.append(f"  与 {peer['peer']} 相比：SQLite {peer['sqlite'][0]}→{peer['sqlite'][1]}"
                             + (f" · {pairs}" if pairs else ""))
    if result.get("evidence"):
        for table in result["evidence"]["tables"]:
            delta = f"（与 {', '.join(table['diverges_from'])} 不同）" if table.get("diverges_from") else ""
            lines.append(f"  {table['table']}: {table['rows']} 行 {table['content_sha256'][:16]}{delta}")
    return "\n".join(lines)


def width(text):
    """终端显示宽度：CJK 与全角标点按两列计。"""
    return sum(2 if ord(char) > 0x2E7F else 1 for char in text)


def pad(text, columns):
    return text + " " * max(0, columns - width(text))


def render(payload):
    lines = []
    samples = payload["samples"]
    runtimes = payload["runtimes"]
    columns = max(width(name) for name in samples) + 2
    runtime_columns = [max(width(name) + 1, 16) + 12 for name in runtimes]
    lines.append(pad("样本", columns) + "".join(
        pad(f"@{name}", each) for name, each in zip(runtimes, runtime_columns)))
    for sample in samples:
        row = pad(sample, columns)
        for runtime_name, each in zip(runtimes, runtime_columns):
            item = payload["grid"].get(sample, {}).get(runtime_name)
            row += pad(item["status"] if item else "—", each)
        lines.append(row)
    lines.append("")
    lines.append("逐格原因：")
    for sample in samples:
        for runtime_name in runtimes:
            item = payload["grid"].get(sample, {}).get(runtime_name)
            if item:
                lines.append(f"  {sample} @ {runtime_name}: {item['status']} — {item['reason']}")
    if payload["comparison"]["tables"]:
        lines.append("")
        lines.append("按目标表比较内容指纹：")
        for table in payload["comparison"]["tables"]:
            mark = "一致" if table["state"] == "equal" else f"{table['distinct']} 种结果"
            lines.append(f"  {table['table']}: {mark}")
            for label, value in table["cells"].items():
                lines.append(f"    {label:<44} {value['rows']} 行 {value['content_sha256'][:16]}")
    return "\n".join(lines)


def acceptable(sample, profile):
    """该运行时下可接受的结论。

    期望可以按运行时能力而不是版本号给出（例如 ``unistr`` 有无），因为同一
    版本号可能编译进不同能力。``divergent`` 需要另一格作对照；只有一格时，
    内容当然只会与它自己相同，因此 ``passed`` 也可接受。
    """
    sample_spec = SAMPLES[sample]
    declared = sample_spec["outcome"]
    for capability, outcomes in sample_spec.get("outcome_by_capability", {}).items():
        present = (profile.get("capabilities") or {}).get(capability, False)
        declared = outcomes["yes" if present else "no"]
    if declared == "divergent":
        return {"divergent", "passed"}
    return {declared}


def selfcheck(results):
    return [{"sample": item["sample"], "runtime": item["runtime"], "status": item["status"],
             "expected": sorted(acceptable(item["sample"], item["runtime_profile"]))}
            for item in results
            if item["status"] not in acceptable(item["sample"], item["runtime_profile"])]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def probe(python):
    label = python or "local"
    if label == "local":
        return local_profile()
    try:
        finished = subprocess.run([label, "-B", "-c", PROBE_CODE], cwd=PROJECT,
                                  capture_output=True, text=True)
    except OSError as exc:
        raise SystemExit(f"运行时 {label} 无法启动：{exc}") from None
    if finished.returncode:
        raise SystemExit(f"无法在 {label} 中探测运行时：{finished.stderr.strip()[:400]}")
    profile = json.loads(finished.stdout)
    profile["interpreter"] = label
    profile["executable"] = label
    profile["workspace"] = str(PROJECT)
    version = subprocess.run([label, "-B", "-c", "import sys;print(sys.version.split()[0])"],
                             capture_output=True, text=True)
    profile["python"] = version.stdout.strip() or "?"
    return profile


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("samples", help="列出样本、所需能力与期望结论")
    listing.add_argument("--json", action="store_true")

    caps = sub.add_parser("capabilities", help="探测某个运行时")
    caps.add_argument("--python", default="local")
    caps.add_argument("--json", action="store_true")

    one = sub.add_parser("run", help="在当前解释器里执行一格并写出证据")
    one.add_argument("--sample", required=True, choices=SAMPLE_NAMES)
    one.add_argument("--runtime", default="local", help="仅作为标签，执行总在当前解释器")
    one.add_argument("--out", type=Path, default=Path("matrix-cell"))
    one.add_argument("--json", action="store_true")

    matrix = sub.add_parser("matrix", help="跑完整矩阵（每格在目标解释器里执行）")
    matrix.add_argument("--sample", action="append", choices=SAMPLE_NAMES, default=[])
    matrix.add_argument("--runtime", action="append", default=[])
    matrix.add_argument("--out", type=Path, default=Path("matrix-out"))
    matrix.add_argument("--json", action="store_true")

    view = sub.add_parser("inspect", help="只读查看已写出的矩阵报告")
    view.add_argument("--matrix", type=Path, default=Path("matrix-out/matrix.json"))
    view.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "samples":
        rows = [{"sample": name, "title": SAMPLES[name]["title"], "requires": SAMPLES[name]["requires"],
                 "outcome": SAMPLES[name]["outcome"], "notes": SAMPLES[name]["notes"]}
                for name in SAMPLE_NAMES]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            columns = max(width(row["title"]) for row in rows) + 2
            print("\n".join(f"{row['sample']:<18}{pad(row['title'], columns)}"
                            f"{row['outcome']:<16}"
                            f"{'需要 ' + '、'.join(row['requires']) if row['requires'] else '通用'}"
                            for row in rows))
        return 0
    if args.command == "capabilities":
        profile = probe(args.python)
        print(json.dumps(profile, ensure_ascii=False, indent=2) if args.json else
              f"SQLite {profile['sqlite']} · {profile['sqlite_source_id']}\n" +
              "、".join(f"{name}={'有' if ok else '否'}" for name, ok in profile["capabilities"].items()))
        return 0
    if args.command == "run":
        result = cell(args.sample)
        if args.runtime != "local":
            current = Path(sys.executable).resolve()
            try:
                requested = Path(args.runtime).resolve()
            except OSError:
                requested = None
            if not (requested == current or (requested and requested.name.startswith("python3")
                                             and requested.samefile(sys.executable))):
                raise SystemExit(
                    f"run 只在当前解释器执行（{current}）；"
                    f"请用 matrix --runtime {args.runtime} 让它作为矩阵的一行运行。")
            result["runtime"] = str(current)
        result["runtime"] = args.runtime
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "cell.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True),
                                       encoding="utf-8")
        if args.json:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print(render_cell(result))
        expected = acceptable(args.sample, result["runtime_profile"])
        return 0 if result["status"] in expected else 1
    if args.command == "inspect":
        payload = inspect(args.matrix)
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else render(payload))
        return 0
    samples = args.sample or SAMPLE_NAMES
    runtimes = list(dict.fromkeys(args.runtime or DEFAULT_RUNTIMES))
    for runtime_name in runtimes:
        if runtime_name != "local":
            probe(runtime_name)  # 先确认解释器可执行，避免跑到一半才失败
    results = [spawn_worker(sample, runtime_name) for runtime_name in runtimes for sample in samples]
    mark_divergence(results)
    write_report(results, args.out)
    payload = inspect(Path(args.out) / "matrix.json")
    mismatches = selfcheck(results)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(payload))
        print(f"\n报告：{Path(args.out) / 'matrix.json'}")
        if mismatches:
            print("与样本期望不符：")
            for item in mismatches:
                print(f"  {item['sample']} @ {item['runtime']}: {item['status']}（期望 {item['expected']}）")
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
