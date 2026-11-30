"""双厂合并的候选重建、跨厂引用解析与封存门禁。

每个来源角色（alpha/beta）的每个绑定源表按顺序读入目标表；炉格目标带
(mill,cell,slot) 复合主键，因此两个厂都拥有炉格 (A,1) 时以不同 mill 共存。
铸件引用分三类：
  local  —— ref_mill 等于铸件本厂，直接在合并炉格里解析；
  cross  —— ref_mill 指向另一厂，必须在另一厂炉格中找到真实存根；
  legacy —— ref_mill 为空，无法自动判定，进入裁决清单。
"""
import sqlite3
from contextlib import ExitStack

from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import RowEvidence, readback, schema_digest
from .integrity import verify_integrity
from .projection import projected
from .rows import read_rows
from .wire import digest, encode, scalar

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
MISSING_STUB = "missing_stub"


def _role_for_cartridge(plan, checksum):
    for entry in plan["sources"]:
        if entry["cartridge"] == checksum:
            return entry["role"]
    raise DomainError("merge_source", "来源角色缺失。", digest=checksum)


def _origin_columns(store, checksum, table_name):
    cartridge = store.cartridge(checksum)
    fact = next(item for item in cartridge["catalog"]["tables"] if item["name"] == table_name)
    return [c["name"] for c in fact["columns"]], fact["primary_key"]


def _quoted(names):
    return ", ".join('"' + n + '"' for n in names)


def build_candidate(store, plan, *, adjudication=None):
    """重建合并候选。adjudication 为旧引用裁决：{piece_id: mill}。

    返回 (data, report)；若无法封存（缺存根或未裁决旧引用），
    report["sealable"] 为 False 且 data 为 None。
    """
    adjudication = adjudication or {}
    evidence = []
    stage = "open"
    with ExitStack() as stack:
        handles = {}
        for entry in plan["sources"]:
            conn = stack.enter_context(image_connection(store.image(entry["cartridge"])))
            handles[entry["role"]] = {
                "connection": conn, "digest": entry["cartridge"], "title": entry["title"],
            }
        with image_connection() as target:
            target.execute("BEGIN")
            for table in plan["targets"]:
                stage = "schema"
                create_table(target, table)
            stage = "copy"
            expected = _copy_targets(store, plan, handles, target, evidence)
            stage = "resolve"
            reference_report, sealable = _resolve_references(plan, target, adjudication)
            if not sealable:
                target.execute("ROLLBACK")
                return None, {"sealable": False, "stage": stage,
                              "references": reference_report, "evidence": evidence}
            stage = "index"
            for table in plan["targets"]:
                try:
                    create_indexes(target, table)
                except sqlite3.IntegrityError as exc:
                    raise DomainError("target_unique", "目标唯一索引冲突。",
                                      details={"table": table["name"], "sqlite": str(exc)}) from exc
            stage = "integrity"
            verify_integrity(target)
            target.execute("COMMIT")
            data = target.serialize()
    stage = "readback"
    with image_connection(data) as verified:
        readback_evidence = []
        for table in plan["targets"]:
            name = table["name"]
            actual = readback(verified, table)
            require(actual == expected[name], "readback", "重读数据与预期投影不符。", table=name)
            readback_evidence.append({"table": name, **actual, "schema_sha256": schema_digest(table)})
    report = {
        "sealable": True,
        "stage": stage,
        "references": reference_report,
        "evidence": readback_evidence,
        "source_identities": [
            {"role": entry["role"], "cartridge": entry["cartridge"], "title": entry["title"]}
            for entry in plan["sources"]
        ],
    }
    return data, report


def _copy_targets(store, plan, handles, target, evidence):
    expected = {}
    for table in plan["targets"]:
        table_evidence = RowEvidence()
        target_columns = [f["name"] for f in table["columns"]]
        insert = (f'INSERT INTO "{table["name"]}" ({_quoted(target_columns)}) '
                  f'VALUES ({",".join("?" for _ in target_columns)})')
        for binding in table["sources"]:
            role = _role_for_cartridge(plan, binding["cartridge"])
            source = handles[role]["connection"]
            columns, primary_key = _origin_columns(store, binding["cartridge"], binding["table"])
            key_positions = [columns.index(key) for key in primary_key]
            for row in read_rows(source, binding["table"], columns, primary_key):
                values = dict(zip(columns, row))
                product = [projected(field, values, key=field["name"] in table["key"])
                           for field in table["columns"]]
                try:
                    target.execute(insert, product)
                except sqlite3.IntegrityError as exc:
                    raise DomainError(
                        "target_key", "合并目标主键冲突（重名目标）。",
                        details={"target": table["name"], "source": binding["table"], "role": role,
                                 "source_key": [scalar(row[i]) for i in key_positions],
                                 "sqlite": str(exc)}) from exc
                table_evidence.add(product)
        expected[table["name"]] = table_evidence.result()
        evidence.append({"table": table["name"], **expected[table["name"]]})
    return expected


def _resolve_references(plan, target, adjudication):
    report = []
    sealable = True
    for ref in plan["references"]:
        remote_cols = ref["references"]
        piece_table, heat_table = ref["table"], ref["target"]
        rows = target.execute(
            f'SELECT piece_id, mill, cell, slot, ref_mill, mark FROM "{piece_table}" ORDER BY piece_id'
        ).fetchall()
        for piece_id, mill, cell, slot, ref_mill, mark in rows:
            entry = {"piece_id": piece_id, "owner_mill": mill, "cell": cell, "slot": slot,
                     "ref_mill": ref_mill, "mark": mark, "table": piece_table}
            if mark == "local":
                entry.update(status=RESOLVED, scope="local",
                             bound=_lookup_heat(target, heat_table, remote_cols, (mill, cell, slot)),
                             source_role=mill)
            elif mark == "cross":
                require(ref_mill is not None, "reference_shape", "跨厂引用缺少 ref_mill。", piece_id=piece_id)
                bound = _lookup_heat(target, heat_table, remote_cols, (ref_mill, cell, slot))
                if bound is None:
                    entry.update(status=MISSING_STUB, scope="cross", bound=None, source_role=ref_mill)
                    sealable = False
                else:
                    entry.update(status=RESOLVED, scope="cross", bound=bound, source_role=ref_mill)
            elif mark == "legacy":
                decided = adjudication.get(piece_id)
                if decided is None:
                    entry.update(status=AMBIGUOUS, scope="legacy", bound=None,
                                 candidates=_heat_cells(target, heat_table, cell, slot))
                    sealable = False
                else:
                    bound = _lookup_heat(target, heat_table, remote_cols, (decided, cell, slot))
                    require(bound is not None, "adjudication", "裁决指向不存在的炉格。",
                            piece_id=piece_id, mill=decided)
                    entry.update(status=RESOLVED, scope="legacy", bound=bound,
                                 source_role=decided, decided_mill=decided)
            else:
                raise DomainError("reference_mark", "未知的引用标记。", mark=mark)
            report.append(entry)
    return report, sealable


def _lookup_heat(target, heat_table, remote_cols, key):
    select = (f'SELECT {_quoted(remote_cols)} FROM "{heat_table}" WHERE '
              + " AND ".join(f'"{c}"=?' for c in remote_cols))
    row = target.execute(select, key).fetchone()
    return None if row is None else list(row)


def _heat_cells(target, heat_table, cell, slot):
    rows = target.execute(
        "SELECT mill, cell, slot FROM " + f'"{heat_table}" WHERE cell=? AND slot=? ORDER BY mill',
        (cell, slot)).fetchall()
    return [list(row) for row in rows]


def merge_receipt(plan, report, *, image=None, error=None):
    return {
        "kind": "dual_mill_merge",
        "sources": [{"role": s["role"], "cartridge": s["cartridge"]} for s in plan["sources"]],
        "plan_sha256": digest(encode(plan).encode()),
        "tables": report.get("evidence", []),
        "references": report.get("references", []),
        "source_identities": report.get("source_identities", []),
        "status": "blocked" if (error is not None or not report.get("sealable", False)) else "passed",
        "error": error,
        "candidate": None if image is None else digest(image),
    }
