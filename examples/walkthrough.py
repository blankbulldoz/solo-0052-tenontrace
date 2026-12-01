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


def backfill(base):
    blocked_source = request(base, "/api/example/backfill", {})
    blocked_plan = request(base, "/api/blueprints", blocked_source["blueprint"])
    blocked = request(base, f"/api/blueprints/{blocked_plan['id']}/rehearse", {})
    receipt = blocked["receipt"]
    assert receipt["status"] == "blocked" and receipt["candidate"] is None
    assert receipt["error"]["code"] == "fill_missing" and receipt["error"]["stage"] == "copy"
    assert receipt["error"]["details"]["key"] == [["text", "t02"], ["integer", "1"]]
    refusal = request(base, f"/api/rehearsals/{blocked['id']}/seal", {}, expected=400)
    assert refusal["error"]["code"] == "seal_blocked"

    draft = request(base, "/api/example/backfill", {"unresolved": "blank"})
    entry = request(base, "/api/blueprints", draft["blueprint"])
    report = entry["impact"]["tables"]
    assert report[0]["backfills"][0]["reference"] == "old_scale"
    assert entry["impact"]["references"] == [{"name": "old_scale", "key": ["cell", "epoch"], "entries": 3,
                                              "markers": 3}]
    passed = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    proof = passed["receipt"]
    assert proof["status"] == "passed"
    fills = request(base, f"/api/rehearsals/{passed['id']}/fills")["fills"]
    by_target = {(fill["table"], fill["column"]): fill for fill in fills}
    reading = by_target[("reading_copy", "mass_mg")]
    assert (reading["kept"], reading["filled"], reading["blank"]) == (2, 3, 1)
    assert [point["key"][0][1] for point in reading["basis"]] == ["r04", "r04", "s12"]
    assert reading["accepted_blank"] == [{"key": [["text", "t02"], ["integer", "1"]], "rows": 1}]
    marker = next(point for point in reading["basis"] if point["key"][1][1] == "4" and point["value"][1] == "1500")
    assert marker["marker_rows"] == 1
    parent = by_target[("heat_cell", "tare_mg")]
    child = by_target[("check_copy", "mass_mg")]
    parent_values = {json.dumps(point["key"]): point["value"] for point in parent["basis"]}
    child_values = {json.dumps(point["key"]): point["value"] for point in child["basis"]}
    assert child_values and all(parent_values[key] == value for key, value in child_values.items())
    assert json.dumps([["text", "t02"], ["integer", "1"]]) not in child_values

    sealed = request(base, f"/api/rehearsals/{passed['id']}/seal", {})
    certificate = sealed["certificate"]
    image = request(base, f"/api/imprints/{sealed['id']}/image", raw=True)
    assert digest(image) == certificate["candidate"] == proof["candidate"]
    with image_connection(image) as db:
        assert db.execute("SELECT mass_mg FROM reading_copy WHERE serial=502").fetchone() == (0,)
        assert db.execute("SELECT mass_mg FROM reading_copy WHERE serial=503").fetchone() == (1500,)
        assert db.execute("SELECT mass_mg FROM reading_copy WHERE serial=506").fetchone() == (None,)
        assert db.execute("SELECT tare_mg FROM heat_cell WHERE cell='t02'").fetchone() == (None,)
        assert db.execute(
            "SELECT count(*) FROM check_copy JOIN reading_copy USING (serial) "
            "WHERE check_copy.mass_mg IS NOT reading_copy.mass_mg").fetchone() == (0,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    again = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    assert again["receipt"] == proof

    edited = json.loads(json.dumps(draft["blueprint"]))
    edited["references"]["old_scale"]["entries"][1]["value"] = 9999
    revised = request(base, "/api/blueprints", edited)
    changed = request(base, f"/api/blueprints/{revised['id']}/rehearse", {})
    assert changed["receipt"]["status"] == "passed"
    assert changed["receipt"]["candidate"] != proof["candidate"]
    frozen = request(base, f"/api/blueprints/{entry['id']}")
    assert frozen["plan"]["references"]["old_scale"]["entries"][1]["value"] == 1500
    assert frozen["plan"]["references"] == entry["plan"]["references"]
    assert certificate["plan"]["references"]["old_scale"]["entries"][1]["value"] == 1500
    assert certificate["rehearsal"] == passed["id"]
    replay = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    assert replay["receipt"]["candidate"] == proof["candidate"]
    assert request(base, f"/api/rehearsals/{passed['id']}/fills")["fills"] == fills
    comparison = request(base, f"/api/rehearsals/compare?left={passed['id']}&right={passed['id']}")
    assert {table["provenance"] for table in comparison["tables"]} == {"equal"}
    moved = request(base, f"/api/rehearsals/compare?left={passed['id']}&right={changed['id']}")
    assert next(t for t in moved["tables"] if t["table"] == "reading_copy")["provenance"] == "different"
    return {"blocked": receipt["error"]["code"], "filled": reading["filled"], "kept": reading["kept"],
            "blank": reading["blank"], "marker_rows": marker["marker_rows"], "sealed": certificate["rehearsal"]}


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


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download, activate,
                                  rollback, history, workspace, backfill)}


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
