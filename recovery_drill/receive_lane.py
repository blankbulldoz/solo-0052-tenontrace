#!/usr/bin/env python3
"""按通道接收（恢复）工具 —— TenonTrace 恢复演习的“接收办法”执行器。

职责边界
--------
只把**指定通道**在恢复点副本中的候选链接回当前工位控制库：

    lane(指定) -> lane_event[] -> imprint -> rehearsal -> blueprint -> cartridge
                                 \\-> image 字节（来源镜像 + 封存候选，按 SHA-256 内容寻址）

不做整库恢复：
  * 不复制恢复点上其他通道（例如 cast_day 在 R 中的履历）；
  * 不覆盖目标库中同编号但不同字节的既有封存（编号在各库独立自增，必然碰撞）；
  * 目标库其他通道（cast_day 到当前为止的交付与履历）一行都不改动。

合并规则
--------
1. 恢复点副本以只读 URI 打开；逐个校验 image 字节 SHA-256 与主键摘要一致。
2. 所有 image/cartridge 以摘要自然键复制，已存在且字节一致则复用。
3. blueprint/rehearsal/imprint/lane_event 是自增编号，在目标库重新分配 id，
   并完整重写外键（blueprint、rehearsal、imprint、previous_head、lane.head）。
4. 导入的 imprint 证书按目标库新编号重铸 rehearsal/blueprint 并重算
   certificate_sha256（算法与 tenontrace.imprints.seal 完全一致）；
   原始证书哈希与全部编号对应写入 numbering-map.json 供核对。
5. 目标通道若不存在则新建；若存在且处于分支点休眠态（第 0 代、head 为空、
   无事件、origin 相同）则收养其恢复链；若已有演进履历则拒绝，要求回滚备份或人工处理。
6. 写入前用 SQLite 备份接口对目标库做一致性备份；整个合并在一个 BEGIN IMMEDIATE
   事务内提交；提交后做 integrity_check 与 foreign_key_check。

用法（值班员）
--------------
  python3 recovery_drill/receive_lane.py \
      --recovery-copy copies/recovery-point-20261201T0240.sqlite \
      --state /path/to/workstation/control.sqlite \
      --lane cast_night \
      --map received/numbering-map.json \
      --report received/reception-report.json

加 --plan-only 只做闭包分析与碰撞核对，不写任何数据、不建备份。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import drill_lib as L
from tenontrace.wire import encode as app_encode


class ReceiveError(Exception):
    """可向值班员说明的接收前置/合并错误。"""


# ---------------------------------------------------------------------------
# Read the recovery-point chain closure
# ---------------------------------------------------------------------------
def load_recovery_plan(recovery_copy: Path, lane_name: str) -> dict:
    db = L.connect_ro(recovery_copy)
    try:
        lane_row = db.execute("SELECT * FROM lane WHERE name=?", (lane_name,)).fetchone()
        if lane_row is None:
            names = [r[0] for r in db.execute("SELECT name FROM lane ORDER BY name")]
            raise ReceiveError(
                f"恢复点副本 {recovery_copy.name} 中不存在通道 {lane_name!r}；"
                f"该副本现有通道：{names}。请确认 --lane 指向被夜班切换的指定通道。")
        lane = dict(lane_row)

        events = [dict(r) for r in db.execute(
            "SELECT * FROM lane_event WHERE lane=? ORDER BY id", (lane_name,))]
        if not events:
            raise ReceiveError(
                f"通道 {lane_name!r} 在恢复点没有任何切换/回退事件，没有可接收的候选链。")

        # Imprints actually referenced by this lane's event chain (in id order).
        imprint_ids: list[int] = []
        for event in events:
            if event["imprint"] not in imprint_ids:
                imprint_ids.append(event["imprint"])
        imprints: dict[int, dict] = {}
        for iid in imprint_ids:
            row = db.execute("SELECT * FROM imprint WHERE id=?", (iid,)).fetchone()
            if row is None:
                raise ReceiveError(f"恢复点通道事件引用了缺失的封存编号 imprint#{iid}。")
            imprints[iid] = dict(row)

        rehearsal_ids = sorted({imp["rehearsal"] for imp in imprints.values()})
        rehearsals: dict[int, dict] = {}
        for rid in rehearsal_ids:
            row = db.execute("SELECT * FROM rehearsal WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ReceiveError(f"恢复点封存引用了缺失的演练 rehearsal#{rid}。")
            rehearsals[rid] = dict(row)

        blueprint_ids = sorted({rep["blueprint"] for rep in rehearsals.values()})
        blueprints: dict[int, dict] = {}
        for bid in blueprint_ids:
            row = db.execute("SELECT * FROM blueprint WHERE id=?", (bid,)).fetchone()
            if row is None:
                raise ReceiveError(f"恢复点演练引用了缺失的计划 blueprint#{bid}。")
            blueprints[bid] = dict(row)

        source_digests = sorted({bp["source"] for bp in blueprints.values()} | {lane["origin"]})
        cartridges: dict[str, dict] = {}
        for digest in source_digests:
            row = db.execute("SELECT * FROM cartridge WHERE digest=?", (digest,)).fetchone()
            if row is None:
                raise ReceiveError(f"恢复点缺少通道/计划引用的来源登记 cartridge {digest[:16]}…")
            cartridges[digest] = dict(row)

        # Every digest that must travel with the chain.
        needed = set(source_digests)
        needed.add(lane["active"])
        for event in events:
            needed.add(event["before"])
            needed.add(event["after"])
        for imp in imprints.values():
            needed.add(imp["checksum"])
        for rep in rehearsals.values():
            if rep["candidate"]:
                needed.add(rep["candidate"])

        images: dict[str, bytes] = {}
        for digest in sorted(needed):
            row = db.execute("SELECT bytes FROM image WHERE digest=?", (digest,)).fetchone()
            if row is None:
                raise ReceiveError(f"恢复点缺少可下载制品字节 image {digest[:16]}…")
            data = bytes(row["bytes"])
            if L.sha256_bytes(data) != digest:
                raise ReceiveError(
                    f"恢复点镜像字节摘要不符：登记 {digest}，实算 {L.sha256_bytes(data)}。")
            images[digest] = data

        manifest_path = recovery_copy.with_suffix(".manifest.json")
        manifest = L.read_json(manifest_path) if manifest_path.exists() else None
        return {
            "recovery_copy": recovery_copy,
            "manifest": manifest,
            "lane": lane,
            "events": events,
            "imprints": imprints,
            "rehearsals": rehearsals,
            "blueprints": blueprints,
            "cartridges": cartridges,
            "images": images,
        }
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Target preflight (read-only checks + collision inventory)
# ---------------------------------------------------------------------------
def target_preflight(target_path: Path, plan: dict, lane_name: str, *, read_only: bool):
    uri = Path(target_path).resolve().as_uri() + ("?mode=ro" if read_only else "")
    tdb = sqlite3.connect(uri if read_only else str(target_path), uri=read_only, timeout=30)
    tdb.row_factory = sqlite3.Row
    tdb.execute("PRAGMA foreign_keys=ON")
    try:
        integrity = tdb.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ReceiveError(f"目标控制库 integrity_check={integrity}，拒绝写入。")
        fk_issues = tdb.execute("PRAGMA foreign_key_check").fetchall()
        if fk_issues:
            raise ReceiveError(f"目标控制库存在 {len(fk_issues)} 行外键问题，拒绝写入。")

        existing = tdb.execute("SELECT * FROM lane WHERE name=?", (lane_name,)).fetchone()
        mode = "insert"
        existing_dict = dict(existing) if existing else None
        if existing is not None:
            event_count = tdb.execute(
                "SELECT COUNT(*) c FROM lane_event WHERE lane=?", (lane_name,)).fetchone()["c"]
            ex = existing_dict
            if (ex["generation"] == 0 and ex["head"] is None and event_count == 0
                    and ex["origin"] == plan["lane"]["origin"]):
                mode = "adopt-dormant"
            else:
                raise ReceiveError(
                    f"目标工位库已存在通道 {lane_name!r} 且带有演进履历"
                    f"（generation={ex['generation']}, head={ex['head']}, events={event_count}）。"
                    "为避免覆盖当前在途交付，本工具拒绝自动合并；"
                    "请改用新通道名接收，或从写入前备份恢复目标库后重试。")

        collisions = []
        for table, old_ids in (("blueprint", plan["blueprints"]),
                               ("rehearsal", plan["rehearsals"]),
                               ("imprint", plan["imprints"])):
            for old_id in sorted(old_ids):
                row = tdb.execute(f"SELECT id FROM {table} WHERE id=?", (old_id,)).fetchone()
                if row is not None:
                    item = {"table": table, "recovery_id": old_id,
                            "target_same_number_exists": True}
                    if table == "imprint":
                        same = tdb.execute("SELECT checksum FROM imprint WHERE id=?",
                                           (old_id,)).fetchone()["checksum"]
                        item["target_same_number_checksum"] = same
                        item["recovery_checksum"] = plan["imprints"][old_id]["checksum"]
                        item["same_artifact"] = same == plan["imprints"][old_id]["checksum"]
                    collisions.append(item)

        image_status = {}
        for digest, data in plan["images"].items():
            row = tdb.execute("SELECT bytes FROM image WHERE digest=?", (digest,)).fetchone()
            if row is None:
                image_status[digest] = "missing"
            elif bytes(row["bytes"]) == data:
                image_status[digest] = "already_present"
            else:
                raise ReceiveError(f"目标库已存在摘要 {digest[:16]}… 但字节不同（存储损坏）。")

        return mode, existing_dict, collisions, image_status
    finally:
        tdb.close()


# ---------------------------------------------------------------------------
# The actual channel-scoped merge
# ---------------------------------------------------------------------------
def remint_certificate(original_cert_text: str, new_rehearsal_id: int,
                       new_blueprint_id: int) -> tuple[str, str, str]:
    cert = json.loads(original_cert_text)
    old_hash = cert.get("certificate_sha256")
    cert["rehearsal"] = new_rehearsal_id
    cert["blueprint"] = new_blueprint_id
    cert.pop("certificate_sha256", None)
    new_hash = L.sha256_bytes(app_encode(cert).encode("utf-8"))
    cert["certificate_sha256"] = new_hash
    return app_encode(cert), old_hash, new_hash


def merge_into_target(target_path: Path, plan: dict, lane_name: str, mode: str,
                      collisions: list) -> dict:
    tdb = L.connect_rw(target_path)
    id_map = {"blueprint": {}, "rehearsal": {}, "imprint": {}, "lane_event": {}}
    image_actions: dict[str, str] = {}
    cartridge_actions: dict[str, str] = {}
    certificate_info: dict[str, dict] = {}
    try:
        tdb.execute("BEGIN IMMEDIATE")

        # 1) Immutable content-addressed images (source mirror + candidate bytes).
        for digest, data in plan["images"].items():
            row = tdb.execute("SELECT bytes FROM image WHERE digest=?", (digest,)).fetchone()
            if row is None:
                tdb.execute("INSERT INTO image(digest, bytes) VALUES (?, ?)", (digest, data))
                image_actions[digest] = "copied"
            else:
                if bytes(row["bytes"]) != data:
                    raise ReceiveError(f"合并中止：image {digest} 同摘要不同字节。")
                image_actions[digest] = "already_present"

        # 2) Source cartridge registrations (natural key = digest).
        for digest, cartridge in plan["cartridges"].items():
            row = tdb.execute("SELECT 1 FROM cartridge WHERE digest=?", (digest,)).fetchone()
            if row is None:
                tdb.execute(
                    "INSERT INTO cartridge(digest,title,catalog,created) VALUES (?,?,?,?)",
                    (digest, cartridge["title"], cartridge["catalog"], cartridge["created"]))
                cartridge_actions[digest] = "copied"
            else:
                cartridge_actions[digest] = "already_present"

        # 3) Blueprints — renumber. Stored plan/impact JSON is copied verbatim
        #    (its canonical encoding is what the receipt hashes).
        for old_id in sorted(plan["blueprints"]):
            bp = plan["blueprints"][old_id]
            cur = tdb.execute(
                "INSERT INTO blueprint(source,plan,impact,created) VALUES (?,?,?,?)",
                (bp["source"], bp["plan"], bp["impact"], bp["created"]))
            id_map["blueprint"][old_id] = cur.lastrowid

        # 4) Rehearsals — renumber, remap blueprint.
        for old_id in sorted(plan["rehearsals"]):
            rep = plan["rehearsals"][old_id]
            cur = tdb.execute(
                "INSERT INTO rehearsal(blueprint,candidate,receipt,created) VALUES (?,?,?,?)",
                (id_map["blueprint"][rep["blueprint"]], rep["candidate"],
                 rep["receipt"], rep["created"]))
            id_map["rehearsal"][old_id] = cur.lastrowid

        # 5) Imprints — renumber, remap rehearsal, re-mint certificate ids/hash.
        for old_id in sorted(plan["imprints"]):
            imp = plan["imprints"][old_id]
            new_rehearsal = id_map["rehearsal"][imp["rehearsal"]]
            new_blueprint = id_map["blueprint"][
                plan["rehearsals"][imp["rehearsal"]]["blueprint"]]
            cert_text, old_hash, new_hash = remint_certificate(
                imp["certificate"], new_rehearsal, new_blueprint)
            cur = tdb.execute(
                "INSERT INTO imprint(rehearsal,checksum,certificate,created) VALUES (?,?,?,?)",
                (new_rehearsal, imp["checksum"], cert_text, imp["created"]))
            id_map["imprint"][old_id] = cur.lastrowid
            certificate_info[str(old_id)] = {
                "recovery_certificate_sha256": old_hash,
                "reminted_certificate_sha256": new_hash}

        # 6) The designated lane's own event chain — renumber events and remap
        #    imprint and previous_head (events are inserted in recovery id order,
        #    and previous_head always points to an earlier event of the lane).
        for event in plan["events"]:
            new_imprint = id_map["imprint"][event["imprint"]]
            new_prev = (id_map["lane_event"][event["previous_head"]]
                        if event["previous_head"] is not None else None)
            cur = tdb.execute(
                "INSERT INTO lane_event(lane,generation,action,before,after,imprint,"
                "previous_head,created) VALUES (?,?,?,?,?,?,?,?)",
                (event["lane"], event["generation"], event["action"], event["before"],
                 event["after"], new_imprint, new_prev, event["created"]))
            id_map["lane_event"][event["id"]] = cur.lastrowid

        # 7) Lane cursor: insert or adopt the dormant branch-point row.
        lane = plan["lane"]
        new_head = (id_map["lane_event"][lane["head"]]
                    if lane["head"] is not None else None)
        if mode == "insert":
            tdb.execute(
                "INSERT INTO lane(name,origin,active,generation,head) VALUES (?,?,?,?,?)",
                (lane["name"], lane["origin"], lane["active"], lane["generation"], new_head))
        else:
            cur = tdb.execute(
                "UPDATE lane SET origin=?, active=?, generation=?, head=? WHERE name=?",
                (lane["origin"], lane["active"], lane["generation"], new_head, lane["name"]))
            if cur.rowcount != 1:
                raise ReceiveError("收养休眠通道失败：目标 lane 行更新行数异常。")

        tdb.commit()

        # 8) Post-commit structural verification.
        integrity = tdb.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ReceiveError(f"提交后 integrity_check={integrity}。")
        fk_issues = tdb.execute("PRAGMA foreign_key_check").fetchall()
        if fk_issues:
            raise ReceiveError(f"提交后外键检查发现 {len(fk_issues)} 行问题。")
        lane_after = dict(tdb.execute(
            "SELECT name,origin,active,generation,head FROM lane WHERE name=?",
            (lane_name,)).fetchone())
    except Exception:
        tdb.rollback()
        raise
    finally:
        tdb.close()

    return {
        "id_map": id_map,
        "image_actions": image_actions,
        "cartridge_actions": cartridge_actions,
        "certificate_info": certificate_info,
        "lane_after": lane_after,
        "collisions": collisions,
    }


# ---------------------------------------------------------------------------
# Ledger / report
# ---------------------------------------------------------------------------
def build_ledger(*, recovery_copy: Path, state_path: Path, lane_name: str,
                 plan: dict, mode: str, backup_path: Path | None,
                 before_sha: str, after_sha: str, merge_result: dict | None,
                 plan_only: bool) -> dict:
    id_map = (merge_result or {}).get("id_map", {"blueprint": {}, "rehearsal": {},
                                                 "imprint": {}, "lane_event": {}})
    bp_titles = {str(k): json.loads(v["plan"])["title"] for k, v in plan["blueprints"].items()}
    ledger = {
        "schema": "tenontrace-channel-reception-map/1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": "recovery_drill/receive_lane.py",
        "mode": "plan-only" if plan_only else mode,
        "lane": lane_name,
        "principle": "按 SHA-256 内容寻址复制闭包；自增编号在目标库重映射；同号不同制品不覆盖",
        "recovery_copy": {
            "path": str(recovery_copy),
            "sha256_file": L.sha256_file(recovery_copy),
            "manifest": plan.get("manifest"),
        },
        "target_state": {
            "path": str(state_path),
            "sha256_before": before_sha,
            "sha256_after": after_sha,
            "safety_backup": str(backup_path) if backup_path else None,
        },
        "content_keys": {
            "shared_source_digest": plan["lane"]["origin"],
            "recovered_pointer_digest": plan["lane"]["active"],
        },
        "id_map": {
            "blueprint": [
                {"recovery_id": old, "current_id": id_map["blueprint"].get(old),
                 "title": bp_titles.get(str(old))}
                for old in sorted(plan["blueprints"])],
            "rehearsal": [
                {"recovery_id": old, "current_id": id_map["rehearsal"].get(old),
                 "blueprint_recovery_id": plan["rehearsals"][old]["blueprint"]}
                for old in sorted(plan["rehearsals"])],
            "imprint": [
                {"recovery_id": old, "current_id": id_map["imprint"].get(old),
                 "checksum": plan["imprints"][old]["checksum"],
                 "rehearsal_recovery_id": plan["imprints"][old]["rehearsal"],
                 **(merge_result["certificate_info"].get(str(old), {}) if merge_result else {})}
                for old in sorted(plan["imprints"])],
            "lane_event": [
                {"recovery_id": ev["id"], "current_id": id_map["lane_event"].get(ev["id"]),
                 "generation": ev["generation"], "action": ev["action"],
                 "before": ev["before"], "after": ev["after"],
                 "imprint_recovery_id": ev["imprint"]}
                for ev in plan["events"]],
        },
        "images": [
            {"digest": digest, "bytes": len(data),
             "action": (merge_result or {}).get("image_actions", {}).get(digest, "planned")}
            for digest, data in sorted(plan["images"].items())],
        "cartridges": [
            {"digest": digest, "title": cart["title"],
             "action": (merge_result or {}).get("cartridge_actions", {}).get(digest, "planned")}
            for digest, cart in sorted(plan["cartridges"].items())],
        "same_number_collisions": (merge_result or {}).get("collisions", []),
        "lane_recovery_state": {
            "name": plan["lane"]["name"], "origin": plan["lane"]["origin"],
            "active": plan["lane"]["active"], "generation": plan["lane"]["generation"],
            "head_recovery_event_id": plan["lane"]["head"]},
        "lane_target_after": (merge_result or {}).get("lane_after"),
        "untouched_lanes_guard": "合并仅写入指定 lane 及其闭包；目标库其他 lane/lane_event 未出现在写入语句中",
    }
    return ledger


def print_plan(ledger: dict) -> None:
    print("── 接收闭包（仅指定通道）────────────────────────────")
    print(f"通道：{ledger['lane']}  恢复点代数 {ledger['lane_recovery_state']['generation']}")
    print(f"当前指针：{ledger['content_keys']['recovered_pointer_digest']}")
    print(f"共用来源：{ledger['content_keys']['shared_source_digest']}")
    for group in ("blueprint", "rehearsal", "imprint", "lane_event"):
        for row in ledger["id_map"][group]:
            print(f"  {group:11s} R#{row['recovery_id']:<3} -> C#{row['current_id']}  "
                  + json.dumps({k: v for k, v in row.items()
                                if k not in ("recovery_id", "current_id")},
                               ensure_ascii=False)[:160])
    print("── 同编号碰撞核对（同一编号在两库可能是不同制品）──────")
    if not ledger["same_number_collisions"]:
        print("  目标库中没有同编号记录（全新接收）。")
    for col in ledger["same_number_collisions"]:
        if col["table"] == "imprint":
            flag = "同物" if col["same_artifact"] else "★不同制品（保留目标原编号，新链重编号）"
            print(f"  imprint#{col['recovery_id']}: R={col['recovery_checksum'][:16]} "
                  f"C={col['target_same_number_checksum'][:16]} -> {flag}")
        else:
            print(f"  {col['table']}#{col['recovery_id']} 在目标库已存在（将分配新编号，不改原行）")
    print("── 制品字节 ────────────────────────────────────────")
    for img in ledger["images"]:
        print(f"  {img['action']:16s} {img['digest'][:16]}… {img['bytes']} B")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--recovery-copy", required=True, type=Path,
                        help="恢复点控制库副本（只读打开）")
    parser.add_argument("--state", required=True, type=Path,
                        help="当前工位控制库路径（接收写入目标）")
    parser.add_argument("--lane", required=True, help="要接收的指定通道名（小写 ASCII 标识）")
    parser.add_argument("--map", type=Path, default=L.MAP_JSON, help="编号对应台账输出路径")
    parser.add_argument("--report", type=Path, default=L.REPORT_JSON, help="接收报告输出路径")
    parser.add_argument("--backup-dir", type=Path, default=L.BACKUP_DIR,
                        help="写入前目标库一致性备份目录")
    parser.add_argument("--plan-only", action="store_true",
                        help="只分析闭包与碰撞，不写库、不备份")
    args = parser.parse_args(argv)

    try:
        if not args.recovery_copy.exists():
            raise ReceiveError(f"恢复点副本不存在：{args.recovery_copy}")
        if not args.state.exists():
            raise ReceiveError(
                f"当前工位控制库不存在：{args.state}。请先用 TenonTrace 初始化或放入当前副本。")
        if args.recovery_copy.resolve() == args.state.resolve():
            raise ReceiveError("恢复点副本与目标工位库不能是同一个文件。")

        plan = load_recovery_plan(args.recovery_copy, args.lane)

        if args.plan_only:
            _mode, _existing, collisions, _status = target_preflight(
                args.state, plan, args.lane, read_only=True)
            ledger = build_ledger(recovery_copy=args.recovery_copy, state_path=args.state,
                                  lane_name=args.lane, plan=plan, mode="plan-only",
                                  backup_path=None, before_sha=L.sha256_file(args.state),
                                  after_sha=L.sha256_file(args.state),
                                  merge_result=None, plan_only=True)
            ledger["same_number_collisions"] = collisions
            print_plan(ledger)
            print("\n[plan-only] 未做任何写入。确认无误后去掉 --plan-only 执行接收。")
            return 0

        before_sha = L.sha256_file(args.state)
        mode, _existing, collisions, _image_status = target_preflight(
            args.state, plan, args.lane, read_only=False)

        args.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        backup_path = args.backup_dir / f"control.pre-receive.{stamp}.sqlite"
        L.backup_database(args.state, backup_path)
        print(f"已在写入前一致性备份目标库 -> {backup_path}")

        merge_result = merge_into_target(args.state, plan, args.lane, mode, collisions)
        after_sha = L.sha256_file(args.state)

        ledger = build_ledger(recovery_copy=args.recovery_copy, state_path=args.state,
                              lane_name=args.lane, plan=plan, mode=mode,
                              backup_path=backup_path, before_sha=before_sha,
                              after_sha=after_sha, merge_result=merge_result, plan_only=False)
        L.write_json(args.map, ledger)

        report = {
            "schema": "tenontrace-reception-report/1",
            "status": "received",
            "ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "lane": args.lane,
            "mode": mode,
            "recovery_copy": str(args.recovery_copy),
            "state": str(args.state),
            "backup": str(backup_path),
            "map": str(args.map),
            "counts": {
                "images_copied": sum(1 for a in merge_result["image_actions"].values()
                                     if a == "copied"),
                "images_reused": sum(1 for a in merge_result["image_actions"].values()
                                     if a == "already_present"),
                "blueprints": len(plan["blueprints"]),
                "rehearsals": len(plan["rehearsals"]),
                "imprints": len(plan["imprints"]),
                "lane_events": len(plan["events"]),
            },
            "lane_after": merge_result["lane_after"],
            "sha256_state_before": before_sha,
            "sha256_state_after": after_sha,
            "next_steps": [
                "启动独立/工位 TenonTrace：python3 -m tenontrace --state "
                f"{args.state} --port 8736",
                "核对 GET /api/lanes/{lane} 指针与 GET /api/imprints/{new_id}/image 字节",
                "按 recovery_drill/accept_drill.py 执行独立部署验收与沿链回退",
            ],
        }
        L.write_json(args.report, report)

        print("\n== 接收完成 ==")
        print(f"通道 {args.lane} 以模式 {mode} 接回："
              f"generation={merge_result['lane_after']['generation']}, "
              f"active={merge_result['lane_after']['active'][:16]}…, "
              f"head_event=C#{merge_result['lane_after']['head']}")
        print(f"新编号：imprint R#1 -> C#{ledger['id_map']['imprint'][0]['current_id']}；"
              f"台账 {args.map}")
        print(f"目标库摘要：{before_sha[:16]}… -> {after_sha[:16]}…")
        print(f"报告 {args.report}")
        return 0
    except ReceiveError as exc:
        print(f"接收被拒绝：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - operator tool must report cleanly
        print(f"接收失败（合并事务已回滚，目标库未部分写入）：{exc!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
