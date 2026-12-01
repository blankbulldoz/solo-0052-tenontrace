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
from tenontrace.sample_data import raw_alias_example, raw_example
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


def alias_blueprint(base):
    return request(base, "/api/example/aliases", {})["blueprint"]


def aliases(base):
    draft = alias_blueprint(base)
    entry = request(base, "/api/blueprints", draft)
    verify = request(base, f"/api/blueprints/{entry['id']}/aliases")
    assert verify["generation"] == 0 and len(verify["entries"]) == 3
    facts = entry["impact"]["aliases"]
    assert facts["alias_count"] == 2 and facts["distinct_count"] == 1
    run = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    proof = run["receipt"]
    assert proof["status"] == "passed", proof["error"]
    assert proof["aliases"]["generation"] == 0
    rows = {table["table"]: table for table in proof["tables"]}
    assert rows["heat_cell"]["rows"] == 4 and rows["heat_cell"]["folded"] == {"cell,epoch": 2}
    assert rows["cast_piece"]["converged"] == {"cell,epoch": 2}
    assert rows["assay_log"]["converged"] == {"cell,epoch": 2}
    old = request(base, f"/api/blueprints/{entry['id']}/aliases/resolve?target=heat_cell&fields=cell,epoch&value=old-r04,3")
    assert old["equivalent"] and old["canonical"] == ["r04", 3] and old["status"] == "alias"
    assert old["basis"][0]["generation"] == 0 and old["evidence"]["references"] == {"assay_log": 1, "cast_piece": 1}
    apart = request(base, f"/api/blueprints/{entry['id']}/aliases/resolve?target=heat_cell&fields=cell,epoch&value=old-r04,9")
    assert not apart["equivalent"] and apart["status"] == "distinct" and apart["canonical"] == ["old-r04", 9]
    keep = request(base, f"/api/blueprints/{entry['id']}/aliases/resolve?target=heat_cell&fields=cell,epoch&value=r04,3")
    assert keep["status"] == "canonical" and keep["canonical"] == ["r04", 3]
    unknown = request(base, f"/api/blueprints/{entry['id']}/aliases/resolve?target=heat_cell&fields=cell,epoch&value=r04,4")
    assert unknown["status"] == "unknown" and not unknown["equivalent"] and unknown["canonical"] == ["r04", 4]
    return {"blueprint": entry["id"], "generation": 0, "alias": old["canonical"], "distinct": apart["canonical"]}


def alias_retire(base):
    draft = alias_blueprint(base)
    entry = request(base, "/api/blueprints", draft)
    first = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    sealed = request(base, f"/api/rehearsals/{first['id']}/seal", {})
    assert sealed["certificate"]["aliases"]["generation"] == 0
    retired = request(base, f"/api/blueprints/{entry['id']}/aliases/retire",
                      {"target": "heat_cell", "fields": ["cell", "epoch"], "value": ["R04", 3],
                       "reason": "现场更正：R04 实际仍是独立炉格"})
    assert retired["aliases"]["generation"] == 1
    verify = request(base, f"/api/blueprints/{entry['id']}/aliases")
    assert verify["generations"][-1]["retired"] == 1
    second = request(base, f"/api/blueprints/{entry['id']}/rehearse", {})
    assert second["receipt"]["status"] == "passed" and second["receipt"]["aliases"]["generation"] == 1
    tables = {table["table"]: table for table in second["receipt"]["tables"]}
    assert tables["heat_cell"]["rows"] == 5 and tables["heat_cell"]["folded"] == {"cell,epoch": 1}
    # 旧封存候选仍回答它当时采用的第 0 代别名。
    old_view = request(base, f"/api/imprints/{sealed['id']}/aliases")
    assert old_view["generation"] == 0 and old_view["record"] == sealed["id"]
    got = request(base, f"/api/aliases/resolve?imprint={sealed['id']}&target=heat_cell&fields=cell,epoch&value=R04,3")
    assert got["status"] == "alias" and got["equivalent"] and got["canonical"] == ["r04", 3]
    assert got["as_of"]["generation"] == 0 and got["current"]["generation"] == 1
    assert got["current"]["status"] == "retired" and not got["current"]["equivalent"]
    now = request(base, f"/api/aliases/resolve?rehearsal={second['id']}&target=heat_cell&fields=cell,epoch&value=R04,3")
    assert now["status"] == "retired" and not now["equivalent"] and now["canonical"] == ["R04", 3]
    rejected = request(base, f"/api/blueprints/{entry['id']}/aliases/retire",
                       {"target": "heat_cell", "fields": ["cell", "epoch"], "value": ["R04", 3],
                        "reason": "重复撤销"}, expected=400)
    assert rejected["error"]["code"] == "alias_retire"
    return {"sealed_generation": old_view["generation"], "sealed_alias": got["canonical"],
            "sealed_current": got["current"]["status"], "latest_status": now["status"]}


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
                                 activate, rollback, history, workspace, aliases, alias_retire)}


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
