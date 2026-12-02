# -*- coding: utf-8 -*-
"""驱动两个故障现场并产出可检查证据。

证据目录 decisions/artifact-storage/evidence/ 下生成：
  timeline-<后端>-<现场>.jsonl   每一步的时间戳、动作与可检查本地状态
  summary.json                  两个后端 × 两个现场的汇总指标
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[2]
for p in (str(WORKSPACE), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

from lab import (  # noqa: E402
    CRASH_AFTER_BLOB_WRITE, GC_WHILE_ROLLBACKABLE, ExternalBackend, Fault,
    InDBBackend, InjectedCrash, build_real_candidate, can_resolve, drive_external,
    drive_indb, lane_state,
)
from tenontrace.wire import digest  # noqa: E402

EVIDENCE = HERE.parent / "evidence"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class Timeline:
    def __init__(self, path: Path):
        self.path = path
        self.fh = open(path, "w", encoding="utf-8")
        self.t0 = time.perf_counter()

    def event(self, action: str, **state):
        rec = {"wall_utc": now(), "elapsed_ms": round((time.perf_counter() - self.t0) * 1000, 3),
               "action": action, **state}
        self.fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        self.fh.flush()
        return rec

    def close(self):
        self.fh.close()


def snapshot(backend) -> dict:
    """可检查的本地状态：指针、库内/库外对象、控制库与制品目录体积。"""
    refs = sorted(backend.referenced())
    blobs = sorted(backend.iter_blobs())
    return {
        "db_digests": refs,
        "stored_blobs": blobs,
        "stored_count": len(blobs),
        "orphan_blobs": sorted(set(blobs) - set(refs)),
        "control_db_bytes": backend.db_size(),
        "sidecar_artifact_bytes": backend.blob_bytes_on_side(),
    }


def scenario_one_crash_after_blob(backend, source_bytes, plan, cand_bytes, cand_digest, tl):
    """现场一：制品已写但元数据还没提交。"""
    tl.event("scenario_start", point=CRASH_AFTER_BLOB_WRITE, **snapshot(backend))
    backend.fault.arm(CRASH_AFTER_BLOB_WRITE)
    crash = None
    t_start = time.perf_counter()
    try:
        if isinstance(backend, InDBBackend):
            drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
        else:
            drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
    except InjectedCrash as exc:
        crash = str(exc)
    crash_elapsed = round((time.perf_counter() - t_start) * 1000, 3)
    tl.event("crash_observed", crash=crash, crash_elapsed_ms=crash_elapsed, **snapshot(backend))

    post = snapshot(backend)
    blob_present = cand_digest in post["stored_blobs"]
    # 元数据里是否已能查到候选指针（rehearsal/imprint/lane 都应查不到该候选）
    pointer_present = cand_digest in post["db_digests"]
    tl.event("post_crash_inspection", candidate_blob_present=blob_present,
             candidate_pointer_committed=pointer_present,
             dangling_pointer=(pointer_present and not blob_present),
             orphan_artifact=(blob_present and not pointer_present))

    # ---- 恢复路径：重启进程后重放（新连接，模拟服务重启）----
    rec_t0 = time.perf_counter()
    if isinstance(backend, InDBBackend):
        # A：事务已整体回滚，重放整条流水线；INSERT OR IGNORE 天然幂等。
        drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
        recovery_mode = "replay_full_pipeline_tx_atomic"
    else:
        # B：制品已在库外且内容寻址，重放时 write_blob 命中既有对象直接返回；只补元数据事务。
        drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
        recovery_mode = "replay_metadata_only_blob_dedup_hit"
    recovery_ms = round((time.perf_counter() - rec_t0) * 1000, 3)
    post_rec = snapshot(backend)
    ls = lane_state(backend)
    tl.event("recovery_complete", recovery_mode=recovery_mode, recovery_ms=recovery_ms,
             active=ls["lane"]["active"], generation=ls["lane"]["generation"],
             candidate_resolves=can_resolve(backend, cand_digest), **post_rec)
    return {
        "crash_elapsed_ms": crash_elapsed,
        "candidate_blob_present_after_crash": blob_present,
        "candidate_pointer_committed_after_crash": pointer_present,
        "dangling_pointer": pointer_present and not blob_present,
        "orphan_artifact": blob_present and not pointer_present,
        "recovery_mode": recovery_mode,
        "recovery_ms": recovery_ms,
        "post_recovery_generation": ls["lane"]["generation"],
        "post_recovery_active": ls["lane"]["active"],
        "post_recovery_orphans": post_rec["orphan_blobs"],
    }


def scenario_two_gc_vs_rollback(backend, source_bytes, plan, cand_bytes, cand_digest, tl):
    """现场二：旧候选（回退目标）仍可回退却被清理。"""
    tl.event("scenario_start", point=GC_WHILE_ROLLBACKABLE, **snapshot(backend))
    if isinstance(backend, InDBBackend):
        pr = drive_indb(backend, source_bytes, plan, cand_bytes, cand_digest)
    else:
        pr = drive_external(backend, source_bytes, plan, cand_bytes, cand_digest)
    source_digest = pr.source_digest
    tl.event("sealed_and_activated", generation=1, active=cand_digest,
             rollback_target=source_digest, **snapshot(backend))

    # 下载当前镜像与来源镜像，验证指针在清理前都能解析到同一字节
    ok_current = digest(backend.image(cand_digest)) == cand_digest
    ok_origin = digest(backend.image(source_digest)) == source_digest
    tl.event("download_check_before_gc", current_resolves=ok_current, origin_resolves=ok_origin)

    # 回退链引用事实：lane_event.before 与 lane.origin 都指向来源镜像
    ls_before = lane_state(backend)
    referenced = backend.referenced()
    rollback_target_still_referenced = source_digest in referenced
    tl.event("rollback_chain_reference", rollback_target=source_digest,
             still_referenced_by_metadata=rollback_target_still_referenced,
             events=ls_before["events"])

    # 安全 GC：正确实现下不应回收任何被引用对象
    safe_removed = backend.gc()
    tl.event("safe_gc_run", removed=safe_removed,
             rollback_target_resolves=can_resolve(backend, source_digest), **snapshot(backend))

    # 恢复窗口评估的前提：在错误回收之前就已存在的常规备份
    bdir = backend.root / "backups"
    if isinstance(backend, InDBBackend):
        pre_backup_bytes = backend.backup_control(bdir / "control.sqlite")
    else:
        pre_backup_bytes = backend.backup_artifacts(bdir / "artifacts")
    tl.event("backup_captured_before_fault", backup_bytes=pre_backup_bytes)

    # 注入错误回收：把仍被回退链引用的旧镜像强行清掉
    t_gc = time.perf_counter()
    backend.force_delete_blob(source_digest)
    gc_ms = round((time.perf_counter() - t_gc) * 1000, 3)
    tl.event("unsafe_gc_injected", removed_digest=source_digest, gc_ms=gc_ms,
             rollback_target_resolves=can_resolve(backend, source_digest),
             pointer_still_in_metadata=source_digest in backend.referenced(),
             **snapshot(backend))

    # 尝试按真实 lanes.rollback 语义回退（B 后端用等价指针操作 + 字节解析）
    t_rb = time.perf_counter()
    rollback_ok = False
    rollback_error = None
    try:
        if isinstance(backend, InDBBackend):
            # 真实代码路径
            from tenontrace import lanes as real_lanes
            real_lanes.rollback(backend.store, "pilot", {"generation": 1})
            # 回退后还要能下载前驱镜像才能真正恢复服务
            _ = backend.image(source_digest)
            rollback_ok = True
        else:
            with backend._connect() as db:
                cur = db.execute("SELECT * FROM lane WHERE name='pilot'").fetchone()
                head = db.execute("SELECT * FROM lane_event WHERE id=?", (cur["head"],)).fetchone()
                target = head["before"]
            _ = backend.image(target)  # 解析字节即恢复动作；此处抛 FileNotFoundError
            rollback_ok = True
    except Exception as exc:  # FileNotFoundError / sqlite3 IntegrityError / DomainError
        rollback_error = f"{type(exc).__name__}: {exc}"
    rollback_ms = round((time.perf_counter() - t_rb) * 1000, 3)
    tl.event("rollback_attempt", rollback_ok=rollback_ok, rollback_error=rollback_error,
             rollback_ms=rollback_ms, **snapshot(backend))

    # 恢复窗口：从事先抓取的备份恢复被清理的字节
    t_rec = time.perf_counter()
    if isinstance(backend, InDBBackend):
        # A：字节在控制库内，无法只补一个对象；必须借助整库备份把缺失 image 行拷回
        backup_path = bdir / "control.sqlite"
        backup_bytes = backup_path.stat().st_size
        # 演示最小恢复：attach 整库备份，仅拷回缺失的那一行
        import sqlite3
        main = sqlite3.connect(backend.control.path)
        main.execute("ATTACH DATABASE ? AS bak", (str(backup_path),))
        main.execute("INSERT OR IGNORE INTO image SELECT digest,bytes FROM bak.image WHERE digest=?",
                     (source_digest,))
        main.commit()
        main.execute("DETACH DATABASE bak")
        main.close()
        recovery_mode = "restore_blob_from_full_control_backup"
        restore_input_bytes = backup_bytes
    else:
        # B：只需按内容地址把单个对象文件放回制品目录；控制库指针全程未坏
        src_file = bdir / "artifacts" / source_digest[:2] / source_digest[2:]
        dst = backend.blob_path(source_digest)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_file, dst)
        recovery_mode = "restore_single_object_by_content_address"
        restore_input_bytes = src_file.stat().st_size
    recovery_ms = round((time.perf_counter() - t_rec) * 1000, 3)
    resolved_after = can_resolve(backend, source_digest)
    tl.event("restore_complete", recovery_mode=recovery_mode, recovery_ms=recovery_ms,
             restore_input_bytes=restore_input_bytes, rollback_target_resolves=resolved_after,
             **snapshot(backend))

    # 恢复后真正回退一次，验证可回退指针重新找到同一份镜像
    if isinstance(backend, InDBBackend):
        from tenontrace import lanes as real_lanes
        # 上一次回退尝试在取字节前失败，代数仍为 1
        real_lanes.rollback(backend.store, "pilot", {"generation": 1})
    else:
        with backend._connect() as db:
            cur = db.execute("SELECT * FROM lane WHERE name='pilot'").fetchone()
            head = db.execute("SELECT * FROM lane_event WHERE id=?", (cur["head"],)).fetchone()
            db.execute("INSERT INTO lane_event(lane,generation,action,before,after,imprint,previous_head)"
                       " VALUES (?,?,?,?,?,?,?)",
                       ("pilot", cur["generation"] + 1, "rollback", cur["active"],
                        head["before"], head["imprint"], head["previous_head"]))
            db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name='pilot'",
                       (head["before"], head["previous_head"]))
    final_ls = lane_state(backend)
    same_image = digest(backend.image(source_digest)) == source_digest
    tl.event("rollback_after_restore", generation=final_ls["lane"]["generation"],
             active=final_ls["lane"]["active"], active_equals_origin=final_ls["lane"]["active"] == source_digest,
             bytes_match_digest=same_image)

    return {
        "safe_gc_removed": safe_removed,
        "unsafe_gc_ms": gc_ms,
        "rollback_ok_before_restore": rollback_ok,
        "rollback_error": rollback_error,
        "rollback_attempt_ms": rollback_ms,
        "recovery_mode": recovery_mode,
        "restore_input_bytes": restore_input_bytes,
        "restore_ms": recovery_ms,
        "final_generation": final_ls["lane"]["generation"],
        "final_active": final_ls["lane"]["active"],
        "final_bytes_match_digest": same_image,
    }


def measure_backups(backend, label) -> dict:
    bdir = backend.root / "backups"
    control_bytes = backend.backup_control(bdir / "control.sqlite")
    out = {"control_backup_bytes": control_bytes}
    if isinstance(backend, ExternalBackend):
        art_bytes = backend.backup_artifacts(bdir / "artifacts")
        out["artifact_backup_bytes"] = art_bytes
        out["backup_pair_total_bytes"] = control_bytes + art_bytes
    else:
        out["artifact_backup_bytes"] = 0
        out["backup_pair_total_bytes"] = control_bytes
    return out


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    for old in EVIDENCE.glob("*"):
        old.unlink()

    print("== 用 tenontrace 真实流水线构建候选 ==")
    source_bytes, plan, cand_bytes, cand_digest = build_real_candidate()
    print(f"source   sha256={digest(source_bytes)} bytes={len(source_bytes)}")
    print(f"candidate sha256={cand_digest} bytes={len(cand_bytes)}")

    summary = {"candidate": {"source_sha256": digest(source_bytes), "source_bytes": len(source_bytes),
                             "candidate_sha256": cand_digest, "candidate_bytes": len(cand_bytes)},
               "backends": {}}

    backends = {
        "A_in_db_blob": InDBBackend,
        "B_external_artifact_store": ExternalBackend,
    }
    for label, cls in backends.items():
        root = Path(tempfile.mkdtemp(prefix=f"tenon-{label}-"))
        fault = Fault()
        backend = cls(root, fault)
        entry = {"root": str(root)}

        # 现场一
        tl1 = Timeline(EVIDENCE / f"timeline-{label}-crash-after-blob.jsonl")
        entry["scenario1_crash_after_blob_write"] = scenario_one_crash_after_blob(
            backend, source_bytes, plan, cand_bytes, cand_digest, tl1)
        tl1.close()

        # 现场一结束后清场，重建一个干净后端跑现场二，保证互不干扰
        backend.close()
        shutil.rmtree(root)
        root2 = Path(tempfile.mkdtemp(prefix=f"tenon-{label}-s2-"))
        fault2 = Fault()
        backend2 = cls(root2, fault2)
        tl2 = Timeline(EVIDENCE / f"timeline-{label}-gc-rollback.jsonl")
        entry["scenario2_gc_while_rollbackable"] = scenario_two_gc_vs_rollback(
            backend2, source_bytes, plan, cand_bytes, cand_digest, tl2)
        entry["backup_cost"] = measure_backups(backend2, label)
        entry["steady_state"] = snapshot(backend2)
        tl2.close()
        backend2.close()
        summary["backends"][label] = entry

    with open(EVIDENCE / "summary.json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2, sort_keys=True)
    print("\n== 汇总写入 evidence/summary.json ==")
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
