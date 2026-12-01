"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.bounds import MAX_INTEGER, MIN_INTEGER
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


def decimal_image():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               mass_text TEXT, batch_ref TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading), FOREIGN KEY (serial) REFERENCES ingot(serial));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1.250', 'slate', x'00F3'),
                                     (402, 'r04', 4, '2.0005', 'slate', NULL),
                                     (403, 's12', 4, '-0.7505', 'opal', x'11'),
                                     (404, NULL, 4, '007.2500', NULL, NULL),
                                     (405, 's12', 4, '0.0004', 'opal', NULL),
                                     (406, 'r04', 3, '-3.5', 'slate', NULL);
            INSERT INTO assay VALUES (401, 1, '留痕'), (403, 1, '复测');
        ''')
        return db.serialize()


def probe_image(rows):
    with image_connection() as db:
        db.execute("CREATE TABLE piece (serial INTEGER PRIMARY KEY, mass_text TEXT)")
        db.executemany("INSERT INTO piece VALUES (?, ?)", rows)
        return db.serialize()


def decimal_blueprint(source, mode, title):
    def field(name, kind, column=None):
        return {"name": name, "kind": kind, "from": {"column": column or name}}

    milli = {"name": "mass_mg", "kind": "INTEGER",
             "from": {"column": "mass_text", "cast": "text_milli", "mode": mode}}
    return {"source": source, "title": title, "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"), milli,
            field("batch_ref", "TEXT"), field("coating", "BLOB"),
            {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def probe_blueprint(source, mode, title):
    return {"source": source, "title": title, "targets": [
        {"name": "piece_milli", "source": "piece", "key": ["serial"], "columns": [
            {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
            {"name": "mass_mg", "kind": "INTEGER",
             "from": {"column": "mass_text", "cast": "text_milli", "mode": mode}}]}]}


def missing_mode(draft):
    draft["targets"][1]["columns"][3]["from"] = {"column": "mass_text", "cast": "text_milli"}


def unknown_mode(draft):
    draft["targets"][1]["columns"][3]["from"] = {"column": "mass_text", "cast": "text_milli", "mode": "truncate"}


def misplaced_mode(draft):
    draft["targets"][1]["columns"][3]["from"] = {"column": "mass_text", "cast": "text_integer", "mode": "exact"}


def text_to_milli_fraction(text):
    negative = text.startswith("-")
    whole, _, fraction = (text[1:] if negative else text).partition(".")
    scaled = Fraction(int(whole) * 1000)
    if fraction:
        scaled += Fraction(int(fraction) * 1000, 10 ** len(fraction))
    return -scaled if negative else scaled


def milli_string(value):
    scaled = value * 10000
    assert scaled.denominator == 1
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled.numerator)).rjust(5, "0")
    return sign + (digits[:-4] + "." + digits[-4:]).rstrip("0").rstrip(".")


def decimal_audit(origin, candidate):
    with image_connection(origin) as db:
        source_rows = db.execute("SELECT serial, cell, mass_text FROM ingot ORDER BY serial").fetchall()
    with image_connection(candidate) as db:
        stored = dict(db.execute("SELECT serial, mass_mg FROM cast_piece").fetchall())
    rows, cells = [], {}
    for serial, cell, text in source_rows:
        before = text_to_milli_fraction(text)
        after = stored[serial]
        rows.append({"serial": serial, "cell": cell, "text": text,
                     "before_milli": milli_string(before), "mass_mg": after,
                     "delta": milli_string(after - before)})
        bucket = cells.setdefault(cell, {"before": Fraction(), "after": 0})
        bucket["before"] += before
        bucket["after"] += after
    summary = [{"cell": cell, "before": milli_string(totals["before"]), "after": totals["after"],
                "delta": milli_string(totals["after"] - totals["before"])}
               for cell, totals in sorted(cells.items(), key=lambda item: (item[0] is None, item[0]))]
    return rows, summary


def decimal(base):
    source = request(base, "/api/cartridges", decimal_image())["digest"]
    plans = {mode: request(base, "/api/blueprints", decimal_blueprint(source, mode, f"锭样千分合同-{mode}"))
             for mode in ("exact", "round", "block")}
    casts = plans["exact"]["impact"]["tables"][1]["casts"]
    assert casts == [{"target": "mass_mg",
                      "from": {"column": "mass_text", "cast": "text_milli", "mode": "exact"}}]
    for mutate, code in ((missing_mode, "cast_mode"), (unknown_mode, "choice"), (misplaced_mode, "cast_mode")):
        draft = decimal_blueprint(source, "exact", "非法千分合同")
        mutate(draft)
        failure = request(base, "/api/blueprints", draft, expected=400)
        assert failure["error"]["code"] == code, failure
    runs = {mode: request(base, f"/api/blueprints/{plans[mode]['id']}/rehearse", {}) for mode in plans}
    exact_error = runs["exact"]["receipt"]["error"]
    assert runs["exact"]["receipt"]["status"] == "blocked" and exact_error["code"] == "cast_decimal_exact"
    assert exact_error["details"]["column"] == "mass_mg"
    assert exact_error["details"]["source_key"] == [["integer", "402"]]
    block_error = runs["block"]["receipt"]["error"]
    assert runs["block"]["receipt"]["status"] == "blocked" and block_error["code"] == "cast_decimal_blocked"
    assert block_error["details"]["source_key"] == [["integer", "401"]]
    assert runs["round"]["receipt"]["status"] == "passed"
    for mode in ("exact", "block"):
        rejection = request(base, f"/api/rehearsals/{runs[mode]['id']}/seal", {}, expected=400)
        assert rejection["error"]["code"] == "seal_blocked"
    exported = request(base, f"/api/rehearsals/{runs['round']['id']}/seal", {})
    candidate = request(base, f"/api/imprints/{exported['id']}/image", raw=True)
    origin = request(base, f"/api/cartridges/{source}/image", raw=True)
    assert digest(candidate) == exported["checksum"]
    rows, cells = decimal_audit(origin, candidate)
    assert [row["mass_mg"] for row in rows] == [1250, 2001, -751, 7250, 0, -3500]
    assert [row["delta"] for row in rows] == ["0", "0.5", "-0.5", "0", "-0.4", "0"]
    assert cells == [{"cell": "r04", "before": "-249.5", "after": -249, "delta": "0.5"},
                     {"cell": "s12", "before": "-750.1", "after": -751, "delta": "-0.9"},
                     {"cell": None, "before": "7250", "after": 7250, "delta": "0"}]
    overflow = request(base, "/api/cartridges", probe_image(
        [(511, "9223372036854775.808"), (512, "99999999999999999999.999")]))["digest"]
    over_plan = request(base, "/api/blueprints", probe_blueprint(overflow, "round", "千分溢出探针"))
    over_run = request(base, f"/api/blueprints/{over_plan['id']}/rehearse", {})
    over_error = over_run["receipt"]["error"]
    assert over_run["receipt"]["status"] == "blocked" and over_error["code"] == "cast_range"
    assert over_error["details"]["source_key"] == [["integer", "511"]]
    edge = request(base, "/api/cartridges", probe_image(
        [(521, "9223372036854775.807"), (522, "-9223372036854775.808")]))["digest"]
    edge_plan = request(base, "/api/blueprints", probe_blueprint(edge, "exact", "千分边界探针"))
    edge_run = request(base, f"/api/blueprints/{edge_plan['id']}/rehearse", {})
    assert edge_run["receipt"]["status"] == "passed"
    edge_seal = request(base, f"/api/rehearsals/{edge_run['id']}/seal", {})
    edge_data = request(base, f"/api/imprints/{edge_seal['id']}/image", raw=True)
    with image_connection(edge_data) as db:
        milli = [row[0] for row in db.execute("SELECT mass_mg FROM piece_milli ORDER BY serial")]
    assert milli == [MAX_INTEGER, MIN_INTEGER]
    clean = request(base, "/api/cartridges", probe_image(
        [(531, "1.250"), (532, "2.750"), (533, "-3.000")]))["digest"]
    settled = {}
    for mode in ("exact", "round"):
        plan = request(base, "/api/blueprints", probe_blueprint(clean, mode, f"结算千分合同-{mode}"))
        settled[mode] = request(base, f"/api/blueprints/{plan['id']}/rehearse", {})
    assert all(run["receipt"]["status"] == "passed" for run in settled.values())
    matched = request(base, f"/api/rehearsals/compare?left={settled['exact']['id']}&right={settled['round']['id']}")
    assert matched["same_bytes"] and all(t["state"] == "equal" for t in matched["tables"])
    settle_seal = request(base, f"/api/rehearsals/{settled['exact']['id']}/seal", {})
    settle_data = request(base, f"/api/imprints/{settle_seal['id']}/image", raw=True)
    with image_connection(settle_data) as db:
        total = db.execute("SELECT sum(mass_mg) FROM piece_milli").fetchone()[0]
    before_total = sum(text_to_milli_fraction(text) for _, text in [(531, "1.250"), (532, "2.750"), (533, "-3.000")])
    assert total == before_total == 1000
    return {"contracts": {mode: runs[mode]["receipt"]["status"] for mode in ("exact", "round", "block")},
            "rows": rows, "cells": cells,
            "sealed": {"round": exported["id"], "edge": edge_seal["id"], "settlement_exact": settle_seal["id"]},
            "settlement": {"same_bytes": matched["same_bytes"], "total_milli": total},
            "edge_milli": [str(value) for value in milli],
            "overflow": {"code": over_error["code"], "source_key": over_error["details"]["source_key"]}}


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


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                 activate, rollback, history, workspace, decimal)}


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
