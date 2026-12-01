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
from tenontrace.sample_data import raw_example, raw_example_rowshift, raw_example_variant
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
    furnace_preview = request(base, f"/api/cartridges/{source}/rows/furnace")
    ingot_preview = request(base, f"/api/cartridges/{source}/rows/ingot")
    missing = request(base, f"/api/cartridges/{source}/rows/missing", expected=400)
    assert tables["furnace"]["primary_key"] == ["cell", "epoch"]
    assert tables["ingot"]["foreign_keys"][0]["references"] == ["cell", "epoch"]
    assert ingot_preview["rows"][0][-1] == ["blob", "APM="] and ingot_preview["rows"][-1][1] == ["null", None]
    assert furnace_preview["columns"][-1] == "grade"
    assert missing["error"]["code"] == "unknown_table"
    return {"tables": list(tables), "ingot_rows": ingot_preview["total"]}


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
    draft["targets"][0]["columns"] = [
        column for column in draft["targets"][0]["columns"] if column["name"] != "note"]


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
        "export_grants": 0, "export_issues": 0,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


REDACTION_SCOPE = {"redactions": [
    {"table": "heat_cell", "columns": ["grade"]},
    {"table": "cast_piece", "columns": ["mass_mg", "coating"]},
]}
# A scope that explicitly tolerates a table which one candidate may have dropped.
OPTIONAL_SCOPE = {"redactions": [
    {"table": "heat_cell", "columns": ["grade"]},
    {"table": "cast_piece", "columns": ["coating"]},
    {"table": "assay_log", "columns": ["memo"], "allow_missing": True},
]}


def _rehearse_source(base, data, mutate=None):
    cartridge = request(base, "/api/cartridges", data)
    draft = demo(base)["blueprint"]
    draft["source"] = cartridge["digest"]
    if mutate:
        mutate(draft)
    entry = request(base, "/api/blueprints", draft)
    return request(base, f"/api/blueprints/{entry['id']}/rehearse", {})


def _row_map(export, table_name):
    table = next(item for item in export["tables"] if item["table"] == table_name)
    return table, {tuple(row["key"]): row for row in table["rows"]}


def _cell(row, column):
    return next(cell for cell in row["cells"] if cell["column"] == column)


def redacted_export(base):
    # Two candidates: the second snapshot changes only one coating BLOB.
    left = _rehearse_source(base, raw_example())
    right = _rehearse_source(base, raw_example_variant())
    assert left["receipt"]["status"] == right["receipt"]["status"] == "passed"
    assert left["receipt"]["candidate"] != right["receipt"]["candidate"]

    # Two independent grants, each with its own random key.
    grant_a = request(base, "/api/export-grants", REDACTION_SCOPE)
    grant_b = request(base, "/api/export-grants", REDACTION_SCOPE)
    assert grant_a["id"] != grant_b["id"] and "secret" not in grant_a and "secret" not in grant_b
    issue_a = request(base, "/api/export-issues",
                      {"grant": grant_a["id"], "left": left["id"], "right": right["id"]})
    issue_b = request(base, "/api/export-issues",
                      {"grant": grant_b["id"], "left": left["id"], "right": right["id"]})
    assert issue_a["grant"]["id"] == grant_a["id"] and issue_b["grant"]["id"] == grant_b["id"]
    # Stored historical receipts stay untouched and remain traceable from the export.
    assert issue_a["left"] == {"rehearsal": left["id"], "candidate": left["receipt"]["candidate"],
                               "plan_sha256": left["receipt"]["plan_sha256"]}
    assert issue_a["right"]["rehearsal"] == right["id"]
    assert request(base, f"/api/export-issues/{issue_a['issue']}") == {
        key: value for key, value in issue_a.items() if key != "issue"}
    assert request(base, f"/api/export-grants/{grant_a['id']}") == grant_a

    # Original sensitive values never appear inside a hidden cell; only HMAC tags or null survive.
    hidden_tags = [tag for table in issue_a["tables"] for row in table["rows"]
                   for cell in row["cells"] for tag in (cell["left"], cell["right"])]
    for original in ("1250", "1500", "990", "100", "slate", "opal", "hot", "cold"):
        assert original not in [tag for tag in hidden_tags if tag]
    for tag in hidden_tags:
        assert tag is None or tag == "null" or tag.startswith("hmac16")
    # Raw BLOB encodings cannot appear anywhere in the document either.
    text = json.dumps(issue_a, ensure_ascii=False)
    for encoded in ("APM=", "EQ==", "MRA=", "TA==", "00f3", "2a7e", "00F3", "2A7E"):
        assert encoded not in text, encoded
    heat, heat_rows = _row_map(issue_a, "heat_cell")
    piece, piece_rows = _row_map(issue_a, "cast_piece")

    # Low-cardinality enum: equal values get equal tags inside one grant, values stay hidden.
    grade_hot_a = _cell(heat_rows[("r04", 3)], "grade")
    grade_hot_b = _cell(heat_rows[("r04", 4)], "grade")
    grade_cold = _cell(heat_rows[("s12", 4)], "grade")
    assert grade_hot_a["verdict"] == grade_hot_b["verdict"] == "equal"
    assert grade_hot_a["left"] == grade_hot_b["left"] and grade_hot_a["left"] != grade_cold["left"]
    assert all(tag.startswith("hmac16") for tag in (grade_hot_a["left"], grade_cold["left"]))

    # Same NULL on both sides is an explicit equal null marker, never an HMAC tag.
    coating_402 = _cell(piece_rows[(402,)], "coating")
    assert coating_402["left"] == coating_402["right"] == "null"
    assert coating_402["verdict"] == "equal"

    # Same BLOB unchanged vs BLOB changed, with the hidden weight column equal across candidates.
    coating_403 = _cell(piece_rows[(403,)], "coating")
    coating_401 = _cell(piece_rows[(401,)], "coating")
    mass_401 = _cell(piece_rows[(401,)], "mass_mg")
    assert coating_403["verdict"] == "equal" and coating_403["left"] == coating_403["right"]
    assert coating_401["verdict"] == "changed" and coating_401["left"] != coating_401["right"]
    assert mass_401["verdict"] == "equal" and mass_401["left"] == mass_401["right"]
    assert heat["state"] == "equal" and piece["state"] == "changed"

    # Tags are unlinkable across grants, so enum constants cannot be reversed from the outside.
    heat_b, heat_rows_b = _row_map(issue_b, "heat_cell")
    assert _cell(heat_rows_b[("r04", 3)], "grade")["left"] != grade_hot_a["left"]
    assert _cell(heat_rows_b[("r04", 3)], "grade")["verdict"] == "equal"

    # Row-level undecided: a key present on only one side cannot be judged.
    shifted = _rehearse_source(base, raw_example_rowshift())
    issue_shift = request(base, "/api/export-issues",
                          {"grant": grant_a["id"], "left": left["id"], "right": shifted["id"]})
    _, shifted_piece = _row_map(issue_shift, "cast_piece")
    missing_row = shifted_piece[(404,)]
    added_row = shifted_piece[(405,)]
    assert missing_row["present"] == {"left": True, "right": False}
    assert added_row["present"] == {"left": False, "right": True}
    assert missing_row["verdict"] == added_row["verdict"] == "undecided"
    assert all(cell["verdict"] == "undecided" for cell in missing_row["cells"])
    assert missing_row["cells"][0]["right"] is None and added_row["cells"][0]["left"] is None

    # Table-level undecided: assay_log is dropped on one side; the grant marks it optional.
    dropped = _rehearse_source(base, raw_example_variant(), drop_assay)
    grant_optional = request(base, "/api/export-grants", OPTIONAL_SCOPE)
    issue_drop = request(base, "/api/export-issues",
                         {"grant": grant_optional["id"], "left": left["id"], "right": dropped["id"]})
    scoped = {table["table"]: table["state"] for table in issue_drop["tables"]}
    assert scoped["assay_log"] == "undecided"
    assay_table = next(table for table in issue_drop["tables"] if table["table"] == "assay_log")
    assert assay_table["rows"] == []

    # A strict scope that names a dropped table is rejected rather than silently dropping it.
    strict = {"redactions": [{"table": "assay_log", "columns": ["memo"]}]}
    strict_grant = request(base, "/api/export-grants", strict)
    rejected = request(base, "/api/export-issues",
                       {"grant": strict_grant["id"], "left": left["id"], "right": dropped["id"]}, expected=400)
    assert rejected["error"]["code"] == "redaction_scope"
    blocked = request(base, "/api/export-issues",
                      {"grant": grant_a["id"], "left": left["id"], "right": left["id"]}, expected=400)
    assert blocked["error"]["code"] == "export_same_rehearsal"
    return {"grants": [grant_a["id"], grant_b["id"], grant_optional["id"]],
            "issues": [issue_a["issue"], issue_b["issue"], issue_shift["issue"], issue_drop["issue"]],
            "verdicts": scoped, "row_undecided": missing_row["verdict"],
            "changed_blob": coating_401["verdict"], "null_equal": coating_402["verdict"]}


FLOWS = {f.__name__: f for f in (
    register, catalog, freeze, impact, rehearse, compare, seal, download,
    activate, rollback, history, workspace, redacted_export)}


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
