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
from tenontrace.sample_data import (raw_example, raw_surrogate_v1, raw_surrogate_v2,
                                    raw_surrogate_v3, raw_surrogate_v4, surrogate_blueprint)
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
    assert all(not records for records in before.values())
    exported, lane = open_lane(base)
    after = request(base, "/api/workspace")
    assert {key: len(rows) for key, rows in after.items()} == {
        "cartridges": 1, "blueprints": 2, "rehearsals": 2, "imprints": 1, "lanes": 1,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


def surrogate(base):
    def seal_and_download(run):
        exported = request(base, f"/api/rehearsals/{run['id']}/seal", {})
        return request(base, f"/api/imprints/{exported['id']}/image", raw=True)

    def lots(db):
        return {(line, batch): (lot_id, head, note) for lot_id, line, batch, head, note in
                db.execute("SELECT lot_id,line,batch,head_piece,note FROM lot_cell")}

    def pieces(db):
        return {serial: (piece_id, lot_id, mass) for piece_id, serial, lot_id, mass in
                db.execute("SELECT piece_id,serial,lot_id,mass_mg FROM piece_unit")}

    def decisions(run):
        return {item["namespace"]: item for item in run["receipt"]["surrogates"]["namespaces"]}

    v1 = request(base, "/api/cartridges", raw_surrogate_v1())
    plan1 = request(base, "/api/blueprints", surrogate_blueprint(v1["digest"]))
    assert plan1["impact"]["surrogates"] == [
        {"namespace": "lot", "source": "lot", "key_columns": ["line", "batch"],
         "active": 0, "retired": 0, "high_water": 0, "revision": 0},
        {"namespace": "piece", "source": "piece", "key_columns": ["serial"],
         "active": 0, "retired": 0, "high_water": 0, "revision": 0}]
    run1 = request(base, f"/api/blueprints/{plan1['id']}/rehearse", {})
    assert run1["receipt"]["status"] == "passed" and run1["receipt"]["surrogates"]["policy"]
    first = decisions(run1)
    assert [e["key"] for e in first["lot"]["assigned"]["sample"]] == [["a", 1], ["a", 2], ["b", 1]]
    assert [e["surrogate"] for e in first["piece"]["assigned"]["sample"]] == [1, 2, 3, 4]
    image1 = seal_and_download(run1)
    with image_connection(image1) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert lots(db) == {("a", 1): (1, 1, "主窑"), ("a", 2): (2, 2, None), ("b", 1): (3, None, "备用")}
        assert pieces(db) == {"p-101": (1, 1, 640), "p-102": (2, 2, 655),
                              "p-103": (3, 3, 610), "p-104": (4, 2, 625)}
        assert db.execute("SELECT sum(mass_mg) FROM piece_unit").fetchone() == (2530,)
    lineage1 = request(base, "/api/keys/piece/2")
    assert lineage1["key"] == ["p-102"] and lineage1["state"] == "active"
    assert lineage1["assigned"]["rehearsal"] == run1["id"] and lineage1["assigned"]["source"] == v1["digest"]

    v2 = request(base, "/api/cartridges", raw_surrogate_v2())
    plan2 = request(base, "/api/blueprints", surrogate_blueprint(v2["digest"]))
    state2 = {item["namespace"]: item for item in plan2["impact"]["surrogates"]}
    assert (state2["lot"]["active"], state2["lot"]["high_water"]) == (3, 3)
    assert (state2["piece"]["active"], state2["piece"]["high_water"]) == (4, 4)
    run2 = request(base, f"/api/blueprints/{plan2['id']}/rehearse", {})
    assert run2["receipt"]["status"] == "passed"
    second = decisions(run2)
    assert second["piece"]["assigned"] == {"count": 1, "sample": [{"surrogate": 5, "key": ["p-105"]}]}
    assert second["piece"]["kept"]["count"] == 4 and second["lot"]["kept"]["count"] == 3
    assert second["lot"]["assigned"]["count"] == second["lot"]["retired"]["count"] == 0
    assert second["piece"]["reissued"]["count"] == second["piece"]["retired"]["count"] == 0
    assert (second["piece"]["high_water"], second["piece"]["revision"]) == (5, 2)
    assert second["lot"]["revision"] == 1
    image2 = seal_and_download(run2)
    with image_connection(image2) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert lots(db) == {("a", 1): (1, 1, "主窑"), ("a", 2): (2, 4, "改挂"), ("b", 1): (3, None, "备用")}
        assert pieces(db) == {"p-101": (1, 1, 640), "p-102": (2, 2, 655), "p-103": (3, 3, 610),
                              "p-104": (4, 2, 625), "p-105": (5, 3, 600)}
        assert db.execute("SELECT sum(mass_mg) FROM piece_unit").fetchone() == (3130,)

    run3 = request(base, f"/api/blueprints/{plan2['id']}/rehearse", {})
    third = decisions(run3)
    assert run3["receipt"]["candidate"] == run2["receipt"]["candidate"]
    assert third["piece"]["kept"]["count"] == 5 and third["piece"]["assigned"]["count"] == 0
    assert third["piece"]["revision"] == 2 and third["lot"]["revision"] == 1
    lineage5 = request(base, "/api/keys/piece/5")
    assert lineage5["key"] == ["p-105"] and lineage5["assigned"]["rehearsal"] == run2["id"]
    assert lineage5["assigned"]["source"] == v2["digest"]
    lineage_lot = request(base, "/api/keys/lot/2")
    assert lineage_lot["key"] == ["a", 2] and lineage_lot["assigned"]["rehearsal"] == run1["id"]
    view = request(base, "/api/keys/lot")
    assert view["high_water"] == 3 and len(view["mappings"]) == 3 and not view["truncated"]
    missing = request(base, "/api/keys/piece/99", expected=404)
    assert missing["error"]["code"] == "not_found"

    v3 = request(base, "/api/cartridges", raw_surrogate_v3())
    plan3 = request(base, "/api/blueprints", surrogate_blueprint(v3["digest"]))
    run4 = request(base, f"/api/blueprints/{plan3['id']}/rehearse", {})
    fourth = decisions(run4)
    assert fourth["piece"]["retired"] == {"count": 1, "sample": [{"surrogate": 2, "key": ["p-102"]}]}
    assert fourth["piece"]["kept"]["count"] == 4 and fourth["piece"]["assigned"]["count"] == 0
    image4 = seal_and_download(run4)
    with image_connection(image4) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert "p-102" not in pieces(db) and db.execute("SELECT sum(mass_mg) FROM piece_unit").fetchone() == (2475,)
    retired = request(base, "/api/keys/piece/2")
    assert retired["state"] == "retired" and retired["assigned"]["rehearsal"] == run1["id"]

    v4 = request(base, "/api/cartridges", raw_surrogate_v4())
    plan4 = request(base, "/api/blueprints", surrogate_blueprint(v4["digest"]))
    run5 = request(base, f"/api/blueprints/{plan4['id']}/rehearse", {})
    fifth = decisions(run5)
    assert fifth["piece"]["reissued"] == {"count": 1, "sample": [{"surrogate": 2, "key": ["p-102"]}]}
    assert fifth["piece"]["assigned"]["count"] == 0 and fifth["piece"]["high_water"] == 5
    image5 = seal_and_download(run5)
    with image_connection(image5) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert pieces(db)["p-102"] == (2, 2, 657)
        assert db.execute("SELECT sum(mass_mg) FROM piece_unit").fetchone() == (3132,)
    restored = request(base, "/api/keys/piece/2")
    assert restored["state"] == "active" and restored["assigned"]["rehearsal"] == run1["id"]
    return {"first_candidate": run1["receipt"]["candidate"][:16],
            "second_candidate": run2["receipt"]["candidate"][:16],
            "rerun_same_candidate": run3["receipt"]["candidate"] == run2["receipt"]["candidate"],
            "lot_ids_kept": [1, 2, 3], "new_piece_id": lineage5["surrogate"],
            "reissued_piece_id": restored["surrogate"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                 activate, rollback, history, workspace, surrogate)}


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
