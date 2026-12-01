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
    assert lane["generation"] == 0 and lane["active"] == source and lane["evidence"] is None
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
    assert winner["evidence"] == exported["id"]
    rejected = request(base, path, {**data, "generation": 1}, expected=409)
    assert rejected["error"]["code"] == "unchanged"
    return winner


def evidence(base):
    exported = seal(base)
    alias = request(base, "/api/blueprints", demo(base)["alias"])
    twin = request(base, f"/api/blueprints/{alias['id']}/rehearse", {})
    assert twin["receipt"]["status"] == "passed" and twin["candidate"] == exported["checksum"]
    compare = request(base, f"/api/rehearsals/compare?left={exported['rehearsal']}&right={twin['id']}")
    assert compare["same_source"] and compare["same_bytes"] and all(t["state"] == "equal" for t in compare["tables"])
    alternate_seal = request(base, f"/api/rehearsals/{twin['id']}/seal", {})
    assert alternate_seal["checksum"] == exported["checksum"] and alternate_seal["id"] != exported["id"]
    assert alternate_seal["certificate"]["blueprint"] != exported["certificate"]["blueprint"]
    return exported, alternate_seal


def rebind(base):
    exported, alternate_seal = evidence(base)
    review = review_seal(base, exported)
    source = exported["certificate"]["source"]
    lane = request(base, "/api/lanes", {"name": "pilot", "source": source})
    path = f"/api/lanes/{lane['name']}/activate"
    first = request(base, path, {"generation": 0, "imprint": exported["id"]})
    assert first["generation"] == 1 and first["active"] == exported["checksum"] and first["evidence"] == exported["id"]
    rebound = request(base, path, {"generation": 1, "imprint": alternate_seal["id"]})
    assert rebound["generation"] == 2 and rebound["active"] == exported["checksum"]
    assert rebound["evidence"] == alternate_seal["id"] and rebound["evidence_checksum"] == exported["checksum"]
    stale = request(base, path, {"generation": 1, "imprint": exported["id"]}, expected=409)
    assert stale["error"]["code"] == "stale_generation"
    same = request(base, path, {"generation": 2, "imprint": alternate_seal["id"]}, expected=409)
    assert same["error"]["code"] == "unchanged"
    refreshed = request(base, f"/api/lanes/{lane['name']}")
    steps = refreshed["events"]
    assert [step["generation"] for step in steps] == [2, 1]
    assert [step["evidence_before"] for step in steps] == [exported["id"], None]
    assert [step["evidence_after"] for step in steps] == [alternate_seal["id"], exported["id"]]
    assert steps[0]["content_unchanged"] and steps[0]["rebound"]
    assert not steps[1]["content_unchanged"] and not steps[1]["rebound"]
    winner = confirm(base, refreshed, exported, alternate_seal, review)
    lane_data = request(base, f"/api/lanes/{lane['name']}/image", raw=True)
    first_data = request(base, f"/api/imprints/{exported['id']}/image", raw=True)
    sealed = request(base, f"/api/imprints/{winner['evidence']}/image", raw=True)
    assert digest(sealed) == digest(lane_data) == rebound["active"] == exported["checksum"]
    assert digest(first_data) == exported["checksum"]
    with image_connection(lane_data) as db:
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)
    listed = request(base, "/api/workspace")["imprints"]
    assert {row["id"] for row in listed} == {exported["id"], alternate_seal["id"], review["id"]}
    assert all(row["checksum"] == exported["checksum"] for row in listed)
    assert all(row["candidate"] == exported["checksum"] for row in listed)
    return {"active": rebound["active"], "evidence_before": steps[0]["evidence_before"],
            "evidence_after": steps[0]["evidence_after"], "generation": winner["generation"],
            "confirmed": winner["evidence"], "downloads_equal": True}


def confirm(base, refreshed, exported, alternate_seal, review_seal):
    """Two duty officers confirm two unconfirmed seals from the same generation."""
    path = f"/api/lanes/{refreshed['lane']['name']}/activate"
    stamp = refreshed["lane"]["generation"]
    assert refreshed["lane"]["evidence"] == alternate_seal["id"]
    submissions = [{"generation": stamp, "imprint": exported["id"]},
                   {"generation": stamp, "imprint": review_seal["id"]}]
    by_imprint = {exported["id"]: exported, review_seal["id"]: review_seal}

    def contend(body):
        try:
            return body, request(base, path, body), None
        except RuntimeError as exc:
            status = exc.args[0][1]
            if status != 409:
                raise
            return body, None, json.loads(exc.args[0][3])["error"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(contend, submissions))
    accepted = [(body, value) for body, value, _ in results if value is not None]
    refused = [(body, error) for body, value, error in results if value is None]
    assert len(accepted) == 1 and len(refused) == 1
    body, winner = accepted[0]
    loser_body, loser = refused[0]
    assert winner["generation"] == stamp + 1
    assert winner["active"] == by_imprint[body["imprint"]]["checksum"]
    assert winner["evidence"] == body["imprint"]
    assert loser["code"] == "stale_generation"
    assert loser["details"]["current"] == winner["generation"]
    assert loser["details"]["evidence"] == winner["evidence"]
    last = request(base, f"/api/lanes/{refreshed['lane']['name']}")
    assert last["lane"]["generation"] == stamp + 1 and last["lane"]["evidence"] == winner["evidence"]
    steps = [step for step in last["events"] if step["generation"] == stamp + 1]
    assert len(steps) == 1 and steps[0]["evidence_after"] == winner["evidence"]
    assert steps[0]["evidence_before"] == alternate_seal["id"] and steps[0]["content_unchanged"]
    other = loser_body["imprint"]
    assert other != winner["evidence"]
    assert last["lane"]["evidence"] != other
    assert request(base, f"/api/imprints/{other}")["checksum"] == exported["checksum"]
    return winner


def swap(base):
    exported, alternate_seal = evidence(base)
    source = exported["certificate"]["source"]
    lane = request(base, "/api/lanes", {"name": "pilot", "source": source})
    path = f"/api/lanes/{lane['name']}/activate"
    first = request(base, path, {"generation": 0, "imprint": exported["id"]})
    rebound = request(base, path, {"generation": 1, "imprint": alternate_seal["id"]})
    assert rebound["active"] == first["active"] and rebound["evidence"] == alternate_seal["id"]
    narrower = plan(base, drop_assay)
    twin = request(base, f"/api/blueprints/{narrower['id']}/rehearse", {})
    assert twin["receipt"]["status"] == "passed" and twin["candidate"] != exported["checksum"]
    alternate_bytes = request(base, f"/api/rehearsals/{twin['id']}/seal", {})
    swapped = request(base, path, {"generation": 2, "imprint": alternate_bytes["id"]})
    assert swapped["generation"] == 3 and swapped["active"] == alternate_bytes["checksum"]
    assert swapped["evidence"] == alternate_bytes["id"] and not swapped["rebound"]
    assert swapped["active"] != exported["checksum"]
    pending = request(base, f"/api/lanes/{lane['name']}/image", raw=True)
    assert digest(pending) == swapped["active"] == alternate_bytes["checksum"]
    restored = request(base, f"/api/lanes/{lane['name']}/rollback", {"generation": 3})
    assert restored["generation"] == 4 and restored["active"] == exported["checksum"]
    assert restored["evidence"] == alternate_seal["id"] and restored["head"] == 2
    after = request(base, "/api/lanes/pilot/image", raw=True)
    assert digest(after) == restored["active"] == exported["checksum"]
    with image_connection(after) as db:
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)
    with image_connection(pending) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == \
            [("cast_piece",), ("heat_cell",)]
    steps = request(base, "/api/lanes/pilot")["events"]
    assert [step["action"] for step in steps] == ["rollback", "activate", "activate", "activate"]
    assert [step["content_unchanged"] for step in steps] == [False, False, True, False]
    assert [step["evidence_after"] for step in steps] == [2, 3, 2, 1]
    assert steps[2]["evidence_before"] == 1 and steps[2]["rebound"]
    return {"generations": [step["generation"] for step in steps], "restored": restored["active"],
            "restored_evidence": restored["evidence"], "swapped": swapped["active"]}


def review_seal(base, exported):
    plain = request(base, "/api/blueprints", demo(base)["review"])
    twin = request(base, f"/api/blueprints/{plain['id']}/rehearse", {})
    assert twin["candidate"] == exported["checksum"] and twin["receipt"]["status"] == "passed"
    assert request(base, f"/api/blueprints/{plain['id']}")["plan"]["title"] != \
           request(base, f"/api/blueprints/{exported['certificate']['blueprint']}")["plan"]["title"]
    third = request(base, f"/api/rehearsals/{twin['id']}/seal", {})
    assert third["id"] not in {exported["id"]} and third["checksum"] == exported["checksum"]
    assert third["certificate"]["blueprint"] == plain["id"]
    return third


def review(base):
    exported, alternate_seal = evidence(base)
    third = review_seal(base, exported)
    listed = request(base, "/api/workspace")["imprints"]
    assert {row["id"] for row in listed} == {exported["id"], alternate_seal["id"], third["id"]}
    assert len({row["blueprint"] for row in listed}) == 3
    return {"imprints": len(listed), "candidate": third["checksum"], "blueprints": len({row["blueprint"] for row in listed})}


def rollback(base):
    current = activate(base)
    path = f"/api/lanes/{current['name']}/rollback"
    rejected = request(base, path, {"generation": 0}, expected=409)
    assert rejected["error"]["code"] == "stale_generation"
    value = request(base, path, {"generation": current["generation"]})
    assert value["active"] == current["origin"] and value["generation"] == 2 and value["head"] is None
    assert value["evidence"] is None
    rejected = request(base, path, {"generation": 2}, expected=409)
    assert rejected["error"]["code"] == "no_predecessor"
    return value


def history(base):
    result = request(base, "/api/lanes/pilot")
    assert [event["action"] for event in result["events"]] == ["rollback", "activate"]
    assert result["events"][0]["before"] == result["events"][1]["after"]
    assert not result["events"][0]["content_unchanged"] and result["events"][0]["evidence_after"] is None
    assert result["events"][1]["content_unchanged"] is False and result["events"][1]["evidence_after"] == 1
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


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                 activate, rebind, swap, review, rollback, history, workspace)}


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
