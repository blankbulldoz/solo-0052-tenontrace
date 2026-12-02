#!/usr/bin/env python3
"""构建按通道恢复演习所需的两份时间点明确的控制库副本。

剧情（全部由真实 TenonTrace HTTP 链路产生，控制库 schema/制品/履历与生产一致）：

  2026-11-28  两条铸样通道 cast_night / cast_day 共用同一份来源镜像 D0（锭样快照）。
  2026-11-29  当前工位控制库从更早快照 branch-base 开分支；分支点两条通道都在第 0 代指向 D0。
  2026-12-01 02:40  恢复点副本 R：夜班把 cast_night 切到后来决定撤销的候选 VR
                    （R 库第 1 号封存，含 NIGHT-REVOKE-R053 标记列）；
                    cast_day 当时也各自封存并切换到 DR2（R 库第 2 号封存）。
  2026-12-02 04:30  当前副本 C：分支后的当前工位上 cast_day 持续交付——
                    C 库第 1 号封存 VC1（白班 v1，标准转换）并切换、回退过一次，
                    第 2 号封存 VC2（白班 v2，文本保留版）为当前指针（第 3 代）；
                    cast_night 在 C 中仍停在分支点的第 0 代（夜班履历只存在于 R）。

  关键陷阱：R 与 C 各自从 1 开始编号，R#1=VR 与 C#1=VC1 是不同字节的制品
  （R#2=DR2 与 C#2=VC2 同样不同）。因此接收必须按 SHA-256 内容寻址并在目标库重编号，
  绝不能按编号整库覆盖。

输出：
  copies/branch-base-<T_BRANCH>.sqlite(.manifest.json)   更早的分支快照
  copies/recovery-point-<T_R>.sqlite(.manifest.json)     恢复点副本 R（只读来源）
  copies/current-<T_C>.sqlite(.manifest.json)            当前库副本 C
  copies/scenario.json                                   演习事实与摘要索引
  workstation/control.sqlite                             值班员当前工位库（C 的工作副本）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

import drill_lib as L
from tenontrace.sample_data import example_blueprint, raw_example
from tenontrace.wire import digest as tt_digest


# ---------------------------------------------------------------------------
# Plan variants — all valid plans over the SAME shared source digest D0.
# Different target shapes => different candidate bytes / digests.
# ---------------------------------------------------------------------------
def plan_revoked_night(source: str) -> dict:
    """R#1: the candidate the night shift switched to and which is later revoked.

    Same validated projection as the canonical sample plus an extra literal
    marker column on cast_piece, so its sealed bytes are unmistakable.
    """
    plan = example_blueprint(source)
    plan["title"] = "夜班铸样候选-撤销批次R053"
    cast_piece = next(t for t in plan["targets"] if t["name"] == "cast_piece")
    cast_piece["columns"].append(
        {"name": "revoke_tag", "kind": "TEXT", "from": {"literal": "NIGHT-REVOKE-R053"}})
    return plan


def plan_recovery_day(source: str) -> dict:
    """R#2: cast_day's own recovery-point delivery (conversion, no unit literal)."""
    plan = example_blueprint(source)
    plan["title"] = "恢复点-白班通道候选"
    cast_piece = next(t for t in plan["targets"] if t["name"] == "cast_piece")
    cast_piece["columns"] = [c for c in cast_piece["columns"] if c["name"] != "unit"]
    return plan


def plan_current_day_v2(source: str) -> dict:
    """C#2: cast_day's latest current delivery — keep mass_text as TEXT (no conversion)."""
    return {
        "source": source,
        "title": "当前工位-白班交付v2-质量文本保留",
        "targets": [
            {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "note", "kind": "TEXT", "from": {"column": "note"}},
            ],
             "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
            {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "mass_text", "kind": "TEXT",
                 "from": {"column": "mass_text", "cast": "keep"}},
                {"name": "batch_ref", "kind": "TEXT", "from": {"column": "batch_ref"}},
                {"name": "coating", "kind": "BLOB", "from": {"column": "coating"}},
            ],
             "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
             "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell",
                           "references": ["cell", "epoch"]}]},
            {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "reading", "kind": "INTEGER", "from": {"column": "reading"}},
                {"name": "memo", "kind": "TEXT", "from": {"column": "memo"}},
            ],
             "foreign": [{"columns": ["serial"], "table": "cast_piece",
                          "references": ["serial"]}]},
        ],
    }


# Timetable for in-DB created stamps (scenario local time -> UTC SQLite form).
STAMPS = {
    "shared_image": L.utc_sqlite_stamp(L.T_SHARED_IMAGE),
    "R": {
        "blueprint:1": "2026-11-30 17:50:00",   # 2026-12-01 01:50 +08
        "rehearsal:1": "2026-11-30 18:05:00",
        "imprint:1": "2026-11-30 18:15:00",
        "lane_event:1": "2026-11-30 18:25:00",  # cast_night activate -> VR
        "blueprint:2": "2026-11-30 18:20:00",
        "rehearsal:2": "2026-11-30 18:30:00",
        "imprint:2": "2026-11-30 18:33:00",
        "lane_event:2": "2026-11-30 18:36:00",  # cast_day activate -> DR2
    },
    "C": {
        "blueprint:1": "2026-11-30 02:00:00",   # 2026-11-30 10:00 +08
        "rehearsal:1": "2026-11-30 02:10:00",
        "imprint:1": "2026-11-30 02:15:00",
        "lane_event:1": "2026-11-30 02:20:00",  # cast_day activate -> VC1
        "lane_event:2": "2026-11-30 02:25:00",  # cast_day rollback -> D0
        "blueprint:2": "2026-12-01 06:00:00",   # 2026-12-01 14:00 +08
        "rehearsal:2": "2026-12-01 06:10:00",
        "imprint:2": "2026-12-01 06:15:00",
        "lane_event:3": "2026-12-01 06:20:00",  # cast_day activate -> VC2 (current)
    },
}


def stamp_rows(state_path: Path, table: str, values: dict[int, str]) -> None:
    db = sqlite3.connect(str(state_path), timeout=30)
    try:
        for row_id, stamp in values.items():
            db.execute(f"UPDATE {table} SET created=? WHERE id=?", (stamp, row_id))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        db.close()


def finalize_copy(state_path: Path, copy_path: Path, declared_at: str) -> dict:
    """Checkpoint a built state DB and publish a clean backup copy with scenario mtime."""
    L.backup_database(state_path, copy_path)
    ts = L.epoch_seconds(declared_at)
    os.utime(copy_path, (ts, ts))
    return {
        "path": str(copy_path.relative_to(L.DRILL_DIR)),
        "declared_captured_at": declared_at,
        "timezone": "Asia/Shanghai (+08:00)",
        "db_sha256": L.sha256_file(copy_path),
        "file_bytes": copy_path.stat().st_size,
    }


def copy_inventory(db_path: Path) -> dict:
    db = L.connect_ro(db_path)
    try:
        out = {}
        for table in ("image", "cartridge", "blueprint", "rehearsal", "imprint",
                      "lane", "lane_event"):
            out[table] = db.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
        out["lanes"] = [dict(r) for r in db.execute("SELECT name,origin,active,generation,head FROM lane ORDER BY name")]
        out["imprints"] = [dict(r) for r in db.execute(
            "SELECT id,rehearsal,checksum,created FROM imprint ORDER BY id")]
        out["events"] = [dict(r) for r in db.execute(
            "SELECT id,lane,generation,action,before,after,imprint,previous_head,created "
            "FROM lane_event ORDER BY id")]
        out["blueprint_titles"] = {
            str(r["id"]): json.loads(r["plan"])["title"]
            for r in db.execute("SELECT id,plan FROM blueprint ORDER BY id")}
        return out
    finally:
        db.close()


def write_manifest(copy_info: dict, role: str, note: str, inventory: dict,
                   parent_snapshot: str | None = None) -> Path:
    manifest = {
        "schema": "tenontrace-control-copy-manifest/1",
        "role": role,
        "note": note,
        "parent_snapshot": parent_snapshot,
        **copy_info,
        "inventory": inventory,
    }
    path = Path(copy_info["path"])
    if not path.is_absolute():
        path = L.DRILL_DIR / path
    manifest_path = path.with_suffix(".manifest.json")
    L.write_json(manifest_path, manifest)
    return manifest_path


def build() -> dict:
    copies_dir = L.DRILL_DIR / "copies"
    copies_dir.mkdir(parents=True, exist_ok=True)
    if L.BUILD_DIR.exists():
        shutil.rmtree(L.BUILD_DIR)
    L.BUILD_DIR.mkdir(parents=True)

    # Clean any previously published copies so the run is reproducible.
    for p in copies_dir.glob("*.sqlite*"):
        p.unlink()
    for p in copies_dir.glob("*.manifest.json"):
        p.unlink()
    for p in (L.WORKSTATION_DB,):
        if p.exists():
            p.unlink()
    for suffix in ("-wal", "-shm"):
        if Path(str(L.WORKSTATION_DB) + suffix).exists():
            Path(str(L.WORKSTATION_DB) + suffix).unlink()

    source_bytes = raw_example()
    d0 = tt_digest(source_bytes)
    assert L.sha256_bytes(source_bytes) == d0

    # ---- Stage 0: early base — shared image + both lanes registered at gen 0 ----
    early_state = L.BUILD_DIR / "early.sqlite"
    with L.serve_workbench(early_state) as base:
        reg = L.http_request(base, "/api/cartridges", source_bytes)[1]
        assert reg["digest"] == d0
        for lane_name in (L.LANE_RECOVER, L.LANE_KEEP):
            lane = L.http_request(base, "/api/lanes",
                                  {"name": lane_name, "source": d0}, expected=200)[1]
            assert lane["generation"] == 0 and lane["active"] == d0, lane
    # Stamp the shared image's registration time (cartridge has no row id).
    db = sqlite3.connect(str(early_state), timeout=30)
    try:
        db.execute("UPDATE cartridge SET created=? WHERE digest=?", (STAMPS["shared_image"], d0))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        db.close()

    branch_info = finalize_copy(early_state, L.COPY_BRANCH, L.T_BRANCH)
    branch_manifest = write_manifest(
        branch_info, "branch-base-snapshot",
        "当前工位控制库在 2026-11-29 09:30(+08) 开出的更早快照；两条通道均在第 0 代指向共用镜像。",
        copy_inventory(L.COPY_BRANCH))

    # ---- Stage R: recovery-point copy (night shift world) ------------------------
    r_state = L.BUILD_DIR / "r.sqlite"
    shutil.copy2(L.COPY_BRANCH, r_state)
    with L.serve_workbench(r_state) as base:
        # R#1 chain -> revoked candidate VR, switched by cast_night (night shift)
        r_bp1 = L.http_request(base, "/api/blueprints", plan_revoked_night(d0))[1]
        assert r_bp1["id"] == 1, r_bp1
        r_rep1 = L.http_request(base, f"/api/blueprints/{r_bp1['id']}/rehearse", {})[1]
        assert r_rep1["receipt"]["status"] == "passed", r_rep1["receipt"]
        r_imp1 = L.http_request(base, f"/api/rehearsals/{r_rep1['id']}/seal", {})[1]
        assert r_imp1["id"] == 1
        vr = r_imp1["checksum"]
        r_night = L.http_request(
            base, f"/api/lanes/{L.LANE_RECOVER}/activate",
            {"generation": 0, "imprint": r_imp1["id"]}, expected=200)[1]
        assert r_night["generation"] == 1 and r_night["active"] == vr, r_night

        # R#2 chain -> cast_day's own recovery-point delivery DR2
        r_bp2 = L.http_request(base, "/api/blueprints", plan_recovery_day(d0))[1]
        assert r_bp2["id"] == 2, r_bp2
        r_rep2 = L.http_request(base, f"/api/blueprints/{r_bp2['id']}/rehearse", {})[1]
        assert r_rep2["receipt"]["status"] == "passed", r_rep2["receipt"]
        r_imp2 = L.http_request(base, f"/api/rehearsals/{r_rep2['id']}/seal", {})[1]
        assert r_imp2["id"] == 2
        dr2 = r_imp2["checksum"]
        r_day = L.http_request(
            base, f"/api/lanes/{L.LANE_KEEP}/activate",
            {"generation": 0, "imprint": r_imp2["id"]}, expected=200)[1]
        assert r_day["generation"] == 1 and r_day["active"] == dr2, r_day

    stamp_rows(r_state, "blueprint", {1: STAMPS["R"]["blueprint:1"], 2: STAMPS["R"]["blueprint:2"]})
    stamp_rows(r_state, "rehearsal", {1: STAMPS["R"]["rehearsal:1"], 2: STAMPS["R"]["rehearsal:2"]})
    stamp_rows(r_state, "imprint", {1: STAMPS["R"]["imprint:1"], 2: STAMPS["R"]["imprint:2"]})
    stamp_rows(r_state, "lane_event", {1: STAMPS["R"]["lane_event:1"], 2: STAMPS["R"]["lane_event:2"]})
    r_info = finalize_copy(r_state, L.COPY_R, L.T_RECOVERY_POINT)
    r_inventory = copy_inventory(L.COPY_R)
    r_manifest = write_manifest(
        r_info, "recovery-point",
        "恢复点副本：夜班已将 cast_night 切到后来撤销的候选 R#1(VR)；cast_day 当时在 R#2(DR2)。",
        r_inventory, parent_snapshot=str(L.COPY_BRANCH.name))

    # ---- Stage C: current workstation copy (branched, kept lane keeps delivering)
    c_state = L.BUILD_DIR / "c.sqlite"
    shutil.copy2(L.COPY_BRANCH, c_state)
    with L.serve_workbench(c_state) as base:
        # C#1 -> VC1 canonical day-v1; cast_day activate then rollback
        c_bp1 = L.http_request(base, "/api/blueprints", example_blueprint(d0))[1]
        assert c_bp1["id"] == 1, c_bp1
        c_rep1 = L.http_request(base, f"/api/blueprints/{c_bp1['id']}/rehearse", {})[1]
        assert c_rep1["receipt"]["status"] == "passed", c_rep1["receipt"]
        c_imp1 = L.http_request(base, f"/api/rehearsals/{c_rep1['id']}/seal", {})[1]
        assert c_imp1["id"] == 1
        vc1 = c_imp1["checksum"]
        c_act1 = L.http_request(
            base, f"/api/lanes/{L.LANE_KEEP}/activate",
            {"generation": 0, "imprint": c_imp1["id"]}, expected=200)[1]
        assert c_act1["generation"] == 1 and c_act1["active"] == vc1
        c_rb = L.http_request(
            base, f"/api/lanes/{L.LANE_KEEP}/rollback",
            {"generation": 1}, expected=200)[1]
        assert c_rb["generation"] == 2 and c_rb["active"] == d0 and c_rb["head"] is None, c_rb

        # C#2 -> VC2 text-preserving latest delivery; cast_day switches from origin at gen 2
        c_bp2 = L.http_request(base, "/api/blueprints", plan_current_day_v2(d0))[1]
        assert c_bp2["id"] == 2, c_bp2
        c_rep2 = L.http_request(base, f"/api/blueprints/{c_bp2['id']}/rehearse", {})[1]
        assert c_rep2["receipt"]["status"] == "passed", c_rep2["receipt"]
        c_imp2 = L.http_request(base, f"/api/rehearsals/{c_rep2['id']}/seal", {})[1]
        assert c_imp2["id"] == 2
        vc2 = c_imp2["checksum"]
        c_act2 = L.http_request(
            base, f"/api/lanes/{L.LANE_KEEP}/activate",
            {"generation": 2, "imprint": c_imp2["id"]}, expected=200)[1]
        assert c_act2["generation"] == 3 and c_act2["active"] == vc2 and c_act2["head"] is not None, c_act2

        # cast_night in C remains dormant at generation 0 (branch point state)
        cn = L.http_request(base, f"/api/lanes/{L.LANE_RECOVER}")[1]
        assert cn["lane"]["generation"] == 0 and cn["lane"]["active"] == d0 and cn["events"] == []

    stamp_rows(c_state, "blueprint", {1: STAMPS["C"]["blueprint:1"], 2: STAMPS["C"]["blueprint:2"]})
    stamp_rows(c_state, "rehearsal", {1: STAMPS["C"]["rehearsal:1"], 2: STAMPS["C"]["rehearsal:2"]})
    stamp_rows(c_state, "imprint", {1: STAMPS["C"]["imprint:1"], 2: STAMPS["C"]["imprint:2"]})
    stamp_rows(c_state, "lane_event", {1: STAMPS["C"]["lane_event:1"],
                                       2: STAMPS["C"]["lane_event:2"],
                                       3: STAMPS["C"]["lane_event:3"]})
    c_info = finalize_copy(c_state, L.COPY_C, L.T_CURRENT)
    c_inventory = copy_inventory(L.COPY_C)
    c_manifest = write_manifest(
        c_info, "current-workstation",
        "当前工位副本：cast_day 已交付 C#1(VC1)、回退、再交付 C#2(VC2) 至第 3 代；"
        "cast_night 仍停在分支点第 0 代。与恢复点同编号但制品不同。",
        c_inventory, parent_snapshot=str(L.COPY_BRANCH.name))

    # ---- Materialize the operator's live workstation state as a working copy of C
    L.backup_database(L.COPY_C, L.WORKSTATION_DB)

    # ---- Scenario index consumed by receiver/acceptance --------------------------
    def artifact(digest, copy_path, imprint_id, title):
        blob = L.image_blob(copy_path, digest)
        return {"id_in_copy": imprint_id, "checksum": digest, "bytes": len(blob),
                "sha256_blob": L.sha256_bytes(blob), "plan_title": title}

    scenario = {
        "schema": "tenontrace-recovery-scenario/1",
        "task": "solo-0052-tenontrace / task-r053 per-lane recovery drill",
        "declared_clock": "Asia/Shanghai (+08:00); created stamps converted to UTC in-DB",
        "time_points": {
            "shared_image_registered": L.T_SHARED_IMAGE,
            "branch_snapshot": L.T_BRANCH,
            "recovery_point": L.T_RECOVERY_POINT,
            "current_workstation": L.T_CURRENT,
        },
        "lanes": {"recover": L.LANE_RECOVER, "keep": L.LANE_KEEP},
        "copies": {
            "branch_base": branch_info,
            "recovery_point": r_info,
            "current": c_info,
            "workstation_working_copy": {"path": str(L.WORKSTATION_DB.relative_to(L.DRILL_DIR)),
                                         "sha256": L.sha256_file(L.WORKSTATION_DB)},
        },
        "shared_source": {"digest": d0, "bytes": len(source_bytes),
                          "sha256_blob": L.sha256_bytes(source_bytes),
                          "note": "raw_example() 炉位/锭样/化验快照，两条通道共用"},
        "artifacts": {
            "R_imprint_1_revoked": artifact(vr, L.COPY_R, 1, plan_revoked_night(d0)["title"]),
            "R_imprint_2_recovery_day": artifact(dr2, L.COPY_R, 2, plan_recovery_day(d0)["title"]),
            "C_imprint_1_day_v1": artifact(vc1, L.COPY_C, 1, example_blueprint(d0)["title"]),
            "C_imprint_2_day_v2_current": artifact(vc2, L.COPY_C, 2, plan_current_day_v2(d0)["title"]),
        },
        "same_number_collisions": [
            {"number": 1, "recovery_point": vr, "current": vc1, "same_bytes": vr == vc1},
            {"number": 2, "recovery_point": dr2, "current": vc2, "same_bytes": dr2 == vc2},
        ],
        "expected": {
            "R_lane_recover": {"name": L.LANE_RECOVER, "generation": 1, "active": vr,
                               "origin": d0, "events": [{"generation": 1, "action": "activate",
                                                         "before": d0, "after": vr, "imprint": 1}]},
            "R_lane_keep": {"name": L.LANE_KEEP, "generation": 1, "active": dr2, "origin": d0},
            "C_lane_recover_dormant": {"name": L.LANE_RECOVER, "generation": 0,
                                       "active": d0, "origin": d0, "events": 0},
            "C_lane_keep_current": {"name": L.LANE_KEEP, "generation": 3, "active": vc2,
                                    "origin": d0,
                                    "events_desc": [
                                        {"generation": 3, "action": "activate", "before": d0,
                                         "after": vc2, "imprint": 2},
                                        {"generation": 2, "action": "rollback", "before": vc1,
                                         "after": d0, "imprint": 1},
                                        {"generation": 1, "action": "activate", "before": d0,
                                         "after": vc1, "imprint": 1}]},
        },
        "manifests": {"branch": str(branch_manifest), "recovery": str(r_manifest),
                      "current": str(c_manifest)},
    }
    L.write_json(L.SCENARIO_JSON, scenario)

    print("== 场景副本构建完成 ==")
    print(f"共用镜像 D0            {d0}  ({len(source_bytes)} B)")
    print(f"恢复点 R  {L.COPY_R.name}  sha256={r_info['db_sha256'][:16]}…")
    print(f"  R#1 撤销候选 VR       {vr}  ({scenario['artifacts']['R_imprint_1_revoked']['bytes']} B)")
    print(f"  R#2 恢复点白班 DR2     {dr2}  ({scenario['artifacts']['R_imprint_2_recovery_day']['bytes']} B)")
    print(f"当前 C    {L.COPY_C.name}  sha256={c_info['db_sha256'][:16]}…")
    print(f"  C#1 白班v1 VC1         {vc1}  ({scenario['artifacts']['C_imprint_1_day_v1']['bytes']} B)")
    print(f"  C#2 白班v2 VC2(当前)    {vc2}  ({scenario['artifacts']['C_imprint_2_day_v2_current']['bytes']} B)")
    print(f"同号异制品：#1 R={vr[:12]} vs C={vc1[:12]}；#2 R={dr2[:12]} vs C={vc2[:12]}")
    print(f"工位工作库 {L.WORKSTATION_DB}")
    return scenario


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=L.DRILL_DIR,
                        help="演习目录（默认脚本所在 recovery_drill/）")
    args = parser.parse_args(argv)
    if args.root != L.DRILL_DIR:
        # Allow relocation: rebind module constants is not supported; keep anchor.
        print("注意：本脚本以 recovery_drill/ 为锚点运行；--root 仅作记录。", file=sys.stderr)
    try:
        build()
    except Exception as exc:
        print(f"构建失败：{exc!r}", file=sys.stderr)
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
