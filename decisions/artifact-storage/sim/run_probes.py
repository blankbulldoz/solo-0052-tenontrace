# -*- coding: utf-8 -*-
"""补充探针：结构性回收保护 + 规模增长下的膨胀/备份成本。

输出 evidence/probes.json：
  guard_probe   正常回收路径对“仍被回退链引用的镜像”的拦截行为
  growth_probe  同一份候选反复演练（产生 N 份镜像）后，
                控制库体积、库外制品体积、备份体积的变化
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[2]
for p in (str(WORKSPACE), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

from lab import (  # noqa: E402
    ExternalBackend, Fault, InDBBackend, build_real_candidate,
    drive_external, drive_indb,
)
from tenontrace.wire import digest  # noqa: E402

EVIDENCE = HERE.parent / "evidence"


def guard_probe(source_bytes, plan, cand_bytes, cand_digest):
    out = {}
    for label, cls in (("A_in_db_blob", InDBBackend), ("B_external_artifact_store", ExternalBackend)):
        root = Path(tempfile.mkdtemp(prefix=f"tenon-guard-{label}-"))
        backend = cls(root, Fault())
        if label == "A_in_db_blob":
            pr = drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
            # 正常路径：不关闭外键，直接尝试删除仍被 lane/lane_event 引用的来源镜像
            db = sqlite3.connect(backend.control.path)
            db.execute("PRAGMA foreign_keys=ON")
            try:
                db.execute("DELETE FROM image WHERE digest=?", (pr.source_digest,))
                db.commit()
                result = "deleted_UNPROTECTED"
            except sqlite3.IntegrityError as exc:
                result = f"blocked_by_foreign_key: {type(exc).__name__}"
            finally:
                db.close()
            # 再验证安全 GC（只删无引用行）同样零回收
            gc_removed = backend.gc()
            out[label] = {"normal_delete_result": result, "safe_gc_removed": gc_removed,
                          "origin_still_resolves": _resolves(backend, pr.source_digest)}
        else:
            pr = drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
            # 外部目录没有跨系统外键；唯一防线是 GC 实现里的引用集合检查
            gc_removed = backend.gc()
            out[label] = {"normal_delete_result": "no_database_foreign_key_on_filesystem",
                          "safe_gc_removed": gc_removed,
                          "origin_still_resolves": _resolves(backend, pr.source_digest),
                          "protection_mechanism": "application_side_reference_set_check_only"}
        shutil.rmtree(root)
    return out


def _resolves(backend, identity):
    try:
        return digest(backend.image(identity)) == identity
    except Exception:
        return False


def growth_probe(source_bytes, plan, cand_bytes, cand_digest, rounds=12):
    """rounds 轮：每轮把候选当作一次新演练的制品写入（内容寻址去重 vs 库内重复 BLOB）。

    为了让两后端承受等量字节写入，每轮对候选做一个确定性微调（末尾追加序号页），
    产生 rounds 个不同 digest 的镜像——等价于 rounds 次不同计划的演练产物。
    """
    variants = []
    for i in range(rounds):
        payload = cand_bytes + b"\x00" * 4096 + i.to_bytes(4, "big")
        variants.append((payload, digest(payload)))

    out = {}
    for label, cls in (("A_in_db_blob", InDBBackend), ("B_external_artifact_store", ExternalBackend)):
        root = Path(tempfile.mkdtemp(prefix=f"tenon-growth-{label}-"))
        backend = cls(root, Fault())
        if label == "A_in_db_blob":
            drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
            # 之后每轮：在同一事务里 INSERT image + rehearsal 行（复刻 add_rehearsal）
            for i, (payload, dg) in enumerate(variants, start=1):
                with backend.control.connection(write=True) as db:
                    db.execute("INSERT OR IGNORE INTO image VALUES (?,?)", (dg, payload))
                    db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                               (1, dg, json.dumps({"candidate": dg, "status": "passed"})))
        else:
            drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
            for i, (payload, dg) in enumerate(variants, start=1):
                backend.write_blob(dg, payload)
                with backend._connect() as db:
                    db.execute("INSERT OR IGNORE INTO artifact_ref(digest,size) VALUES (?,?)",
                               (dg, len(payload)))
                    db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                               (1, dg, json.dumps({"candidate": dg, "status": "passed"})))

        total_image_bytes = sum(len(p) for p, _ in variants) + len(source_bytes) + len(cand_bytes)
        bdir = root / "backups"
        control_backup = backend.backup_control(bdir / "control.sqlite")
        entry = {
            "rounds": rounds,
            "distinct_images": rounds + 2,
            "logical_image_bytes": total_image_bytes,
            "control_db_bytes_on_disk": backend.db_size(),
            "sidecar_artifact_bytes": backend.blob_bytes_on_side(),
            "control_backup_bytes": control_backup,
        }
        if label == "B_external_artifact_store":
            art_backup = backend.backup_artifacts(bdir / "artifacts")
            entry["artifact_backup_bytes"] = art_backup
            entry["backup_pair_total_bytes"] = control_backup + art_backup
        else:
            entry["artifact_backup_bytes"] = 0
            entry["backup_pair_total_bytes"] = control_backup
        out[label] = entry
        shutil.rmtree(root)
    return out


def main():
    source_bytes, plan, cand_bytes, cand_digest = build_real_candidate()
    result = {
        "candidate_sha256": cand_digest,
        "candidate_bytes": len(cand_bytes),
        "guard_probe": guard_probe(source_bytes, plan, cand_bytes, cand_digest),
        "growth_probe": growth_probe(source_bytes, plan, cand_bytes, cand_digest),
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    with open(EVIDENCE / "probes.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
