"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace import lanes
from tenontrace.control import Control
from tenontrace.control_schema import repair_attention
from tenontrace.engine import image_connection
from tenontrace.http import make_server
from tenontrace.sample_data import raw_example
from tenontrace.store import Store
from tenontrace.wire import digest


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
    assert all(not records for key, records in before.items() if key != "schema")
    exported, lane = open_lane(base)
    after = request(base, "/api/workspace")
    assert {key: len(rows) for key, rows in after.items() if key != "schema"} == {
        "cartridges": 1, "blueprints": 2, "rehearsals": 2, "imprints": 1, "lanes": 1,
    }
    assert after["schema"]["version"] == 2 and after["schema"]["state"] == "current"
    return {"lists": [key for key in after if key != "schema"], "imprint": exported["id"],
            "lane": lane["name"], "schema": after["schema"]["state"]}


LEGACY_DDL = ["""
CREATE TABLE lane_event (
    id INTEGER PRIMARY KEY,
    lane TEXT NOT NULL REFERENCES lane(name),
    generation INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('activate','rollback')),
    before TEXT NOT NULL REFERENCES image(digest),
    after TEXT NOT NULL REFERENCES image(digest),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    previous_head INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (lane, generation)
);
""", """
CREATE TABLE lane (
    name TEXT PRIMARY KEY,
    origin TEXT NOT NULL REFERENCES cartridge(digest),
    active TEXT NOT NULL REFERENCES image(digest),
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    head INTEGER REFERENCES lane_event(id)
);
"""]


def legacy_library(state):
    """Write a genuine version-1 control library: two lanes, shared image,
    imprinted candidate, rollback history and an unsealed rehearsal."""
    from tenontrace import blueprints, imprints, lanes, rehearsal, sample_data
    control = Control(state)
    store = Store(control)
    sample = sample_data.load_example(store)
    source = sample["cartridge"]["digest"]
    entry = blueprints.prepare(store, sample["blueprint"])
    passed = rehearsal.execute(store, entry["id"])
    sealed = imprints.seal(store, passed["id"])
    lanes.create(store, {"name": "pilot", "source": source})
    lanes.activate(store, "pilot", {"generation": 0, "imprint": sealed["id"]})
    lanes.rollback(store, "pilot", {"generation": 1})
    lanes.activate(store, "pilot", {"generation": 2, "imprint": sealed["id"]})
    lanes.rollback(store, "pilot", {"generation": 3})
    lanes.create(store, {"name": "spare", "source": source})
    stopped = rehearsal.execute(store, entry["id"])
    legacy_layout(state)
    db = sqlite3.connect(state, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        newest = db.execute("SELECT max(id) FROM lane_event WHERE lane='pilot'").fetchone()[0]
        db.execute("UPDATE lane SET head=?, generation=0 WHERE name='spare'", (newest,))
        db.execute("UPDATE lane_event SET previous_head=999 WHERE id=?", (newest,))
        db.execute("COMMIT")
    finally:
        db.close()
    return {**legacy_facts(state), "source": source, "candidate": sealed["checksum"],
            "sealed": sealed["id"], "unsealed_rehearsal": stopped["id"], "blueprint": entry["id"]}


def legacy_layout(state):
    """Convert the fresh library to the historical relation layout in place."""
    db = sqlite3.connect(state, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("ALTER TABLE lane_event RENAME TO lane_event_v2")
        db.execute("ALTER TABLE lane RENAME TO lane_v2")
        for ddl in LEGACY_DDL:
            db.execute(ddl)
        db.execute("INSERT INTO lane_event(id,lane,generation,action,before,after,imprint,previous_head,created) "
                   "SELECT id,lane,generation,action,before,after,imprint,previous_head,created "
                   "FROM lane_event_v2 ORDER BY id")
        db.execute("INSERT INTO lane SELECT * FROM lane_v2")
        db.execute("DROP TABLE lane_event_v2")
        db.execute("DROP TABLE lane_v2")
        db.execute("COMMIT")
        db.execute("DROP TABLE IF EXISTS lane_repair")
        db.execute("DROP TABLE IF EXISTS control_schema")
    finally:
        db.close()


def legacy_facts(state):
    db = sqlite3.connect(state)
    try:
        return {
            "tables": [row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")],
            "lanes": [dict(zip(("name", "generation", "head"), row)) for row in db.execute(
                "SELECT name,generation,head FROM lane ORDER BY name")],
            "events": [dict(zip(("id", "lane", "generation", "action", "previous_head"), row)) for row in db.execute(
                "SELECT id,lane,generation,action,previous_head FROM lane_event ORDER BY id")],
            "cross_lane_head": db.execute(
                "SELECT count(*) FROM lane l JOIN lane_event e ON e.id=l.head WHERE e.lane<>l.name").fetchone()[0],
        }
    finally:
        db.close()


def upgrade_flow(state):
    before = legacy_library(state)
    old_ddl = [row[0] for row in sqlite3.connect(state).execute(
        "SELECT sql FROM sqlite_master WHERE name IN ('lane','lane_event') ORDER BY name")]
    control = Control(state)
    attention = repair_attention(control)
    store = Store(control)
    # The upgraded library must serve the same facts it served before.
    lane = lanes.history(store, "pilot")
    downloaded = store.image(lane["lane"]["active"])
    downloaded_source = store.image(lane["lane"]["origin"])
    assert digest(downloaded_source) == before["source"]
    assert lane["lane"]["generation"] == before["lanes"][0]["generation"] == 4
    # The same candidate can be switched in once more, under the new schema.
    switched = lanes.activate(store, "pilot", {"generation": 4, "imprint": before["sealed"]})
    assert switched["generation"] == 5 and switched["active"] == before["candidate"]
    # A hand-made cross-lane head must be refused by the library itself.
    rejection = None
    try:
        with control.connection(write=True) as db:
            db.execute("UPDATE lane SET head=(SELECT max(id) FROM lane_event WHERE lane='pilot') "
                       "WHERE name='spare'")
    except sqlite3.IntegrityError as exc:
        rejection = str(exc)
    ledger = [{"version": row["version"], "state": row["state"], "from": row["from_version"],
               "note": row["note"]} for row in control.schema["ledger"]]
    # Restart: reopen the library and read the same facts from a fresh process view.
    reopened = Control(state)
    restarted = lanes.history(Store(reopened), "pilot")
    assert restarted["lane"]["generation"] == 5 and restarted["lane"]["active"] == before["candidate"]
    assert digest(store.image(restarted["lane"]["active"])) == before["candidate"]
    return {"before": before, "startup": control.schema, "attention": attention,
            "ledger": ledger, "switched": {k: switched[k] for k in ("name", "generation", "active", "head")},
            "restart": {"value": reopened.schema["state"], "lane": restarted["lane"],
                        "events": len(restarted["events"]), "schema": restarted["schema"]["version"]},
            "old_ddl": old_ddl, "cross_lane_rejected": rejection,
            "after_events": [dict(zip(("id", "log_id", "lane", "generation", "action"), row))
                             for row in sqlite3.connect(state).execute(
                "SELECT id,log_id,lane,generation,action FROM lane_event ORDER BY id")]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                  activate, rollback, history, workspace)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=[*FLOWS, "upgrade"])
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
        state = Path(tmp) / "control.sqlite"
        if flow == "upgrade":
            result = upgrade_flow(state)
        else:
            with workbench(state) as base:
                result = rollback(base) if flow == "history" else FLOWS[flow](base)
            if flow == "history":
                with workbench(state) as base:
                    result = history(base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
