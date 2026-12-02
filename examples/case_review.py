"""Reproduce two sealable candidates whose evidence differs, and locate each difference.

Candidate A converts an INTEGER source column to REAL. Every row is exactly
representable, so the per-row projection check passes, yet SQLite's REAL
accumulator rounds the per-cell SUM.

Candidate B is a control plan with only the declared type of a BLOB column
changed to ANY. Its content fingerprints equal the control's; only the schema
digest differs.

Both are sealed, so both are handoff-eligible. The script writes one control
database holding the source, three frozen plans and three sealed candidates,
exports the plan JSON, candidate images and a query file, then reports at which
stage each difference first enters:

    1 source value (before any mapping)
    2 per-row projection
    3 target write and readback (including the per-cell SUM)
    4 comparison display (content vs schema digest)
"""
import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

from tenontrace import blueprints, imprints, rehearsal
from tenontrace.cartridges import register
from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.fingerprints import readback, schema_digest
from tenontrace.projection import projected
from tenontrace.store import Store
from tenontrace.wire import digest, encode, pretty, scalar

SOURCE_SQL = """
PRAGMA foreign_keys=ON;
CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                      PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                    mass INTEGER, mass_text TEXT, batch_ref TEXT, coating BLOB,
                    FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
CREATE INDEX ingot_furnace ON ingot(cell, epoch);
CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                    PRIMARY KEY (serial, reading), FOREIGN KEY (serial) REFERENCES ingot(serial));
INSERT INTO furnace VALUES ('r04',3,'返烧'), ('r04',4,NULL), ('s12',4,'窄槽');
INSERT INTO ingot VALUES (401,'r04',3,9007199254740992,'1250','slate',x'00F3'),
                        (402,'r04',3,3,'1500','slate',NULL),
                        (403,'s12',4,990,'990','opal',x'11'),
                        (404,NULL,4,100,'100',NULL,NULL);
INSERT INTO assay VALUES (401,1,'留痕'),(401,2,NULL),(403,1,'复测');
"""

PLANS = {
    "control": dict(title="对照：mass 保持整数、涂层保持 BLOB",
                    mass_kind="INTEGER", mass_cast="keep", coating_kind="BLOB"),
    "a_cast_real": dict(title="候选 A：mass 整数转实数",
                        mass_kind="REAL", mass_cast="integer_real", coating_kind="BLOB"),
    "b_any_type": dict(title="候选 B：仅涂层声明改为 ANY",
                       mass_kind="INTEGER", mass_cast="keep", coating_kind="ANY"),
}

SOURCE_COLUMNS = ["serial", "cell", "epoch", "mass", "mass_text", "batch_ref", "coating"]


def source_bytes():
    with image_connection() as db:
        db.executescript(SOURCE_SQL)
        return db.serialize()


def field(name, kind, column=None, **extra):
    return {"name": name, "kind": kind, "from": {"column": column or name, **extra}}


def plan_for(source, title, mass_kind, mass_cast, coating_kind):
    return {"source": source, "title": title, "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", mass_kind, "mass", cast=mass_cast), field("batch_ref", "TEXT"),
            field("coating", coating_kind),
            {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def group_sums(db, table, column):
    rows = db.execute(
        f'SELECT cell, epoch, count(*), sum("{column}"), typeof(sum("{column}")) '
        f'FROM "{table}" GROUP BY cell, epoch ORDER BY cell, epoch').fetchall()
    return [{"cell": r[0], "epoch": r[1], "rows": r[2], "raw": r[3], "sum_key": scalar(r[3])[1],
             "sum_decimal": repr(r[3]), "sum_type": r[4]} for r in rows]


def numeric_equal(source_value, candidate_value, candidate_type):
    """Exact numeric comparison, not a float round-trip.

    A REAL sum that is integral is converted with int(), which is exact; an
    int source sum is never coerced to float, or 9007199254740995 would compare
    equal to 9007199254740996.0.
    """
    if candidate_type == "integer":
        candidate = candidate_value
    elif candidate_type == "real":
        candidate = int(candidate_value) if float(candidate_value).is_integer() else candidate_value
    else:
        return False
    return source_value == candidate


def source_groups(source):
    with image_connection(source) as db:
        return group_sums(db, "ingot", "mass")


def candidate_groups(candidate, column):
    with image_connection(candidate) as db:
        return group_sums(db, "cast_piece", column)


def projection_rows(source, plan):
    """Per-row projection.  Only the value and its scalar tag are compared;
    the declared target type is a DDL fact and is reported separately."""
    table = next(t for t in plan["targets"] if t["source"] == "ingot")
    watched = [f for f in table["columns"] if f["name"] in {"mass_mg", "coating"}]
    rows = []
    with image_connection(source) as db:
        for serial, *values in db.execute(
                'SELECT serial, cell, epoch, mass, mass_text, batch_ref, coating '
                'FROM ingot WHERE serial IN (401, 402) ORDER BY serial'):
            origin = dict(zip(SOURCE_COLUMNS, [serial, *values]))
            item = {"serial": serial, "source": {}, "projection": {}, "declared": {}}
            for name in ("mass", "coating"):
                item["source"][name] = {"value": repr(origin[name]),
                                        "typeof": scalar(origin[name])[0]}
            for f in watched:
                value = projected(f, origin, key=f["name"] in table["key"])
                item["projection"][f["name"]] = {"value": repr(value), "id": scalar(value)[0]}
                item["declared"][f["name"]] = f["kind"]
            rows.append(item)
    return rows


def readback_rows(candidate):
    rows = []
    with image_connection(candidate) as db:
        for serial, mass, mass_type, coating, coating_type in db.execute(
                'SELECT serial, mass_mg, typeof(mass_mg), coating, typeof(coating) '
                'FROM cast_piece WHERE serial IN (401, 402) ORDER BY serial'):
            rows.append({"serial": serial,
                         "mass_mg": {"value": repr(mass), "typeof": mass_type},
                         "coating": {"value": repr(coating), "typeof": coating_type}})
    return rows


def steps(source, candidate, plan, baseline_candidate, baseline_plan, control_receipt, receipt):
    """Compare candidate against baseline at each of the four named stages."""
    mine = projection_rows(source, plan)
    base = projection_rows(source, baseline_plan)
    mine_read = readback_rows(candidate)
    base_read = readback_rows(baseline_candidate)
    mine_sum = candidate_groups(candidate, "mass_mg")
    base_sum = candidate_groups(baseline_candidate, "mass_mg")
    mine_tables = {t["table"]: t for t in receipt["tables"]}
    base_tables = {t["table"]: t for t in control_receipt["tables"]}
    file_content_equal = receipt["candidate"] == control_receipt["candidate"]
    record = []
    for i, (a, b) in enumerate(zip(mine, base)):
        same_source = a["source"] == b["source"]
        same_projection = a["projection"] == b["projection"]
        same_readback = mine_read[i] == base_read[i]
        same_sum = numeric_equal(mine_sum[i]["raw"], base_sum[i]["raw"], base_sum[i]["sum_type"])
        declared_differs = a["declared"] != b["declared"]
        record.append({
            "serial": a["serial"],
            "step1_source_value_equal": same_source,
            "step2_projection_value_equal": same_projection,
            "step3_row_readback_equal": same_readback,
            "step3_level_values_equal": same_projection and same_readback,
            "step4_aggregate_sum_equal": same_sum,
            "declared_kind_differs": declared_differs,
            "source": a["source"], "projection": a["projection"], "readback": mine_read[i],
            "declared": a["declared"], "base_projection": b["projection"],
            "base_readback": base_read[i], "base_declared": b["declared"],
            "cell_sum": {"candidate": mine_sum[i]["sum_decimal"], "candidate_type": mine_sum[i]["sum_type"],
                         "baseline": base_sum[i]["sum_decimal"], "baseline_type": base_sum[i]["sum_type"]},
        })
    content_equal = mine_tables["cast_piece"]["content_sha256"] == base_tables["cast_piece"]["content_sha256"]
    schema_equal = mine_tables["cast_piece"]["schema_sha256"] == base_tables["cast_piece"]["schema_sha256"]
    comparison = {
        "candidate_bytes": {"candidate": receipt["candidate"],
                            "baseline": control_receipt["candidate"],
                            "equal": file_content_equal},
        "content_sha256": {"candidate": mine_tables["cast_piece"]["content_sha256"],
                           "baseline": base_tables["cast_piece"]["content_sha256"],
                           "equal": content_equal},
        "schema_sha256": {"candidate": mine_tables["cast_piece"]["schema_sha256"],
                          "baseline": base_tables["cast_piece"]["schema_sha256"],
                          "equal": schema_equal},
    }
    rows_same = all(r["step1_source_value_equal"] and r["step3_level_values_equal"] for r in record)
    aggregate_same = all(r["step4_aggregate_sum_equal"] for r in record)
    # 一条差异可能“在写入时产生、但行读回里看不见”。分开记录产生处和可观察处。
    findings = []
    if not all(r["step1_source_value_equal"] for r in record):
        findings.append({"difference": "源值读取", "enters": 1, "observable": 1})
    if not all(r["step2_projection_value_equal"] for r in record):
        findings.append({"difference": "逐行投影值（值或存储类）", "enters": 2, "observable": 3})
    if all(r["step3_level_values_equal"] for r in record) and not aggregate_same:
        findings.append({"difference": "按炉格的聚合求和（不是存储行值）", "enters": 3, "observable": 4})
    if all(r["declared_kind_differs"] for r in record) and not schema_equal:
        findings.append({"difference": "目标列声明类型（DDL，schema 指纹）", "enters": 3, "observable": 4})
    if not content_equal:
        findings.append({"difference": "整表行内容指纹", "enters": 3, "observable": 4})
    return {
        "rows": record,
        "step4_compare": comparison,
        "findings": findings,
        "first_different_stage": min(f["enters"] for f in findings) if findings else None,
        "first_observable_stage": min(f["observable"] for f in findings) if findings else None,
        "row_values_differ": not content_equal,
        "rows_identical_declaration_only": rows_same and not schema_equal,
    }


def differences(left, right):
    result = []
    before = {table["table"]: table for table in left["tables"]}
    after = {table["table"]: table for table in right["tables"]}
    for name in sorted(before.keys() | after.keys()):
        a, b = before.get(name), after.get(name)
        same = a is not None and b is not None
        result.append({
            "table": name,
            "compare_state": "changed" if a != b else "equal",
            "rows_equal": same and a["rows"] == b["rows"],
            "content_equal": same and a["content_sha256"] == b["content_sha256"],
            "schema_equal": same and a["schema_sha256"] == b["schema_sha256"],
            "content_sha256": {"left": None if a is None else a["content_sha256"],
                               "right": None if b is None else b["content_sha256"]},
            "schema_sha256": {"left": None if a is None else a["schema_sha256"],
                              "right": None if b is None else b["schema_sha256"]},
        })
    return result


def fresh(path):
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def churn(source):
    """Does the declaration difference change what future writes may store?

    The source table is non-STRICT: a BLOB column does not coerce a TEXT value,
    so a mixed-value column is legal in the source.  The target is STRICT, where
    a BLOB column rejects TEXT but an ANY column accepts any storage class.
    Uses a separate control database so the main evidence set stays untouched.
    """
    sql = SOURCE_SQL.replace(
        "INSERT INTO assay VALUES (401,1,'留痕'),(401,2,NULL),(403,1,'复测');",
        "INSERT INTO ingot VALUES (405,'s12',4,7,'7','opal','锈层');\n"
        "INSERT INTO assay VALUES (401,1,'留痕'),(401,2,NULL),(403,1,'复测');")
    with image_connection() as db:
        db.executescript(sql)
        data = db.serialize()
        types = [[r[0], r[1]] for r in db.execute("SELECT serial, typeof(coating) FROM ingot ORDER BY serial")]
    tmp = Path(tempfile.mkdtemp(prefix="tenon-churn-"))
    store = Store(Control(tmp / "control.sqlite"))
    origin = register(store, "混排涂层来源", data)
    result = {"source_column_typeof": {"coating": types}, "coating_kind": {}}
    for kind in ("BLOB", "ANY"):
        entry = blueprints.prepare(store, plan_for(origin["digest"], f"涂层 {kind}", "INTEGER", "keep", kind))
        run = rehearsal.execute(store, entry["id"])
        proof = run["receipt"]
        result["coating_kind"][kind] = {
            "status": proof["status"],
            "blocked": None if proof["error"] is None else {
                "code": proof["error"]["code"], "stage": proof["error"]["stage"],
                "column": proof["error"]["details"].get("column"),
                "source_key": proof["error"]["details"].get("source_key")},
        }
    return result


def invalidation(step_findings, widening):
    """Turn the evidence into an explicit keep/discard ruling, not prose.

    A seal is valid only while all three hold:
      (a) the evidence a consumer computes still matches (aggregate, not just
          per-row tags);
      (b) the declaration difference was reviewed, not presumed cosmetic;
      (c) no widening of accepted storage classes was introduced silently.

    Two verdicts, not one: "invalid" (revoke now) and "unresolved" (cannot
    hand off until the stated check is recorded).  A passing rehearsal is
    necessary but never sufficient.
    """
    a_rows = step_findings["a_cast_real_vs_control"]
    b_rows = step_findings["b_any_type_vs_control"]
    a_aggregate_differs = any(not r["step4_aggregate_sum_equal"] for r in a_rows["rows"])
    b_declaration_only = b_rows["rows_identical_declaration_only"]
    widening_blocked = widening["coating_kind"]["BLOB"]["status"] == "blocked"
    widening_passed = widening["coating_kind"]["ANY"]["status"] == "passed"
    verdicts = {
        "a_cast_real": {
            # 硬作废：聚合与源事实不同，且没有任何记录表明实数语义被接受。
            "verdict": "invalid" if a_aggregate_differs else "valid",
            "revoke_without_further_evidence": a_aggregate_differs,
            "reasons": [r["difference"] for r in a_rows["findings"]],
            "reason_text": (
                "逐行可精确表示并不等于聚合精确：REAL 累加器把 9007199254740995 舍入到 "
                "9007199254740996.0，而每行指纹、读回校验和完整性检查全部通过。"
                "只要消费方按炉格求和，这份封存就必须作废；只在计划改回整数，"
                "或另有书面记录接受实数语义并更新消费方与验收阈值时，才可重建。"
                if a_aggregate_differs else "聚合与行值一致，无需仅因类型转换作废。"),
        },
        "b_any_type": {
            # 软作废：内容相同、声明不同。未核对放宽前不可交接；核对后按“接受”保留。
            "verdict": "unresolved" if (b_declaration_only and widening_blocked and widening_passed) else "valid",
            "revoke_without_further_evidence": False,
            "required_check": ("核对 BLOB→ANY 的存储类放宽：源表已存在 TEXT 值落入涂层列；"
                               "BLOB 目标会以 storage_class 阻塞，ANY 目标会接受。"
                               "记录该放宽是否被接受，再决定保留或作废。"),
            "reasons": [r["difference"] for r in b_rows["findings"]],
            "reason_text": (
                "行值、行数与内容指纹都和对照相同，差异只在声明类型与 schema 指纹。"
                "这不是纯粹的显示噪音：声明类型决定未来写入接受什么存储类。"
                "在核对并记录该放宽之前，封存不得交接；核对接受后，它按同一内容保留。"
                if b_declaration_only else "未观察到仅声明的差异。"),
        },
        "control": {"verdict": "valid", "reasons": [], "reason_text": "对照基线。"},
    }
    return {
        "accepted_basis": "行值 + 聚合 + 声明类型 + 存储类放宽",
        "widening_observed": {"blob_rejects_text": widening_blocked, "any_accepts_text": widening_passed},
        "verdicts": verdicts,
        "principle": (
            "作废与否不是看两份凭证是否都 passed，而是看封存是否仍能证明消费者会看到的每一层事实："
            "行值、聚合、声明类型、未来写入的接受范围。差异第一次进入的层（源读取/投影/写入读回/对照）"
            "决定作废的理由和需要补的证据，而不是作废门槛。"
        ),
    }


def run(store, blueprint, export):
    entry = blueprints.prepare(store, blueprint)
    result = rehearsal.execute(store, entry["id"])
    if result["receipt"]["status"] != "passed":
        raise RuntimeError(result["receipt"]["error"])
    sealed = imprints.seal(store, result["id"])
    (export / f"plan-{entry['id']}.json").write_text(pretty(entry["plan"]), encoding="utf-8")
    (export / f"candidate-{entry['id']}.sqlite").write_bytes(store.image(result["receipt"]["candidate"]))
    (export / "source.sqlite").write_bytes(store.image(entry["plan"]["source"]))
    return {"blueprint": entry, "rehearsal": result, "imprint": sealed}


def build(store, export, origin, runs):
    receipts_by = {key: item["rehearsal"]["receipt"] for key, item in runs.items()}
    plans_by = {key: item["blueprint"]["plan"] for key, item in runs.items()}
    source_image = store.image(origin["digest"])
    control_image = store.image(receipts_by["control"]["candidate"])
    control_sum = candidate_groups(control_image, "mass_mg")
    step_findings = {
        "a_cast_real_vs_control": steps(
            source_image, store.image(receipts_by["a_cast_real"]["candidate"]), plans_by["a_cast_real"],
            control_image, plans_by["control"], receipts_by["control"], receipts_by["a_cast_real"]),
        "b_any_type_vs_control": steps(
            source_image, store.image(receipts_by["b_any_type"]["candidate"]), plans_by["b_any_type"],
            control_image, plans_by["control"], receipts_by["control"], receipts_by["b_any_type"]),
    }
    widening = churn(origin["digest"])
    report = {
        "source": origin["digest"],
        "source_rows": origin["catalog"]["total_rows"],
        "control_database": str(store.control.path),
        "candidates": {
            key: {"blueprint": item["blueprint"]["id"], "rehearsal": item["rehearsal"]["id"],
                  "imprint": item["imprint"]["id"],
                  "plan_sha256": item["rehearsal"]["receipt"]["plan_sha256"],
                  "candidate": item["rehearsal"]["receipt"]["candidate"],
                  "tables": [{"table": t["table"], "rows": t["rows"],
                              "content_sha256": t["content_sha256"],
                              "schema_sha256": t["schema_sha256"]}
                             for t in item["rehearsal"]["receipt"]["tables"]]}
            for key, item in runs.items()},
        "compare": {
            "a_cast_real_vs_control": differences(receipts_by["control"], receipts_by["a_cast_real"]),
            "b_any_type_vs_control": differences(receipts_by["control"], receipts_by["b_any_type"]),
            "b_any_type_vs_a_cast_real": differences(receipts_by["a_cast_real"], receipts_by["b_any_type"]),
        },
        "steps": step_findings,
        "aggregate": {
            "source_groups": source_groups(source_image),
            "control_groups": control_sum,
            "a_cast_real_groups": candidate_groups(store.image(receipts_by["a_cast_real"]["candidate"]), "mass_mg"),
            "b_any_type_groups": candidate_groups(store.image(receipts_by["b_any_type"]["candidate"]), "mass_mg"),
        },
        "widening": widening,
        "invalidation": invalidation(step_findings, widening),
    }
    (export / "report.json").write_text(pretty(report), encoding="utf-8")
    (export / "queries.sql").write_text(QUERIES.format(control=store.control.path),
                                        encoding="utf-8")
    (export / "README.txt").write_text(QUERY_HELP.format(control=store.control.path, export=export),
                                       encoding="utf-8")
    return report


QUERIES = """-- 控制库：{control}
-- 全部命令只读；image.bytes 之外不写任何状态。

-- 1. 已保存的方案：来源摘要、目标表、转换与投影
SELECT id, json_extract(plan,'$.title') AS title, source,
       json_extract(plan,'$.targets[1].columns[3].kind') AS mass_kind,
       json_extract(plan,'$.targets[1].columns[3].\"from\".cast') AS mass_cast,
       json_extract(plan,'$.targets[1].columns[5].kind') AS coating_kind
FROM blueprint ORDER BY id;

-- 2. 凭证：通过与否、候选摘要、每表行数与内容/结构指纹
SELECT id, blueprint, candidate,
       json_extract(receipt,'$.status') AS status,
       json_extract(receipt,'$.plan_sha256') AS plan_sha256
FROM rehearsal ORDER BY id;
SELECT r.id AS rehearsal, t.value ->> '$.table' AS target,
       t.value ->> '$.rows' AS rows,
       t.value ->> '$.content_sha256' AS content_sha256,
       t.value ->> '$.schema_sha256' AS schema_sha256
FROM rehearsal r, json_each(r.receipt,'$.tables') t
ORDER BY r.id, target;

-- 3. 封存绑定：凭证、候选与证书
SELECT id, rehearsal, checksum,
       json_extract(certificate,'$.certificate_sha256') AS certificate_sha256
FROM imprint ORDER BY id;

-- 4. 两个候选对照候选 B：cast_piece 行内容相同、schema 不同（唯一差异所在）
SELECT a.id AS left_rehearsal, b.id AS right_rehearsal,
       json_extract(a.receipt,'$.tables[1].content_sha256') = json_extract(b.receipt,'$.tables[1].content_sha256') AS same_content,
       json_extract(a.receipt,'$.tables[1].schema_sha256')  = json_extract(b.receipt,'$.tables[1].schema_sha256')  AS same_schema,
       a.candidate = b.candidate AS same_bytes
FROM rehearsal a, rehearsal b WHERE a.id = 1 AND b.id = 3;

-- 5. 候选 A 对照对照方案：行内容已经不同（值存储类参与指纹）
SELECT json_extract(a.receipt,'$.tables[1].content_sha256') = json_extract(b.receipt,'$.tables[1].content_sha256') AS same_content,
       a.candidate = b.candidate AS same_bytes
FROM rehearsal a, rehearsal b WHERE a.id = 2 AND b.id = 1;

SELECT sqlite_version();
"""

QUERY_HELP = """\
queries.sql 的读取方式（两种都可，结果相同）：
  sqlite3 -readonly {control} < {export}/queries.sql
  python3 -c "import sqlite3;c=sqlite3.connect('file:{control}?mode=ro',uri=True);\\
print(c.executescript(open('{export}/queries.sql').read()))"
若本机没有 sqlite3 命令，用第二条；本仓库只依赖 Python 标准库。
"""


def verify(state, export):
    """Re-derive every stored claim from the control database alone."""
    db = sqlite3.connect(f"file:{state}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    plans = {row["id"]: json.loads(row["plan"]) for row in db.execute("SELECT id, plan FROM blueprint")}
    rehearsals = {row["id"]: json.loads(row["receipt"]) for row in db.execute("SELECT id, receipt FROM rehearsal")}
    images = {row["digest"]: bytes(row["bytes"]) for row in db.execute("SELECT digest, bytes FROM image")}
    imprint_ids = [row["id"] for row in db.execute("SELECT id FROM imprint ORDER BY id")]
    problems = []
    for identity, data in images.items():
        if digest(data) != identity:
            problems.append({"image": identity, "problem": "stored bytes do not hash to digest"})
    for row in db.execute("SELECT id, blueprint, candidate, receipt FROM rehearsal"):
        rehearsal_id, proof = row["id"], json.loads(row["receipt"])
        if row["candidate"] != proof["candidate"]:
            problems.append({"rehearsal": rehearsal_id, "problem": "candidate column vs receipt"})
        if digest(encode(plans[row["blueprint"]]).encode()) != proof["plan_sha256"]:
            problems.append({"rehearsal": rehearsal_id, "problem": "plan digest"})
        image = images.get(row["candidate"])
        if image is None:
            problems.append({"rehearsal": rehearsal_id, "problem": "candidate image missing"})
            continue
        with image_connection(image) as candidate_db:
            for table in plans[row["blueprint"]]["targets"]:
                actual = readback(candidate_db, table)
                claimed = next((t for t in proof["tables"] if t["table"] == table["name"]), None)
                if claimed is None or actual != {k: claimed[k] for k in ("rows", "content_sha256")}:
                    problems.append({"rehearsal": rehearsal_id, "table": table["name"],
                                     "problem": "readback fingerprint"})
                if schema_digest(table) != (claimed or {}).get("schema_sha256"):
                    problems.append({"rehearsal": rehearsal_id, "table": table["name"],
                                     "problem": "schema digest"})
    for row in db.execute("SELECT id, rehearsal, checksum, certificate FROM imprint"):
        certificate = json.loads(row["certificate"])
        if row["checksum"] != certificate["candidate"] or row["checksum"] != rehearsals[row["rehearsal"]]["candidate"]:
            problems.append({"imprint": row["id"], "problem": "candidate binding"})
        basis = {k: v for k, v in certificate.items() if k != "certificate_sha256"}
        if digest(encode(basis).encode()) != certificate["certificate_sha256"]:
            problems.append({"imprint": row["id"], "problem": "certificate digest"})
    exported = sorted(path.name for path in export.glob("candidate-*.sqlite")) if export else []
    for name in exported:
        number = int(name.removeprefix("candidate-").removesuffix(".sqlite"))
        if digest((export / name).read_bytes()) != rehearsals[number]["candidate"]:
            problems.append({"export": name, "problem": "exported bytes do not match receipt"})
    return {"checked_rehearsals": sorted(rehearsals), "checked_images": len(images),
            "checked_imprints": imprint_ids, "exported_candidates": exported,
            "problems": problems}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("--state", required=True, type=Path, help="控制库绝对路径")
    parser.add_argument("--export", type=Path, help="计划 JSON、候选文件与查询的导出目录")
    parser.add_argument("--force", action="store_true", help="重建时删除已有控制库")
    args = parser.parse_args()
    if args.action == "verify":
        print(pretty(verify(args.state, args.export)))
        return
    export = args.export or args.state.with_suffix("")
    if args.state.exists():
        if not args.force:
            raise SystemExit(f"{args.state} 已存在；使用 --force 重建。")
        fresh(args.state)
    export.mkdir(parents=True, exist_ok=True)
    store = Store(Control(args.state))
    origin = register(store, "案例来源：炉位、锭样、化验", source_bytes())
    runs = {key: run(store, plan_for(origin["digest"], **shape), export) for key, shape in PLANS.items()}
    report = build(store, export, origin, runs)
    summary = {"source": report["source"], "export": str(export),
               "candidates": {key: {"blueprint": v["blueprint"], "rehearsal": v["rehearsal"],
                                    "imprint": v["imprint"], "candidate": v["candidate"]}
                              for key, v in report["candidates"].items()},
               "stages": {key: {"first_different_stage": v["first_different_stage"],
                                "first_observable_stage": v["first_observable_stage"],
                                "findings": v["findings"]}
                          for key, v in report["steps"].items()}}
    print(pretty(summary))


if __name__ == "__main__":
    sys.exit(main())
