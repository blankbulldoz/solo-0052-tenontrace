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


REKEY_HEAT = {"op": "rekey", "table": "heat_cell", "key": ["epoch", "cell"]}
RELINK_PIECE = {"op": "relink", "table": "cast_piece", "parent": "heat_cell",
                "columns": ["epoch", "cell"], "references": ["epoch", "cell"]}
DROP_ASSAY = {"op": "drop_table", "table": "assay_log"}


def derive(base):
    entry = plan(base)
    before = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    path = f"/api/blueprints/{entry['id']}/derive"
    edits = [REKEY_HEAT, RELINK_PIECE, DROP_ASSAY]
    missing = request(base, path, {"edits": [REKEY_HEAT, DROP_ASSAY]}, expected=400)
    assert missing["error"]["code"] == "derive_unresolved"
    pending = missing["error"]["details"]["report"]["unresolved"]
    assert [item["table"] for item in pending] == ["cast_piece"] and pending[0]["reason"] == "parent_rekeyed"
    first = request(base, path, {"title": "锭样库第三版", "edits": edits})
    second = request(base, path, {"title": "锭样库第三版", "edits": [DROP_ASSAY, RELINK_PIECE, REKEY_HEAT]})
    one, two = first["blueprint"], second["blueprint"]
    assert one["id"] != two["id"] and one["plan"] == two["plan"] and one["impact"] == two["impact"]
    report = first["report"]
    assert report["base"] == entry["id"] and second["report"] == report
    assert {t["table"] for t in report["carried"]} == {"heat_cell", "cast_piece"}
    piece = next(t for t in report["carried"] if t["table"] == "cast_piece")
    assert "mass_mg" in piece["columns"] and piece["indexes"] == ["piece_heat"] and piece["references"] == []
    assert report["rekeyed"] == [{"table": "heat_cell", "from": ["cell", "epoch"], "to": ["epoch", "cell"]}]
    assert report["dropped"] == [{"table": "assay_log", "source": "assay", "rows": 3}]
    assert report["reconfirmed"] == [{"table": "cast_piece", "parent": "heat_cell",
                                      "columns": ["epoch", "cell"], "references": ["epoch", "cell"]}]
    assert report["unresolved"] == []
    after = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    assert after["receipt"] == before["receipt"]
    runs = [request(base, f"/api/blueprints/{plan_id}/rehearse", {}) for plan_id in (one["id"], two["id"])]
    assert all(run["receipt"]["status"] == "passed" for run in runs)
    assert runs[0]["receipt"]["candidate"] == runs[1]["receipt"]["candidate"]
    assert runs[0]["receipt"]["plan_sha256"] == runs[1]["receipt"]["plan_sha256"] != before["receipt"]["plan_sha256"]
    comparison = request(base, f"/api/rehearsals/compare?left={before['id']}&right={runs[0]['id']}")
    states = {t["table"]: t["state"] for t in comparison["tables"]}
    assert states == {"assay_log": "removed", "cast_piece": "changed", "heat_cell": "changed"}
    pair = {t["table"]: t for t in comparison["tables"]}
    for table in ("heat_cell", "cast_piece"):
        assert pair[table]["left"]["content_sha256"] == pair[table]["right"]["content_sha256"]
        assert pair[table]["left"]["schema_sha256"] != pair[table]["right"]["schema_sha256"]
    exported = request(base, f"/api/rehearsals/{runs[0]['id']}/seal", {})
    data = request(base, f"/api/imprints/{exported['id']}/image", raw=True)
    assert digest(data) == exported["checksum"]
    with image_connection(data) as db:
        names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        assert names == ["cast_piece", "heat_cell"]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)
        key = sorted((row[5], row[1]) for row in db.execute("PRAGMA table_info(heat_cell)") if row[5])
        assert [column for _, column in key] == ["epoch", "cell"]
        refs = [(row[2], row[3], row[4]) for row in db.execute("PRAGMA foreign_key_list(cast_piece)")]
        assert refs == [("heat_cell", "epoch", "epoch"), ("heat_cell", "cell", "cell")]
        rows = db.execute("SELECT cell, epoch, note FROM heat_cell ORDER BY epoch, cell").fetchall()
        assert rows == [("r04", 3, "返烧"), ("r04", 4, None), ("s12", 4, "窄槽")]
    return {"base": entry["id"], "derived": [one["id"], two["id"]],
            "candidate": runs[0]["receipt"]["candidate"],
            "carried": sorted(t["table"] for t in report["carried"]),
            "tables": {t["table"]: t["content_sha256"] for t in runs[0]["receipt"]["tables"]}}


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


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, derive, rehearse, compare, seal, download, activate, rollback, history, workspace)}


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
