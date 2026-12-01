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
from tenontrace.receipts import restore
from tenontrace.sample_data import field, raw_example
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


def recover_source():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE charge (cell TEXT, epoch INTEGER, code_text TEXT, label TEXT,
                                 PRIMARY KEY (cell, epoch, code_text),
                                 FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE TABLE charge_log (cell TEXT, epoch INTEGER, code_text TEXT, seq INTEGER, note TEXT,
                                     PRIMARY KEY (cell, epoch, code_text, seq),
                                     FOREIGN KEY (cell, epoch, code_text)
                                     REFERENCES charge(cell, epoch, code_text));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO charge VALUES
                ('r04', 3, '01', '首炉'), ('r04', 3, '2', NULL), ('r04', 3, '10', NULL),
                ('r04', 4, '1', '同格次炉'), ('s12', 4, '1', '异格同码'), ('s12', 4, '-0', '零批次'),
                ('s12', 4, '9223372036854775807', '上限');
            INSERT INTO charge_log VALUES
                ('r04', 3, '01', 1, '首记'), ('r04', 4, '1', 1, NULL), ('s12', 4, '1', 1, '复测');
        ''')
        return db.serialize()


def plan_direct(digest, cast="text_integer_recover"):
    return {"source": digest, "title": "炉次编码整数化", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")]},
        {"name": "heat_code", "source": "charge", "key": ["cell", "epoch", "code"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("code", "INTEGER", "code_text", cast=cast), field("label", "TEXT")],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "code_log", "source": "charge_log", "key": ["cell", "epoch", "code", "seq"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("code", "INTEGER", "code_text", cast=cast), field("seq", "INTEGER"), field("note", "TEXT")],
         "foreign": [{"columns": ["cell", "epoch", "code"], "table": "heat_code",
                      "references": ["cell", "epoch", "code"]}]},
    ]}


def plan_narrow(digest):
    draft = plan_direct(digest)
    draft["title"] = "炉次编码窄键"
    heat_code, code_log = draft["targets"][1], draft["targets"][2]
    heat_code["key"] = ["cell", "code"]
    code_log["key"] = ["cell", "code", "seq"]
    code_log["foreign"] = [{"columns": ["cell", "code"], "table": "heat_code", "references": ["cell", "code"]}]
    return draft


def plan_retained(digest):
    return {"source": digest, "title": "炉次编码保留原文", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")]},
        {"name": "heat_code", "source": "charge", "key": ["cell", "code_text"], "columns": [
            field("cell", "TEXT"), field("code_text", "TEXT"), field("epoch", "INTEGER"),
            field("code", "INTEGER", "code_text", cast="text_integer_recover"), field("label", "TEXT")],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "code_log", "source": "charge_log", "key": ["cell", "code_text", "seq"], "columns": [
            field("cell", "TEXT"), field("code_text", "TEXT"), field("seq", "INTEGER"),
            field("code", "INTEGER", "code_text", cast="text_integer_recover"), field("note", "TEXT")],
         "foreign": [{"columns": ["cell", "code_text"], "table": "heat_code",
                      "references": ["cell", "code_text"]}]},
    ]}


def reviews_of(entry):
    return {t["target"]: {r["target"]: r for r in t["cast_review"]} for t in entry["impact"]["tables"]}


def recover(base):
    digest = request(base, "/api/cartridges", recover_source())["digest"]

    direct = request(base, "/api/blueprints", plan_direct(digest))
    reviews = reviews_of(direct)
    assert reviews["heat_code"]["code"]["verdict"] == "direct"
    assert reviews["heat_code"]["code"]["recovered"] == 2
    assert reviews["code_log"]["code"]["recovered"] == 1
    passed = request(base, f"/api/blueprints/{direct['id']}/rehearse", {})
    assert passed["receipt"]["status"] == "passed"
    companion = passed["receipt"]["companion"]
    assert len(companion) == 3
    assert restore(companion, "heat_code", "code", ["r04", 3, 1], 1) == "01"
    assert restore(companion, "heat_code", "code", ["s12", 4, 0], 0) == "-0"
    assert restore(companion, "heat_code", "code", ["r04", 3, 2], 2) == "2"
    assert restore(companion, "code_log", "code", ["r04", 3, 1, 1], 1) == "01"

    narrow = request(base, "/api/blueprints", plan_narrow(digest))
    verdict = reviews_of(narrow)["heat_code"]["code"]
    assert verdict["verdict"] == "needs_identity" and verdict["collision_count"] == 1
    collision = verdict["collisions"][0]
    assert collision["integer"] == 1 and collision["texts"] == ["01", "1"]
    assert collision["scope"] == {"cell": ["text", "r04"]}
    stopped = request(base, f"/api/blueprints/{narrow['id']}/rehearse", {})
    error = stopped["receipt"]["error"]
    assert stopped["receipt"]["status"] == "blocked" and stopped["receipt"]["candidate"] is None
    assert error["code"] == "cast_collapse" and error["stage"] == "copy"
    assert error["details"]["texts"] == ["01", "1"] and error["details"]["integer"] == 1
    assert error["details"]["key"] == {"cell": ["text", "r04"], "code": ["integer", "1"]}

    retained = request(base, "/api/blueprints", plan_retained(digest))
    kept = request(base, f"/api/blueprints/{retained['id']}/rehearse", {})
    assert kept["receipt"]["status"] == "passed"

    strict = request(base, "/api/blueprints", plan_direct(digest, cast="text_integer"))
    refused = request(base, f"/api/blueprints/{strict['id']}/rehearse", {})
    assert refused["receipt"]["status"] == "blocked" and refused["receipt"]["error"]["code"] == "cast_text"

    sealed = request(base, f"/api/rehearsals/{passed['id']}/seal", {})
    image = request(base, f"/api/imprints/{sealed['id']}/image", raw=True)
    with image_connection(image) as db:
        codes = [row[0] for row in db.execute("SELECT code FROM heat_code ORDER BY code")]
        assert codes == [0, 1, 1, 1, 2, 10, (1 << 63) - 1]
        as_text = [row[0] for row in db.execute("SELECT code FROM heat_code ORDER BY CAST(code AS TEXT)")]
        assert as_text != codes
        assert db.execute("SELECT count(*) FROM heat_code WHERE code BETWEEN 1 AND 9").fetchone() == (4,)
        assert db.execute("SELECT max(code) FROM heat_code").fetchone() == ((1 << 63) - 1,)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT count(*) FROM code_log JOIN heat_code USING (cell, epoch, code)").fetchone() == (3,)
    assert restore(sealed["certificate"]["companion"], "heat_code", "code", ["r04", 3, 1], 1) == "01"

    sealed_kept = request(base, f"/api/rehearsals/{kept['id']}/seal", {})
    image = request(base, f"/api/imprints/{sealed_kept['id']}/image", raw=True)
    with image_connection(image) as db:
        assert db.execute("SELECT code_text FROM heat_code WHERE cell='r04' AND epoch=3 AND code=1").fetchone() == ("01",)
        assert db.execute("SELECT code_text FROM heat_code WHERE cell='s12' AND code=0").fetchone() == ("-0",)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

    return {"direct": "passed", "needs_identity": error["code"], "strict": refused["receipt"]["error"]["code"],
            "companion": len(companion), "integer_order": codes}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download, activate, rollback, history, workspace, recover)}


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
