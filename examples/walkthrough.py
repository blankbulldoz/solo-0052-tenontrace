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


def request(base, path, data=None, *, expected=200, raw=False, headers=None):
    headers = dict(headers or {})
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


def tabs(base):
    """Review a frozen plan while a colleague registers a new mirror.

    The review tab must keep pointing at the frozen old digest even after the
    new source lands; drafting against the new digest must bind writes to it,
    reject the old digest, and cannot mix the two catalogues. Duplicate uploads
    stay one record, while the true mirror is a second, distinct registration.
    """
    old = demo(base)
    old_digest = old["cartridge"]["digest"]
    old_plan = plan(base)  # frozen against the old digest

    # Same bytes uploaded again is still the same registration.
    again = request(base, "/api/cartridges", raw_example())
    assert again["digest"] == old_digest

    # A genuine mirror: same schema, one re-weighed row, different bytes.
    mirror = request(base, "/api/example/mirror", {})
    new_digest = mirror["cartridge"]["digest"]
    assert new_digest != old_digest
    assert mirror["blueprint"]["source"] == new_digest

    # Review tab: deep link by frozen plan keeps resolving the old identity.
    reviewed = request(base, f"/api/blueprints/{old_plan['id']}")
    assert reviewed["source"] == old_digest and reviewed["source_title"] == "炉位与锭样快照"
    catalog_old = request(base, f"/api/cartridges/{reviewed['source']}")
    assert catalog_old["digest"] == old_digest
    rows_old = request(base, f"/api/cartridges/{old_digest}/rows/ingot")
    assert rows_old["rows"][0][3] == ["text", "1250"]

    # The two catalogues are kept apart: the mirror changed a row, not a schema.
    catalog_new = request(base, f"/api/cartridges/{new_digest}")
    rows_new = request(base, f"/api/cartridges/{new_digest}/rows/ingot")
    assert rows_new["rows"][0][3] == ["text", "2222"]
    assert catalog_new["digest"] == new_digest
    assert [t["name"] for t in catalog_old["catalog"]["tables"]] == [t["name"] for t in catalog_new["catalog"]["tables"]]

    # Interleaved catalogue reads never cross over: each digest's columns come
    # from that digest's own tables, and the frozen plan keeps its own source.
    for _ in range(2):
        assert request(base, f"/api/cartridges/{old_digest}")["digest"] == old_digest
        assert request(base, f"/api/blueprints/{old_plan['id']}")["source"] == old_digest
        assert request(base, f"/api/cartridges/{new_digest}")["digest"] == new_digest

    # A draft still carrying the old digest cannot freeze against the new tab.
    stale = mirror["blueprint"].copy()
    stale["source"] = old_digest
    rejected = request(base, "/api/blueprints", stale,
                       headers={"X-Tenon-Source": new_digest}, expected=409)
    assert rejected["error"]["code"] == "source_binding"

    # Bound to the new identity, the new plan freezes and rehearses on the mirror.
    drafted = request(base, "/api/blueprints", mirror["blueprint"],
                      headers={"X-Tenon-Source": new_digest})
    assert drafted["source"] == new_digest
    rehearsal = request(base, f"/api/blueprints/{drafted['id']}/rehearse", {},
                        headers={"X-Tenon-Source": new_digest})
    assert rehearsal["receipt"]["status"] == "passed"
    assert rehearsal["source"] == new_digest
    assert request(base, f"/api/rehearsals/{rehearsal['id']}")["source_title"] == "锭样快照 · 换镜像"

    # The old plan's rehearsal still belongs to the old digest and cannot be
    # moved onto the new source by a mislabelled request.
    old_run = request(base, f"/api/blueprints/{old_plan['id']}/rehearse", {})
    refused = request(base, f"/api/rehearsals/{old_run['id']}/seal", {},
                      headers={"X-Tenon-Source": new_digest}, expected=409)
    assert refused["error"]["code"] == "source_binding"
    sealed = request(base, f"/api/rehearsals/{old_run['id']}/seal", {},
                     headers={"X-Tenon-Source": old_digest})
    assert sealed["certificate"]["source"] == old_digest

    # A review deep link reopened after the new source exists still resolves the
    # old plan, its old source and only its own rehearsals.
    reopened = request(base, f"/api/blueprints/{old_plan['id']}")
    assert reopened["source"] == old_digest
    assert all(run["source"] == old_digest for run in reopened["rehearsals"])
    assert reopened["rehearsals"][0]["id"] == old_run["id"]
    mirror_plan = request(base, f"/api/blueprints/{drafted['id']}")
    assert mirror_plan["source"] == new_digest
    assert all(run["source"] == new_digest for run in mirror_plan["rehearsals"])

    # A lane opened from a pinned tab carries the same identity, and a write
    # claiming the other source is refused before it can change anything.
    lane = request(base, "/api/lanes", {"name": "mirror_lane", "source": new_digest},
                   headers={"X-Tenon-Source": new_digest})
    assert lane["origin"] == new_digest
    refused_lane = request(base, "/api/lanes", {"name": "other_lane", "source": old_digest},
                           headers={"X-Tenon-Source": new_digest}, expected=409)
    assert refused_lane["error"]["code"] == "source_binding"
    assert request(base, "/api/lanes/other_lane", expected=404)["error"]["code"] == "not_found"

    return {"old": old_digest, "new": new_digest, "review": reopened["id"],
            "drafted": drafted["id"], "sealed": sealed["id"], "lane": lane["name"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download, activate, rollback, history, workspace, tabs)}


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
