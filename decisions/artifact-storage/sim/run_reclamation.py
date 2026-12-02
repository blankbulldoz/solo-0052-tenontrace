# -*- coding: utf-8 -*-
"""回收成本探针：孤儿对象清理与磁盘空间归还。

场景：演练产生 8 份镜像，其中 6 份成为孤儿（无任何元数据引用）。
对比两后端：GC 本身的动作、GC 后磁盘体积、A 方案归还空间所需的 VACUUM。
输出 evidence/reclamation.json。
"""
from __future__ import annotations

import json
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

EVIDENCE = HERE.parent / "evidence"
ORPHANS = 6


def make_variants(cand_bytes, n):
    out = []
    for i in range(n):
        payload = cand_bytes + b"\x00" * 4096 + (100 + i).to_bytes(4, "big")
        from tenontrace.wire import digest
        out.append((payload, digest(payload)))
    return out


def main():
    source_bytes, plan, cand_bytes, cand_digest = build_real_candidate()
    variants = make_variants(cand_bytes, ORPHANS + 2)
    keep = variants[:2]      # 这两份登记到 rehearsal/imprint，被引用
    orphans = variants[2:]   # 这 6 份只写制品，不登记业务引用 -> 孤儿
    result = {}

    # ---- 后端 A：库内 BLOB ----
    root = Path(tempfile.mkdtemp(prefix="tenon-reclaim-A-"))
    backend = InDBBackend(root, Fault())
    drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
    with backend.control.connection(write=True) as db:
        for payload, dg in keep:
            db.execute("INSERT INTO image VALUES (?,?)", (dg, payload))
            db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                       (1, dg, json.dumps({"candidate": dg})))
        for payload, dg in orphans:
            db.execute("INSERT INTO image VALUES (?,?)", (dg, payload))  # 无业务引用
    size_before = backend.db_size()
    gc_removed = backend.gc()
    size_after_gc = backend.db_size()       # SQLite DELETE 不自动缩小文件
    db = sqlite3.connect(backend.control.path)
    pages_before = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute("VACUUM")
    pages_after = db.execute("PRAGMA page_count").fetchone()[0]
    db.close()
    size_after_vacuum = backend.db_size()
    result["A_in_db_blob"] = {
        "orphan_count": ORPHANS,
        "gc_action": "DELETE rows inside write transaction (needs full-table scan + FK checks)",
        "gc_removed": gc_removed,
        "db_bytes_before_gc": size_before,
        "db_bytes_after_gc_delete": size_after_gc,
        "space_returned_by_delete": size_before - size_after_gc,
        "vacuum_required_to_return_space": True,
        "page_count_before_vacuum": pages_before,
        "page_count_after_vacuum": pages_after,
        "db_bytes_after_vacuum": size_after_vacuum,
        "vacuum_rewrites_whole_database": True,
    }

    # ---- 后端 B：库外制品 ----
    root = Path(tempfile.mkdtemp(prefix="tenon-reclaim-B-"))
    backend = ExternalBackend(root, Fault())
    drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
    for payload, dg in keep:
        backend.write_blob(dg, payload)
        with backend._connect() as db:
            db.execute("INSERT OR IGNORE INTO artifact_ref(digest,size) VALUES (?,?)", (dg, len(payload)))
            db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                       (1, dg, json.dumps({"candidate": dg})))
    for payload, dg in orphans:
        backend.write_blob(dg, payload)  # 只落盘，artifact_ref 也不登记 -> 纯孤儿文件
    size_before = backend.blob_bytes_on_side()
    db_before = backend.db_size()
    gc_removed = backend.gc()
    size_after = backend.blob_bytes_on_side()
    db_after = backend.db_size()
    result["B_external_artifact_store"] = {
        "orphan_count": ORPHANS,
        "gc_action": "unlink content-addressed object files (no database rewrite)",
        "gc_removed": gc_removed,
        "artifact_bytes_before_gc": size_before,
        "artifact_bytes_after_gc": size_after,
        "space_returned_immediately": size_before - size_after,
        "control_db_bytes_before": db_before,
        "control_db_bytes_after": db_after,
        "vacuum_required_to_return_space": False,
    }

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    with open(EVIDENCE / "reclamation.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
