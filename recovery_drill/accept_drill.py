#!/usr/bin/env python3
"""独立部署实跑验收：把接收后的工位库部署为一个全新的 TenonTrace 进程，
通过真实 HTTP 接口逐项核对演习要求的四类证据，并沿恢复链执行一次回退。

核对清单（每项写入 acceptance/evidence.json 与 ACCEPTANCE_REPORT.md）：
  A. 服务与工作区可读；两条通道都在。
  B. 恢复后可读的指针：cast_night 第 1 代指针 = 恢复点撤销候选 VR，
     事件链 activate(D0 -> VR, imprint 新编号) 完整。
  C. 编号对应：台账 R#1 -> C#3；目标库原 C#1 仍是 VC1（同号不同制品未被覆盖）；
     重铸证书的 rehearsal/blueprint 指向新编号且哈希自洽；R/C 计划标题对应。
  D. 字节摘要：经 /api/lanes/cast_night/image 与 /api/imprints/3/image
     下载的字节 SHA-256 = VR，且与恢复点副本 image 表 BLOB、接收后工位库 BLOB
     三方一致；共用来源 D0、保留通道 VC1/VC2 同样核对；候选库可用应用引擎打开。
  E. 沿恢复链回退：POST cast_night/rollback {generation:1} -> 第 2 代恢复 D0，
     履历保留 activate+rollback 两条；重复回退得到 409 no_predecessor。
  F. 另一通道保住：cast_day 仍在第 3 代指向 VC2、三条履历完整；对其回退成功
     （第 4 代回 D0）并可再次切换回 VC2（第 5 代），交付与回退能力均在。
  G. 控制库 integrity_check / foreign_key_check 干净；服务日志无 Traceback。

用法：python3 recovery_drill/accept_drill.py [--port 8749]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import drill_lib as L
from tenontrace.engine import image_connection


class Acceptance:
    def __init__(self, port: int):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.checks: list[dict] = []
        self.downloads: dict[str, dict] = {}
        self.proc: subprocess.Popen | None = None
        self.log_handle = None
        self.scenario = L.read_json(L.SCENARIO_JSON)
        self.mapdoc = L.read_json(L.MAP_JSON)
        # Convenience digest handles from scenario index.
        self.D0 = self.scenario["shared_source"]["digest"]
        self.VR = self.scenario["artifacts"]["R_imprint_1_revoked"]["checksum"]
        self.DR2 = self.scenario["artifacts"]["R_imprint_2_recovery_day"]["checksum"]
        self.VC1 = self.scenario["artifacts"]["C_imprint_1_day_v1"]["checksum"]
        self.VC2 = self.scenario["artifacts"]["C_imprint_2_day_v2_current"]["checksum"]
        imp_map = {row["recovery_id"]: row for row in self.mapdoc["id_map"]["imprint"]}
        bp_map = {row["recovery_id"]: row for row in self.mapdoc["id_map"]["blueprint"]}
        rp_map = {row["recovery_id"]: row for row in self.mapdoc["id_map"]["rehearsal"]}
        ev_map = {row["recovery_id"]: row for row in self.mapdoc["id_map"]["lane_event"]}
        self.NEW_IMPRINT = imp_map[1]["current_id"]
        self.NEW_BLUEPRINT = bp_map[1]["current_id"]
        self.NEW_REHEARSAL = rp_map[1]["current_id"]
        self.NEW_EVENT = ev_map[1]["current_id"]

    # -- reporting -------------------------------------------------------------
    def check(self, cid: str, title: str, fn):
        try:
            detail = fn() or {}
            ok = bool(detail.pop("_ok", True)) if isinstance(detail, dict) else True
            record = {"id": cid, "title": title, "ok": ok, "detail": detail}
            print(f"[{'PASS' if ok else 'FAIL'}] {cid}  {title}")
        except AssertionError as exc:
            record = {"id": cid, "title": title, "ok": False, "error": f"assert: {exc}"}
            print(f"[FAIL] {cid}  {title} :: {exc}")
        except Exception as exc:  # noqa: BLE001
            record = {"id": cid, "title": title, "ok": False,
                      "error": f"{type(exc).__name__}: {exc!r}"}
            print(f"[FAIL] {cid}  {title} :: {type(exc).__name__}: {exc}")
        self.checks.append(record)
        return record["ok"]

    # -- HTTP helpers ----------------------------------------------------------
    def get_json(self, path: str):
        status, body, _ = L.http_request(self.base, path, timeout=20)
        assert status == 200, f"GET {path} -> {status}: {body[:300]!r}"
        return body

    def post_json(self, path: str, payload: dict, expected: int = 200):
        status, body, _ = L.http_request(self.base, path, payload, expected=expected, timeout=20)
        return status, body

    def download(self, path: str, filename: str) -> bytes:
        status, data, meta = L.http_request(self.base, path, raw=True, timeout=30)
        assert status == 200, f"GET {path} download -> {status}"
        L.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        out = L.DOWNLOAD_DIR / filename
        out.write_bytes(data)
        digest = L.sha256_bytes(data)
        self.downloads[filename] = {"path": str(out.relative_to(L.DRILL_DIR)),
                                     "bytes": len(data), "sha256": digest,
                                     "etag": (meta.get("etag") or "").strip('"')}
        return data

    # -- deployment lifecycle --------------------------------------------------
    def deploy(self):
        L.DEPLOY_DIR.mkdir(parents=True, exist_ok=True)
        L.DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        # Fresh independent deployment database = backup of the received workstation DB.
        L.backup_database(L.WORKSTATION_DB, L.DEPLOY_DB)
        if L.SERVER_LOG.exists():
            L.SERVER_LOG.unlink()
        env = dict(os.environ)
        env["PYTHONPATH"] = str(L.REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        self.log_handle = open(L.SERVER_LOG, "wb")
        cmd = [sys.executable, "-m", "tenontrace", "--port", str(self.port),
               "--state", str(L.DEPLOY_DB)]
        self.cmd = cmd
        self.proc = subprocess.Popen(cmd, cwd=str(L.REPO_ROOT), env=env,
                                     stdout=self.log_handle, stderr=subprocess.STDOUT)
        L.wait_ready(self.base, timeout=40)
        print(f"独立部署已启动：pid={self.proc.pid}  {self.base}  state={L.DEPLOY_DB}")

    def teardown(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=12)
        if self.log_handle is not None:
            self.log_handle.close()

    # -- the acceptance checks -------------------------------------------------
    def run_checks(self):
        A = self

        def c_health():
            ws = A.get_json("/api/workspace")
            lane_names = [row["name"] for row in ws["lanes"]]
            assert L.LANE_RECOVER in lane_names, lane_names
            assert L.LANE_KEEP in lane_names, lane_names
            assert len(ws["imprints"]) == 3, ws["imprints"]
            assert len(ws["blueprints"]) == 3 and len(ws["rehearsals"]) == 3
            return {"lanes": lane_names,
                    "counts": {k: len(ws[k]) for k in
                               ("cartridges", "blueprints", "rehearsals", "imprints", "lanes")}}
        A.check("A1", "独立部署工作区可读，两条通道与三条封存均在", c_health)

        def c_pointer():
            hist = A.get_json(f"/api/lanes/{L.LANE_RECOVER}")
            lane, events = hist["lane"], hist["events"]
            assert lane["generation"] == 1, lane
            assert lane["active"] == A.VR, lane["active"]
            assert lane["origin"] == A.D0
            assert lane["head"] == A.NEW_EVENT, (lane["head"], A.NEW_EVENT)
            assert len(events) == 1, events
            e = events[0]
            assert e["id"] == A.NEW_EVENT
            assert (e["generation"], e["action"]) == (1, "activate")
            assert e["before"] == A.D0 and e["after"] == A.VR
            assert e["imprint"] == A.NEW_IMPRINT and e["previous_head"] is None
            return {"lane": lane, "only_event": {k: e[k] for k in
                    ("id", "generation", "action", "before", "after", "imprint", "previous_head")}}
        A.check("B1", "恢复后可读指针：cast_night 第1代指向恢复点撤销候选 VR，事件链完整", c_pointer)

        def c_cert_chain():
            imp = A.get_json(f"/api/imprints/{A.NEW_IMPRINT}")
            assert imp["id"] == A.NEW_IMPRINT
            assert imp["checksum"] == A.VR
            assert imp["rehearsal"] == A.NEW_REHEARSAL
            cert = imp["certificate"]
            assert cert["status"] == "passed"
            assert cert["source"] == A.D0
            assert cert["rehearsal"] == A.NEW_REHEARSAL
            assert cert["blueprint"] == A.NEW_BLUEPRINT
            bp = A.get_json(f"/api/blueprints/{A.NEW_BLUEPRINT}")
            title = json.loads(bp["plan_text"])["title"]
            expected_title = A.scenario["artifacts"]["R_imprint_1_revoked"]["plan_title"]
            assert title == expected_title, (title, expected_title)
            # Certificate hash must verify with the reminted ids.
            body = {k: v for k, v in cert.items() if k != "certificate_sha256"}
            recomputed = L.sha256_bytes(L.canonical_encode(body).encode())
            assert recomputed == cert["certificate_sha256"], "reminted certificate hash mismatch"
            return {"new_imprint": A.NEW_IMPRINT, "new_rehearsal": A.NEW_REHEARSAL,
                    "new_blueprint": A.NEW_BLUEPRINT, "plan_title": title,
                    "certificate_sha256": cert["certificate_sha256"]}
        A.check("C1", "编号对应：台账 R#1→C#3，证书编号重铸且哈希自洽，计划标题为撤销候选链", c_cert_chain)

        def c_collision():
            c1 = A.get_json("/api/imprints/1")
            assert c1["checksum"] == A.VC1, c1["checksum"]
            assert c1["checksum"] != A.VR
            bp1 = A.get_json("/api/blueprints/1")
            title1 = json.loads(bp1["plan_text"])["title"]
            assert title1 == A.scenario["artifacts"]["C_imprint_1_day_v1"]["plan_title"]
            collision = next(c for c in A.mapdoc["same_number_collisions"]
                             if c["table"] == "imprint" and c["recovery_id"] == 1)
            assert collision["target_same_number_checksum"] == A.VC1
            assert collision["same_artifact"] is False
            assert A.NEW_IMPRINT == 3 and A.NEW_IMPRINT != 1
            return {"target_imprint_1": c1["checksum"], "target_blueprint_1_title": title1,
                    "ledger_collision": collision}
        A.check("C2", "同号异制品未被覆盖：目标 C#1 仍是 VC1（白班v1），R#1=VR 落到新编号 C#3", c_collision)

        def c_digest_pointer():
            data = A.download(f"/api/lanes/{L.LANE_RECOVER}/image",
                              "recovered-cast_night-pointer.sqlite")
            h = L.sha256_bytes(data)
            assert h == A.VR, h
            dl = A.downloads["recovered-cast_night-pointer.sqlite"]
            assert dl["etag"].strip('"') == A.VR
            return {"sha256": h, "bytes": len(data), "etag_matches": True}
        A.check("D1", "字节摘要：恢复后通道当前指针下载字节 = 恢复点 VR", c_digest_pointer)

        def c_digest_imprint_and_crosscopy():
            data = A.download(f"/api/imprints/{A.NEW_IMPRINT}/image",
                              f"recovered-imprint-{A.NEW_IMPRINT}.sqlite")
            assert L.sha256_bytes(data) == A.VR
            pointer = L.DOWNLOAD_DIR / "recovered-cast_night-pointer.sqlite"
            assert data == pointer.read_bytes(), "lane image and imprint image differ"
            r_blob = L.image_blob(L.COPY_R, A.VR)
            w_blob = L.image_blob(L.WORKSTATION_DB, A.VR)
            d_blob = L.image_blob(L.DEPLOY_DB, A.VR)
            assert data == r_blob == w_blob == d_blob, "VR bytes not identical across copies"
            return {"download_sha256": A.VR,
                    "triple_copy_identical": True,
                    "sources": ["http_download", "recovery_point_image_table",
                                "received_workstation_image_table",
                                "deploy_image_table"]}
        A.check("D2", "字节摘要：封存下载与恢复点/接收库/部署库 image BLOB 四方一致",
                c_digest_imprint_and_crosscopy)

        def c_digest_source():
            data = A.download(f"/api/cartridges/{A.D0}/image", "shared-source-D0.sqlite")
            assert L.sha256_bytes(data) == A.D0
            r_src = L.image_blob(L.COPY_R, A.D0)
            c_src = L.image_blob(L.COPY_C, A.D0)
            assert data == r_src == c_src
            return {"sha256": A.D0, "bytes": len(data), "R_C_copies_identical": True}
        A.check("D3", "字节摘要：两条通道共用的来源镜像 D0 下载与两份副本一致", c_digest_source)

        def c_keep_digests():
            cur = A.download(f"/api/lanes/{L.LANE_KEEP}/image", "keep-cast_day-current-VC2.sqlite")
            assert L.sha256_bytes(cur) == A.VC2
            i2 = A.download("/api/imprints/2/image", "keep-imprint-2-VC2.sqlite")
            assert L.sha256_bytes(i2) == A.VC2 and i2 == cur
            i1 = A.download("/api/imprints/1/image", "keep-imprint-1-VC1.sqlite")
            assert L.sha256_bytes(i1) == A.VC1
            assert cur == L.image_blob(L.COPY_C, A.VC2)
            assert i1 == L.image_blob(L.COPY_C, A.VC1)
            return {"keep_current_VC2": A.VC2, "keep_v1_VC1": A.VC1,
                    "matches_current_copy": True}
        A.check("D4", "字节摘要：保留通道 cast_day 的 VC1/VC2 交付字节与当前副本一致", c_keep_digests)

        def c_candidates_readable():
            vr_data = (L.DOWNLOAD_DIR / "recovered-imprint-3.sqlite").read_bytes()
            with image_connection(vr_data) as db:
                ic = db.execute("PRAGMA integrity_check").fetchone()[0]
                assert ic == "ok", ic
                cols = [r[1] for r in db.execute("PRAGMA table_info(cast_piece)")]
                assert "revoke_tag" in cols, cols
                tag = db.execute("SELECT DISTINCT revoke_tag FROM cast_piece").fetchone()[0]
                assert tag == "NIGHT-REVOKE-R053", tag
                n = db.execute("SELECT COUNT(*) FROM cast_piece").fetchone()[0]
                assert n == 4, n
            vc2_data = (L.DOWNLOAD_DIR / "keep-imprint-2-VC2.sqlite").read_bytes()
            with image_connection(vc2_data) as db:
                assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                vals = [r[0] for r in db.execute("SELECT mass_text FROM cast_piece ORDER BY serial")]
                assert vals == ["1250", "1500", "990", "100"], vals
            return {"VR_candidate": "readable STRICT candidate with revoke_tag=NIGHT-REVOKE-R053, 4 rows",
                    "VC2_candidate": "readable with preserved mass_text "
                                     "['1250','1500','990','100']"}
        A.check("D5", "制品可读性：恢复候选 VR 与保留候选 VC2 均为可打开、完整性正常的 SQLite 库",
                c_candidates_readable)

        def c_keep_chain():
            hist = A.get_json(f"/api/lanes/{L.LANE_KEEP}")
            lane, events = hist["lane"], hist["events"]
            assert lane["generation"] == 3 and lane["active"] == A.VC2 and lane["origin"] == A.D0
            seq = [(e["generation"], e["action"]) for e in events]
            assert seq == [(3, "activate"), (2, "rollback"), (1, "activate")], seq
            assert events[0]["after"] == A.VC2 and events[0]["imprint"] == 2
            assert events[1]["before"] == A.VC1 and events[1]["after"] == A.D0
            assert events[1]["imprint"] == 1 and events[1]["previous_head"] == events[2]["id"]
            assert events[2]["after"] == A.VC1 and events[2]["imprint"] == 1
            return {"lane": {"generation": lane["generation"], "active": lane["active"],
                             "head": lane["head"]}, "event_sequence": seq}
        A.check("E0", "保留通道链未受接收影响：cast_day 第3代指针=VC2，三条履历及前驱链接完整",
                c_keep_chain)

        def c_rollback_recovered():
            status, body = A.post_json(f"/api/lanes/{L.LANE_RECOVER}/rollback",
                                       {"generation": 1}, expected=200)
            lane = body
            assert lane["generation"] == 2, lane
            assert lane["active"] == A.D0 and lane["origin"] == A.D0
            assert lane["head"] is None, lane
            hist = A.get_json(f"/api/lanes/{L.LANE_RECOVER}")
            events = hist["events"]
            assert len(events) == 2, events
            rb, act = events[0], events[1]
            assert rb["generation"] == 2 and rb["action"] == "rollback"
            assert rb["before"] == A.VR and rb["after"] == A.D0
            assert rb["imprint"] == A.NEW_IMPRINT
            assert rb["previous_head"] == A.NEW_EVENT
            assert act["id"] == A.NEW_EVENT and act["action"] == "activate"
            data = A.download(f"/api/lanes/{L.LANE_RECOVER}/image",
                              "after-rollback-cast_night-source-D0.sqlite")
            assert L.sha256_bytes(data) == A.D0
            # At origin now: another rollback must be rejected by the app state machine.
            st2, err2 = A.post_json(f"/api/lanes/{L.LANE_RECOVER}/rollback",
                                    {"generation": 2}, expected=409)
            assert err2["error"]["code"] == "no_predecessor", err2
            # Stale generation is rejected too.
            st3, err3 = A.post_json(f"/api/lanes/{L.LANE_RECOVER}/rollback",
                                    {"generation": 99}, expected=409)
            assert err3["error"]["code"] == "stale_generation", err3
            return {"rollback_response": {"generation": lane["generation"],
                                          "active": lane["active"], "head": lane["head"]},
                    "history_actions_desc": [e["action"] for e in events],
                    "image_after_rollback_sha256": L.sha256_bytes(data),
                    "second_rollback": err2["error"]["code"],
                    "stale_rollback": err3["error"]["code"]}
        A.check("F1", "沿恢复链回退：cast_night 第1代→第2代恢复 D0，两条履历保留，重复/过期回退被拒",
                c_rollback_recovered)

        def c_keep_rollback():
            st, body = A.post_json(f"/api/lanes/{L.LANE_KEEP}/rollback",
                                   {"generation": 3}, expected=200)
            assert body["generation"] == 4 and body["active"] == A.D0 and body["head"] is None, body
            hist = A.get_json(f"/api/lanes/{L.LANE_KEEP}")
            assert len(hist["events"]) == 4
            newest = hist["events"][0]
            assert newest["generation"] == 4 and newest["action"] == "rollback"
            assert newest["before"] == A.VC2 and newest["after"] == A.D0
            # Re-deliver the latest delivery through the same chain to prove the
            # kept lane remains fully operational after the reception.
            st2, act2 = A.post_json(f"/api/lanes/{L.LANE_KEEP}/activate",
                                    {"generation": 4, "imprint": 2}, expected=200)
            assert act2["generation"] == 5 and act2["active"] == A.VC2 and act2["head"] is not None
            data = A.download(f"/api/lanes/{L.LANE_KEEP}/image",
                              "final-cast_day-VC2-redelivered.sqlite")
            assert L.sha256_bytes(data) == A.VC2
            return {"rollback_to": A.D0, "rollback_generation": 4,
                    "reactivate_generation": 5, "final_pointer": A.VC2}
        A.check("F2", "另一通道回退能力保住：cast_day 回退成功并可沿链重新切换回当前交付 VC2",
                c_keep_rollback)

    def post_checks(self):
        """Checks that need the server stopped (direct control-DB verification)."""
        def c_db_integrity():
            results = {}
            for label, path in (("received_workstation", L.WORKSTATION_DB),
                                ("independent_deployment", L.DEPLOY_DB)):
                db = L.connect_rw(path)
                try:
                    ic = db.execute("PRAGMA integrity_check").fetchone()[0]
                    fk = db.execute("PRAGMA foreign_key_check").fetchall()
                    results[label] = {"integrity_check": ic, "foreign_key_violations": len(fk)}
                    assert ic == "ok" and not fk, (label, ic, fk)
                finally:
                    db.close()
            # Final persisted lane states in the independent deployment.
            db = L.connect_ro(L.DEPLOY_DB)
            try:
                final_lanes = [dict(r) for r in db.execute(
                    "SELECT name,generation,active,head FROM lane ORDER BY name")]
            finally:
                db.close()
            by_name = {r["name"]: r for r in final_lanes}
            assert by_name[L.LANE_RECOVER]["generation"] == 2
            assert by_name[L.LANE_RECOVER]["active"] == self.D0
            assert by_name[L.LANE_KEEP]["generation"] == 5
            assert by_name[L.LANE_KEEP]["active"] == self.VC2
            return {"databases": results, "final_lanes": final_lanes}
        self.check("G1", "控制库完整性与外键干净；回退后最终指针持久化正确", c_db_integrity)

        def c_log():
            text = L.SERVER_LOG.read_text(encoding="utf-8", errors="replace") if L.SERVER_LOG.exists() else ""
            assert "Traceback (most recent call last)" not in text
            assert "Unhandled request" not in text
            return {"server_log_bytes": len(text), "tracebacks": 0, "unhandled_500": 0}
        self.check("G2", "独立部署服务日志无未处理异常", c_log)

    def write_reports(self, started_at: str) -> bool:
        ok = all(c["ok"] for c in self.checks)
        evidence = {
            "schema": "tenontrace-recovery-acceptance/1",
            "ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "started_at_utc": started_at,
            "overall_ok": ok,
            "deployment": {
                "kind": "independent subprocess: python3 -m tenontrace",
                "command": self.cmd,
                "cwd": str(L.REPO_ROOT),
                "base_url": self.base,
                "pid": self.proc.pid if self.proc else None,
                "state_db": str(L.DEPLOY_DB),
                "server_log": str(L.SERVER_LOG.relative_to(L.DRILL_DIR)),
            },
            "inputs": {
                "scenario": str(L.SCENARIO_JSON.relative_to(L.DRILL_DIR)),
                "numbering_map": str(L.MAP_JSON.relative_to(L.DRILL_DIR)),
                "recovery_copy": str(L.COPY_R.relative_to(L.DRILL_DIR)),
                "current_copy": str(L.COPY_C.relative_to(L.DRILL_DIR)),
                "received_workstation": str(L.WORKSTATION_DB.relative_to(L.DRILL_DIR)),
            },
            "digests": {"shared_source_D0": self.D0,
                        "recovered_revoked_VR": self.VR,
                        "recovery_keep_DR2": self.DR2,
                        "current_keep_v1_VC1": self.VC1,
                        "current_keep_v2_VC2": self.VC2},
            "numbering": {"recovered_imprint": f"R#1 -> C#{self.NEW_IMPRINT}",
                          "recovered_blueprint": f"R#1 -> C#{self.NEW_BLUEPRINT}",
                          "recovered_rehearsal": f"R#1 -> C#{self.NEW_REHEARSAL}",
                          "recovered_event": f"R#1 -> C#{self.NEW_EVENT}",
                          "untouched_target_imprints": {"C#1": self.VC1, "C#2": self.VC2}},
            "downloads": self.downloads,
            "checks": self.checks,
        }
        L.write_json(L.EVIDENCE_JSON, evidence)

        lines = [
            "# 恢复演习独立部署验收报告",
            "",
            f"- 运行时间（UTC）：{evidence['ran_at_utc']}",
            f"- 部署方式：独立进程 `{ ' '.join(self.cmd) }`",
            f"- 验收地址：{self.base}（state=`{L.DEPLOY_DB.relative_to(L.DRILL_DIR)}`，接收后工位库的备份部署）",
            f"- 总体结论：**{'全部通过 ✅' if ok else '存在失败 ❌'}**（{sum(1 for c in self.checks if c['ok'])}/{len(self.checks)} 项）",
            "",
            "## 关键摘要",
            "",
            f"- 共用镜像 D0：`{self.D0}`",
            f"- 指定通道 `{L.LANE_RECOVER}` 恢复点候选 VR（R#1，后来撤销）：`{self.VR}` → 目标新编号 **C#{self.NEW_IMPRINT}**",
            f"- 同号碰撞：目标库 C#1 = VC1 `{self.VC1}`（白班 v1，保持不动）；R#1 = VR 落到 C#{self.NEW_IMPRINT}",
            f"- 保留通道 `{L.LANE_KEEP}` 当前交付 VC2（C#2）：`{self.VC2}`，接收后仍在第 3 代；验收中完成回退（→D0，第4代）与重新切换（→VC2，第5代）",
            "- 恢复链回退：cast_night 以 generation=1 回退 → 第 2 代指针恢复 D0，activate/rollback 两条履历均保留；重复回退返回 409 `no_predecessor`。",
            "",
            "## 逐项核对",
            "",
            "| 编号 | 核对项 | 结果 |",
            "| --- | --- | --- |",
        ]
        for c in self.checks:
            lines.append(f"| {c['id']} | {c['title']} | {'✅ PASS' if c['ok'] else '❌ FAIL'} |")
        lines += ["", "## 证据文件", "",
                  f"- 机器可读证据：`{L.EVIDENCE_JSON.relative_to(L.DRILL_DIR)}`",
                  f"- 服务日志：`{L.SERVER_LOG.relative_to(L.DRILL_DIR)}`",
                  "- 下载制品（字节摘要三方核对）：`recovery_drill/acceptance/downloads/`",
                  f"- 编号对应台账：`{L.MAP_JSON.relative_to(L.DRILL_DIR)}`",
                  "",
        ]
        L.ACCEPTANCE_MD.write_text("\n".join(lines), encoding="utf-8")
        return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=0, help="独立部署端口（默认自动选择）")
    args = parser.parse_args(argv)
    port = args.port or L.free_port()

    if not L.WORKSTATION_DB.exists():
        print(f"缺少接收后的工位库 {L.WORKSTATION_DB}，请先运行 receive_lane.py。", file=sys.stderr)
        return 2
    if not L.MAP_JSON.exists():
        print(f"缺少编号台账 {L.MAP_JSON}，请先运行 receive_lane.py。", file=sys.stderr)
        return 2

    acc = Acceptance(port)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    exit_code = 0
    try:
        acc.deploy()
        acc.run_checks()
    except Exception as exc:  # noqa: BLE001
        print(f"验收 harness 异常：{type(exc).__name__}: {exc!r}", file=sys.stderr)
        acc.checks.append({"id": "Z0", "title": "验收 harness 自身运行", "ok": False,
                           "error": f"{type(exc).__name__}: {exc!r}"})
        exit_code = 1
    finally:
        acc.teardown()
        try:
            acc.post_checks()
        except Exception as exc:  # noqa: BLE001
            print(f"后置核对异常：{exc!r}", file=sys.stderr)
            exit_code = 1
    ok = acc.write_reports(started)
    print(f"\n验收结果：{'ALL PASS' if ok else 'HAS FAILURES'} "
          f"({sum(1 for c in acc.checks if c['ok'])}/{len(acc.checks)})")
    print(f"证据：{L.EVIDENCE_JSON}")
    print(f"报告：{L.ACCEPTANCE_MD}")
    return 0 if ok and exit_code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
