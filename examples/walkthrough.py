"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.http import make_server
from tenontrace.sample_data import raw_example
from tenontrace.store import Store
from tenontrace.wire import digest
from examples.live_scene import LiveSource, TX_DELETE, TX_EXTRA, TX_KEY_SWAP


@contextmanager
def workbench(state):
    with make_server("127.0.0.1", 0, Store(Control(state)), quiet=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def request(base, path, data=None, *, expected=200, raw=False, headers=None):
    req_headers = dict(headers or {})
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        req_headers["Content-Type"] = "application/json"
    elif data is not None:
        req_headers["Content-Type"] = "application/vnd.sqlite3"
    try:
        response = urlopen(Request(base + path, data=data, headers=req_headers), timeout=8)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read()
        if response.status != expected:
            raise RuntimeError((path, response.status, expected, body[:1000]))
        return body if raw else json.loads(body)


def demo(base):
    return request(base, "/api/example", {})


def register(base):
    data = raw_example()
    result = request(base, "/api/cartridges", data)
    again = request(base, "/api/cartridges", data)
    rejected = request(base, "/api/cartridges", b"invalid", expected=400)
    assert result == again and result["digest"] == digest(data)
    assert rejected["error"]["code"] == "sqlite_header"
    return {"digest": result["digest"], "rows": result["catalog"]["total_rows"]}


def catalog(base):
    item = demo(base)["cartridge"]
    source = item["digest"]
    result = request(base, f"/api/cartridges/{source}")
    tables = {t["name"]: t for t in result["catalog"]["tables"]}
    preview = request(base, f"/api/cartridges/{source}/rows/ingot")
    missing = request(base, f"/api/cartridges/{source}/rows/missing", expected=400)
    assert tables["furnace"]["primary_key"] == ["cell", "epoch"]
    assert tables["ingot"]["foreign_keys"][0]["references"] == ["cell", "epoch"]
    assert preview["rows"][0][-1] == ["blob", "APM="] and preview["rows"][-1][1] == ["null", None]
    assert missing["error"]["code"] == "unknown_table"
    return {"tables": list(tables), "ingot_rows": preview["total"]}


def plan(base, mutate=None):
    draft = demo(base)["blueprint"]
    if mutate:
        mutate(draft)
    return request(base, "/api/blueprints", draft)


def freeze(base):
    entry = plan(base)
    db_plan = request(base, f"/api/blueprints/{entry['id']}")
    assert json.loads(db_plan["plan_text"]) == entry["plan"] == db_plan["plan"]
    malformed = demo(base)["blueprint"]
    malformed["targets"].pop()
    failed = request(base, "/api/blueprints", malformed, expected=400)
    assert failed["error"]["code"] == "source_coverage"
    return {"blueprint": entry["id"], "target_count": len(entry["plan"]["targets"])}


def drop_assay(draft):
    draft["targets"].pop()
    draft["omit"] = ["assay"]
    draft["targets"][0]["columns"].pop()


def impact(base):
    value = plan(base, drop_assay)["impact"]
    assert value["rows_copied"] == 7 and value["rows_omitted"] == 3
    assert value["tables"][0]["dropped_columns"] == ["note"]
    assert value["tables"][1]["casts"][0]["target"] == "mass_mg"
    return {"projected": value["rows_copied"], "excluded": value["rows_omitted"]}


def run(base, mutate=None):
    entry = plan(base, mutate)
    return request(base, f"/api/blueprints/{entry['id']}/rehearse", {})


def invalid_values(draft):
    draft["targets"][1]["columns"][3]["from"] = {"column": "batch_ref", "cast": "text_integer"}


def broken_reference(draft):
    draft["targets"][1]["columns"][2]["from"] = {"literal": 9}


def collision(draft):
    draft["targets"][1]["indexes"].append({"name": "piece_ref_uq", "columns": ["batch_ref"], "unique": True})


def rehearse(base):
    passed = run(base)
    got = request(base, f"/api/rehearsals/{passed['id']}")
    assert got == passed and passed["receipt"]["status"] == "passed"
    assert [t["rows"] for t in passed["receipt"]["tables"]] == [3, 4, 3]
    codes = []
    for mutate, code, stage in ((invalid_values, "cast_text", "copy"),
                                (collision, "target_unique", "index"),
                                (broken_reference, "foreign_key", "integrity")):
        error = run(base, mutate)["receipt"]
        assert error["status"] == "blocked" and error["candidate"] is None
        assert error["error"]["code"] == code and error["error"]["stage"] == stage, error
        codes.append(code)
    return {"rows": 10, "candidate": passed["candidate"], "blocked": codes}


def compare(base):
    left, right = run(base), run(base, drop_assay)
    value = request(base, f"/api/rehearsals/compare?left={left['id']}&right={right['id']}")
    assert value["same_source"] and not value["same_bytes"]
    states = {t["table"]: t["state"] for t in value["tables"]}
    assert states == {"assay_log": "removed", "cast_piece": "equal", "heat_cell": "changed"}
    stopped = run(base, invalid_values)
    rejection = request(base, f"/api/rehearsals/compare?left={left['id']}&right={stopped['id']}", expected=400)
    assert rejection["error"]["code"] == "comparison_blocked"
    return states


def seal(base):
    entry = run(base)
    path = f"/api/rehearsals/{entry['id']}/seal"
    exported = request(base, path, {})
    assert request(base, path, {}) == exported
    stopped = run(base, invalid_values)
    rejection = request(base, f"/api/rehearsals/{stopped['id']}/seal", {}, expected=400)
    assert rejection["error"]["code"] == "seal_blocked"
    return exported


def download(base):
    exported = seal(base)
    data = request(base, f"/api/imprints/{exported['id']}/image", raw=True)
    origin = request(base, f"/api/cartridges/{exported['certificate']['source']}/image", raw=True)
    with image_connection(data) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)
    with image_connection(origin) as db:
        assert db.execute("SELECT mass_text FROM ingot WHERE serial=401").fetchone() == ("1250",)
    assert digest(data) == exported["checksum"]
    assert digest(origin) == exported["certificate"]["source"]
    return {"source_sha256": digest(origin), "candidate_sha256": digest(data)}


def open_lane(base):
    exported = seal(base)
    source = exported["certificate"]["source"]
    lane = request(base, "/api/lanes", {"name": "pilot", "source": source})
    assert lane["generation"] == 0 and lane["active"] == source
    return exported, lane


def activate(base):
    exported, lane = open_lane(base)
    path = f"/api/lanes/{lane['name']}/activate"
    data = {"generation": lane["generation"], "imprint": exported["id"]}

    def contend():
        try:
            return request(base, path, data)
        except RuntimeError as exc:
            status = exc.args[0][1]
            if status != 409:
                raise
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = list(pool.map(lambda _: contend(), range(2)))
    assert (one is None) != (two is None)
    winner = one or two
    assert winner["generation"] == 1 and winner["active"] == exported["checksum"]
    rejected = request(base, path, {**data, "generation": 1}, expected=409)
    assert rejected["error"]["code"] == "wrong_predecessor"
    return winner


def rollback(base):
    current = activate(base)
    path = f"/api/lanes/{current['name']}/rollback"
    rejected = request(base, path, {"generation": 0}, expected=409)
    assert rejected["error"]["code"] == "stale_generation"
    value = request(base, path, {"generation": current["generation"]})
    assert value["active"] == current["origin"] and value["generation"] == 2 and value["head"] is None
    rejected = request(base, path, {"generation": 2}, expected=409)
    assert rejected["error"]["code"] == "no_predecessor"
    return value


def history(base):
    result = request(base, "/api/lanes/pilot")
    assert [event["action"] for event in result["events"]] == ["rollback", "activate"]
    assert result["events"][0]["before"] == result["events"][1]["after"]
    data = request(base, "/api/lanes/pilot/image", raw=True)
    assert digest(data) == result["lane"]["active"] == result["lane"]["origin"]
    return {"generation": result["lane"]["generation"], "steps": len(result["events"])}


def workspace(base):
    page = request(base, "/", raw=True).decode()
    js = request(base, "/static/workspace.js", raw=True).decode()
    assert 'id="register-plan"' in page and "post('example')" in js
    before = request(base, "/api/workspace")
    assert all(not records for records in before.values())
    exported, lane = open_lane(base)
    after = request(base, "/api/workspace")
    assert {key: len(rows) for key, rows in after.items()} == {
        "cartridges": 1, "blueprints": 2, "rehearsals": 2, "imprints": 1, "lanes": 1,
        "live_sessions": 0,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download, activate, rollback, history, workspace)}


def _open_live(base, live, session, *, budget):
    """登记冻结基线快照、冻结计划，再开一个绑定计划的追平会话。"""
    base_snapshot = live.freeze_snapshot()
    cartridge = request(base, "/api/cartridges", base_snapshot)
    draft = demo(base)["blueprint"]
    draft["source"] = cartridge["digest"]
    plan = request(base, "/api/blueprints", draft)
    opened = request(base, "/api/live", {"name": session, "blueprint": plan["id"], "seal_budget": budget})
    assert opened["status"] == "open" and opened["captured"] == 0 and opened["applied"] == 0
    return cartridge, plan, opened


def _capture(base, session, live, label, *, expected=200):
    snapshot = live.freeze_snapshot()
    return request(base, f"/api/live/{session}/capture", snapshot,
                   expected=expected, headers={"X-Tenon-Label": label})


def _seal(base, session, snapshot_digest, payload, *, expected=200):
    return request(base, f"/api/live/{session}/seal", payload, expected=expected,
                   headers={"X-Tenon-Snapshot": snapshot_digest})


def live_catchup(base):
    """完整追平：复合键同事务更换 + 删除，封口候选等价于尾部冻结重建。"""
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        live = LiveSource(Path(tmp) / "live.sqlite")
        cartridge, plan, _ = _open_live(base, live, "heat_live", budget=2)

        live.run(TX_KEY_SWAP)
        first = _capture(base, "heat_live", live, "key-swap")
        assert first["note"] == "applied" and first["captured_batch"] == 1
        swap = first["delta"]
        assert swap["key_swap_tables"] == ["furnace"]
        furnace = next(t for t in swap["tables"] if t["table"] == "furnace")
        ingot = next(t for t in swap["tables"] if t["table"] == "ingot")
        assert furnace["composite_key_swap"] and furnace["changed_rows"] == 2
        assert furnace["inserted"] and furnace["deleted"] and not furnace["updated"]
        # 铸件主键 serial 不变，只是引用列随炉格复合键一起移动，无悬空外键。
        assert not ingot["key_swap"] and ingot["changed_rows"] == 1
        moved = ingot["updated"][0]["after"]
        assert moved[1] == ["text", "r05"] and moved[2] == ["integer", "7"]
        assert ingot["updated"][0]["key"] == [["integer", "401"]]

        live.run(TX_DELETE)
        second = _capture(base, "heat_live", live, "delete")
        assert second["captured_batch"] == 2
        assay = next(t for t in second["delta"]["tables"] if t["table"] == "assay")
        assert len(assay["deleted"]) == 1 and assay["changed_rows"] == 1

        tail = live.freeze_snapshot()
        tail_digest = digest(tail)
        sealed = _seal(base, "heat_live", tail_digest, {})
        assert sealed["note"] == "sealed" and sealed["session"]["status"] == "sealed"
        assert sealed["within_budget"] and sealed["session"]["applied"] == 2

        # 等价性双证：封口候选与尾部快照独立重建逐表指纹一致。
        oracle = sealed["equivalence"]["oracle_rehearsal"]
        candidate = sealed["equivalence"]["candidate_rehearsal"]
        assert oracle != candidate
        sealed_rehearsal = request(base, f"/api/rehearsals/{candidate}")
        oracle_rehearsal = request(base, f"/api/rehearsals/{oracle}")
        assert sealed_rehearsal["receipt"]["tables"] == oracle_rehearsal["receipt"]["tables"]
        assert sealed_rehearsal["receipt"]["rebuilt_from"] == tail_digest

        # 候选内容核对：复合键更换、删除与 mass 合计都落在新库里。
        image = request(base, f"/api/imprints/{sealed['imprint']}/image", raw=True)
        with image_connection(image) as db:
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute("SELECT cell,epoch FROM heat_cell WHERE cell='r05'").fetchall() == [("r05", 7)]
            assert db.execute("SELECT count(*) FROM assay_log").fetchone()[0] == 2
            assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0] == 3840
        live.close()
        return {"session": "heat_live", "batches": 2, "imprint": sealed["imprint"],
                "tail": tail_digest, "equivalent": True}


def live_resume(base):
    """中断续跑：批次已落库但重建前崩溃，重放同一批快照后从该批继续。"""
    from tenontrace import live as live_mod
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        live = LiveSource(Path(tmp) / "live.sqlite")
        _open_live(base, live, "heat_resume", budget=4)

        live.run(TX_KEY_SWAP)
        live_mod.CRASH_HOOK = True
        crashed = _capture(base, "heat_resume", live, "key-swap", expected=503)
        assert crashed["error"]["code"] == "live_injected_crash"

        view = request(base, "/api/live/heat_resume")
        assert view["batches"][0]["state"] == "pending" and view["session"]["applied"] == 0

        # 用同一份快照重放：pending 批次被续跑，不产生重复批次。
        replay = _capture(base, "heat_resume", live, "key-swap-replay")
        assert replay["note"] == "snapshot_unchanged"
        assert replay["resumed"] and replay["resumed"][0]["state"] == "applied"
        view = request(base, "/api/live/heat_resume")
        assert view["session"]["applied"] == 1 and len(view["batches"]) == 1
        assert view["batches"][0]["state"] == "applied"

        # 新事务仍能接着追平。
        live.run(TX_DELETE)
        more = _capture(base, "heat_resume", live, "delete")
        assert more["captured_batch"] == 2 and more["note"] == "applied"
        live.close()
        return {"session": "heat_resume", "resumed_seq": 1, "applied": 2}


def live_budget(base):
    """超过封口预算：封口被拒，但旧库继续可写；回退后仍能用新预算会话切换。"""
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        live = LiveSource(Path(tmp) / "live.sqlite")
        _open_live(base, live, "heat_budget", budget=1)

        live.run(TX_KEY_SWAP)
        _capture(base, "heat_budget", live, "key-swap")
        live.run(TX_DELETE)
        second = _capture(base, "heat_budget", live, "delete")
        assert second["session"]["applied"] == 2

        tail_digest = digest(live.freeze_snapshot())
        rejected = _seal(base, "heat_budget", tail_digest, {}, expected=409)
        assert rejected["error"]["code"] == "live_seal_budget"
        assert rejected["error"]["details"]["applied"] == 2

        # 预算之外旧库依旧可写，且新快照可继续追平而不损坏会话。
        live.run(TX_EXTRA)
        extra = _capture(base, "heat_budget", live, "extra-write")
        assert extra["note"] == "applied" and extra["captured_batch"] == 3
        assert extra["session"]["status"] == "open"
        live.close()
        return {"session": "heat_budget", "applied": 3, "budget": 1, "rejected": "live_seal_budget"}


def live_cutover(base):
    """把封口直接接入切换入口，并演示尾部漂移会被拒绝。"""
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        live = LiveSource(Path(tmp) / "live.sqlite")
        cartridge, _, _ = _open_live(base, live, "heat_cut", budget=3)
        lane = request(base, "/api/lanes", {"name": "live_lane", "source": cartridge["digest"]})

        live.run(TX_KEY_SWAP)
        _capture(base, "heat_cut", live, "key-swap")
        live.run(TX_DELETE)
        deleted_batch = _capture(base, "heat_cut", live, "delete")
        stale_tail = deleted_batch["session"]["latest"]

        # 源库在窗口外又写了一笔；先采集登记，此时会话尾部前移。
        live.run(TX_EXTRA)
        drifted_batch = _capture(base, "heat_cut", live, "extra")
        drifted = drifted_batch["session"]["latest"]
        assert drifted != stale_tail

        # 尾部漂移：用过期尾部摘要封口，被拒；通道指针保持在原点。
        drift = _seal(base, "heat_cut", stale_tail, {"lane": "live_lane", "generation": 0}, expected=400)
        assert drift["error"]["code"] == "live_tail"
        assert drift["error"]["details"]["seen"] == stale_tail
        assert drift["error"]["details"]["expected"] == drifted
        assert request(base, "/api/lanes/live_lane")["lane"]["generation"] == 0

        # 用与当前尾部一致的快照，在封口入口内原子完成等价核验与切换。
        sealed = _seal(base, "heat_cut", drifted, {"lane": "live_lane", "generation": 0})
        checksum = request(base, f"/api/imprints/{sealed['imprint']}")["checksum"]
        assert sealed["lane"]["generation"] == 1 and sealed["lane"]["active"] == checksum
        history = request(base, "/api/lanes/live_lane")
        assert [event["action"] for event in history["events"]] == ["activate"]
        assert history["lane"]["active"] == checksum
        live.close()
        return {"lane": "live_lane", "generation": 1, "drift_rejected": "live_tail",
                "imprint": sealed["imprint"]}


def live_restart(base):
    """跨进程重启续跑：pending 批次持久化在控制库，重启服务后用同一批快照继续。"""
    from tenontrace import live as live_mod
    with TemporaryDirectory(prefix="tenon-live-") as tmp:
        state = Path(tmp) / "control.sqlite"
        live_path = Path(tmp) / "live.sqlite"

        with workbench(state) as first_base:
            live = LiveSource(live_path)
            _open_live(first_base, live, "heat_restart", budget=4)
            live.run(TX_KEY_SWAP)
            live_mod.CRASH_HOOK = True
            crash = _capture(first_base, "heat_restart", live, "key-swap", expected=503)
            assert crash["error"]["code"] == "live_injected_crash"
            snapshot = live.freeze_snapshot()
            live.close()

        # 服务进程重启，控制库与活库文件都还在。
        with workbench(state) as second_base:
            view = request(second_base, "/api/live/heat_restart")
            assert view["batches"][0]["state"] == "pending"
            replay = request(second_base, "/api/live/heat_restart/capture", snapshot,
                             headers={"X-Tenon-Label": "after-restart"})
            assert replay["note"] == "snapshot_unchanged"
            assert replay["resumed"][0]["state"] == "applied"
            view = request(second_base, "/api/live/heat_restart")
            assert view["session"]["applied"] == 1 and len(view["batches"]) == 1

            # 封口后会话拒绝再追平，保证封口不可变。
            sealed = _seal(second_base, "heat_restart", view["session"]["latest"], {})
            assert sealed["session"]["status"] == "sealed"
            refused = request(second_base, "/api/live/heat_restart/capture", snapshot, expected=400)
            assert refused["error"]["code"] == "live_sealed"
        return {"session": "heat_restart", "restarted": True, "applied": 1, "sealed": True}


LIVE_FLOWS = {f.__name__: f for f in (live_catchup, live_resume, live_restart, live_budget, live_cutover)}
FLOWS.update(LIVE_FLOWS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=FLOWS)
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            result = rollback(base) if flow == "history" else FLOWS[flow](base)
        if flow == "history":
            with workbench(state) as base:
                result = history(base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
