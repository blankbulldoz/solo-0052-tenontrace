"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import json
import time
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
from tenontrace.sample_data import field, raw_example
from tenontrace.store import Store
from tenontrace.wire import digest, encode


@contextmanager
def workbench(state, **limits):
    with make_server("127.0.0.1", 0, Store(Control(state)), quiet=True, **limits) as server:
        thread = Thread(target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def request(base, path, data=None, *, expected=200, raw=False):
    headers = {}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    elif data is not None:
        headers["Content-Type"] = "application/vnd.sqlite3"
    try:
        response = urlopen(Request(base + path, data=data, headers=headers), timeout=8)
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
    return settle(base, submit(base, entry["id"])["id"])


def submit(base, blueprint):
    queued = request(base, f"/api/blueprints/{blueprint}/rehearse", {})
    assert queued["state"] == "queued" and queued["receipt"]["status"] == "queued"
    assert queued["candidate"] is None
    return queued


def settle(base, identity, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        record = request(base, f"/api/rehearsals/{identity}")
        if record["state"] not in ("queued", "running"):
            return record
        assert time.monotonic() < deadline, f"演练 {identity} 在 {timeout}s 内未结束"
        time.sleep(0.02)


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
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


BIG_COLUMNS = 12


def big_source(rows_total=30000):
    with image_connection() as db:
        cols = ", ".join(f"c{i} TEXT" for i in range(BIG_COLUMNS))
        db.execute(f"CREATE TABLE lot (batch INTEGER, seq INTEGER, {cols},"
                   " PRIMARY KEY (batch, seq)) WITHOUT ROWID")
        rows = [(b, s) for b in range(rows_total // 100) for s in range(100)]
        db.executemany(f"INSERT INTO lot VALUES ({','.join('?' * (2 + BIG_COLUMNS))})",
                       [(b, s, *[str((b * 100 + s + i) % 5000) for i in range(BIG_COLUMNS)]) for b, s in rows])
        return db.serialize()


def big_blueprint(source):
    columns = [field("batch", "INTEGER"), field("seq", "INTEGER"),
               field("mass_mg", "INTEGER", "c0", cast="text_integer")]
    columns += [field(f"c{i}", "TEXT") for i in range(1, BIG_COLUMNS)]
    return {"source": source, "title": "大库重建", "targets": [
        {"name": "lot_t", "source": "lot", "key": ["batch", "seq"], "columns": columns}]}


def queue_mix(base):
    big = request(base, "/api/cartridges", big_source())
    big_plan = request(base, "/api/blueprints", big_blueprint(big["digest"]))
    small_plan = plan(base)
    failing_plan = plan(base, broken_reference)
    # 一个长时间构建、一个最终外键检查失败的演练和几个很小的演练一起提交
    long_build = submit(base, big_plan["id"])
    failing = submit(base, failing_plan["id"])
    smalls = [submit(base, small_plan["id"]) for _ in range(3)]
    done_small = [settle(base, item["id"]) for item in smalls]
    failed = settle(base, failing["id"])
    # 小任务全部结束时大任务仍在执行，不会被一直推迟
    midway = request(base, f"/api/rehearsals/{long_build['id']}")
    assert midway["state"] == "running", midway
    # 外键失败只登记阻塞凭证，不能封存
    assert failed["state"] == "done" and failed["receipt"]["status"] == "blocked"
    assert failed["receipt"]["error"]["code"] == "foreign_key" and failed["candidate"] is None
    rejection = request(base, f"/api/rehearsals/{failed['id']}/seal", {}, expected=400)
    assert rejection["error"]["code"] == "seal_blocked"
    # 同计划的不同请求各自独立核对凭证
    first, second = done_small[0], done_small[1]
    assert first["id"] != second["id"] and first["receipt"] == second["receipt"]
    frozen = request(base, f"/api/blueprints/{small_plan['id']}")
    assert first["receipt"]["plan_sha256"] == digest(encode(frozen["plan"]).encode())
    for item in (first, second):
        sealed = request(base, f"/api/rehearsals/{item['id']}/seal", {})
        data = request(base, f"/api/imprints/{sealed['id']}/image", raw=True)
        assert digest(data) == sealed["checksum"] == item["receipt"]["candidate"]
    assert all(item["receipt"]["status"] == "passed" for item in done_small)
    # 服务资源上限与排队任务取消（独立的小队列服务）
    with TemporaryDirectory(prefix="tenon-limits-") as tmp:
        with workbench(Path(tmp) / "control.sqlite", workers=1, queue_limit=2) as capped:
            heavy = request(capped, "/api/cartridges", big_source())
            capped_plan = request(capped, "/api/blueprints", big_blueprint(heavy["digest"]))
            occupy = submit(capped, capped_plan["id"])
            waiting = submit(capped, capped_plan["id"])
            overflow = request(capped, f"/api/blueprints/{capped_plan['id']}/rehearse", {}, expected=429)
            assert overflow["error"]["code"] == "queue_full"
            cancelled = request(capped, f"/api/rehearsals/{waiting['id']}/cancel", {})
            assert cancelled["state"] == "cancelled" and cancelled["receipt"]["status"] == "cancelled"
            assert cancelled["candidate"] is None
            for target, status in ((waiting["id"], 409), (occupy["id"], 409)):
                again = request(capped, f"/api/rehearsals/{target}/cancel", {}, expected=status)
                assert again["error"]["code"] == "cancel_state"
            rejection = request(capped, f"/api/rehearsals/{waiting['id']}/seal", {}, expected=400)
            assert rejection["error"]["code"] == "seal_blocked"
            assert settle(capped, occupy["id"])["receipt"]["status"] == "passed"
            listed = request(capped, "/api/workspace")
            states = {row["id"]: row["state"] for row in listed["rehearsals"]}
            assert states[waiting["id"]] == "cancelled" and states[occupy["id"]] == "done"
            assert listed["imprints"] == []
    # 大任务完成后，再留下一个未完成的演练给重启
    assert settle(base, long_build["id"])["receipt"]["status"] == "passed"
    submit(base, big_plan["id"])
    return {"blueprint": big_plan["id"]}


def queue_restart(base):
    listed = request(base, "/api/workspace")
    rehearsals = list(listed["rehearsals"])
    interrupted = [row for row in rehearsals if row["state"] == "interrupted"]
    assert len(interrupted) == 1 and interrupted[0]["status"] == "interrupted"
    leftover = interrupted[0]
    done = [row for row in rehearsals if row["state"] == "done"]
    assert {row["status"] for row in done} == {"passed", "blocked"}
    # 重启前未完成的工作不能冒出封存候选
    record = request(base, f"/api/rehearsals/{leftover['id']}")
    assert record["candidate"] is None and record["receipt"]["candidate"] is None
    rejection = request(base, f"/api/rehearsals/{leftover['id']}/seal", {}, expected=400)
    assert rejection["error"]["code"] == "seal_blocked"
    # 重启后同一计划可重新演练并完成封存
    rerun = settle(base, submit(base, leftover["blueprint"])["id"])
    assert rerun["state"] == "done" and rerun["receipt"]["status"] == "passed"
    sealed = request(base, f"/api/rehearsals/{rerun['id']}/seal", {})
    data = request(base, f"/api/imprints/{sealed['id']}/image", raw=True)
    assert digest(data) == sealed["checksum"] == rerun["receipt"]["candidate"]
    imprints = request(base, "/api/workspace")["imprints"]
    assert len(imprints) == 3
    return {"interrupted": len(interrupted), "done": len(done), "imprints": len(imprints), "rerun": rerun["id"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                 activate, rollback, workspace)}
RESTART = {"history": (rollback, history), "queue": (queue_mix, queue_restart)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=sorted(FLOWS.keys() | RESTART.keys()))
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
        state = Path(tmp) / "control.sqlite"
        if flow in RESTART:
            before, after = RESTART[flow]
            with workbench(state) as base:
                before(base)
            with workbench(state) as base:
                result = after(base)
        else:
            with workbench(state) as base:
                result = FLOWS[flow](base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
