"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import base64
import hashlib
import json
import math
import re
import sqlite3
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


CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


def offline_scalar(value):
    """独立复现工作台的标量编码，离线核对不依赖 tenontrace 包。"""
    if value is None:
        return ["null", None]
    if isinstance(value, int):
        return ["integer", str(value)]
    if isinstance(value, float):
        return ["real", (0.0 if value == 0 else value).hex()]
    if isinstance(value, str):
        return ["text", value]
    return ["blob", base64.b64encode(value).decode("ascii")]


def offline_cast(value, cast):
    if value is None or cast == "keep":
        return value
    if cast == "integer_text":
        return str(value)
    if cast == "text_integer":
        if not isinstance(value, str) or not CANONICAL_INTEGER.fullmatch(value):
            raise ValueError("文本不是规范十进制整数")
        return int(value)
    real = float(value)
    if not math.isfinite(real) or int(real) != value:
        raise ValueError("整数无法以实数无损表示")
    return real


def offline_check(document, source_path, candidate_path):
    """只凭下载的证据 JSON、来源快照和候选库，人工可独立复核选中的行。"""
    canonical = {k: v for k, v in document.items() if k != "projection_sha256"}
    assert hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest() == document["projection_sha256"]
    assert hashlib.sha256(Path(source_path).read_bytes()).hexdigest() == document["source"]
    assert hashlib.sha256(Path(candidate_path).read_bytes()).hexdigest() == document["candidate"]
    checked_rows = checked_cells = 0
    converted = kept = literal = 0
    with sqlite3.connect(source_path) as src, sqlite3.connect(candidate_path) as cand:
        for section in document["tables"]:
            for row in section["rows"]:
                checked_rows += 1
                key_columns = section["source_key_columns"]
                predicate = " AND ".join(f'"{col}" IS ?' for col in key_columns)
                key_values = [None if cell[0] == "null" else
                              base64.b64decode(cell[1]) if cell[0] == "blob" else
                              float.fromhex(cell[1]) if cell[0] == "real" else
                              int(cell[1]) if cell[0] == "integer" else cell[1]
                              for cell in row["source_key"]]
                source_row = src.execute(
                    f'SELECT * FROM "{section["source"]}" WHERE {predicate}', key_values).fetchone()
                source_names = [item[1] for item in src.execute(f'PRAGMA table_info("{section["source"]}")')]
                source_values = dict(zip(source_names, source_row))
                target_names = [cell["target"] for cell in row["cells"]]
                target_predicate = " AND ".join(f'"{col}" IS ?' for col in section["key"])
                target_key = [next(c for c in row["cells"] if c["target"] == col)["candidate"]
                              for col in section["key"]]
                target_key_values = [None if cell[0] == "null" else
                                     base64.b64decode(cell[1]) if cell[0] == "blob" else
                                     float.fromhex(cell[1]) if cell[0] == "real" else
                                     int(cell[1]) if cell[0] == "integer" else cell[1]
                                     for cell in target_key]
                candidate_row = cand.execute(
                    f'SELECT {", ".join(chr(34) + n + chr(34) for n in target_names)} '
                    f'FROM "{section["target"]}" WHERE {target_predicate}', target_key_values).fetchone()
                candidate_values = dict(zip(target_names, candidate_row))
                for cell in row["cells"]:
                    checked_cells += 1
                    if "literal" in cell["rule"]:
                        expected = cell["rule"]["literal"]
                        assert cell["outcome"] == "literal" and cell["origin"] is None
                        literal += 1
                    else:
                        expected = offline_cast(source_values[cell["rule"]["column"]], cell["rule"]["cast"])
                        assert offline_scalar(source_values[cell["rule"]["column"]]) == cell["origin"]
                        if cell["outcome"] == "converted":
                            converted += 1
                        else:
                            assert cell["outcome"] == "kept"
                            kept += 1
                    assert offline_scalar(expected) == cell["candidate"]
                    assert offline_scalar(candidate_values[cell["target"]]) == cell["candidate"]
    return {"checked_rows": checked_rows, "checked_cells": checked_cells,
            "kept": kept, "converted": converted, "literal": literal,
            "projection_sha256": document["projection_sha256"]}


def projection(base, tmpdir):
    passed = run(base)
    rehearsal_id = passed["id"]
    view = request(base, f"/api/rehearsals/{rehearsal_id}/projection")
    downloaded = request(base, f"/api/rehearsals/{rehearsal_id}/projection/download", raw=True)
    assert json.loads(downloaded) == view, "页面 JSON 与下载字节必须是同一份证据"
    cover = view["coverage"]
    assert cover["composite_key_tables"] == 2 and cover["null_cells"] >= 4 and cover["blob_cells"] >= 1
    assert cover["converted_cells"] == 3 and cover["kept_cells"] and cover["literal_cells"] == 3
    assert cover["selected_rows"] == 9 and cover["source_rows"] == 10
    assert {case for case in cover["cases"]} >= {"空值单元格", "BLOB 二进制单元格",
                                                 "原值发生转换的单元格", "保留原值（含复合键）的单元格"}
    converted = [cell for section in view["tables"] for row in section["rows"] for cell in row["cells"]
                 if cell["outcome"] == "converted"]
    assert all(cell["origin"][0] == "text" and cell["candidate"][0] == "integer" for cell in converted)
    assert any(cell["target"] == "mass_mg" and cell["origin"] == ["text", "1250"]
               and cell["candidate"] == ["integer", "1250"] for cell in converted)
    blobs = [cell for section in view["tables"] for row in section["rows"] for cell in row["cells"]
             if cell["candidate"][0] == "blob"]
    assert blobs and all(cell["outcome"] == "kept" for cell in blobs)
    blocked = run(base, invalid_values)
    missing = request(base, f"/api/rehearsals/{blocked['id']}/projection", expected=404)
    assert missing["error"]["code"] == "not_found"
    verdict = request(base, f"/api/rehearsals/{rehearsal_id}/projection/verify", {})
    assert verdict["status"] == "matched" and verdict["checked_rows"] == 9 and not verdict["mismatches"]
    source_path = Path(tmpdir) / "source.sqlite"
    candidate_path = Path(tmpdir) / "candidate.sqlite"
    source_path.write_bytes(request(base, f"/api/cartridges/{view['source']}/image", raw=True))
    sealed = request(base, f"/api/rehearsals/{rehearsal_id}/seal", {})
    candidate_path.write_bytes(request(base, f"/api/imprints/{sealed['id']}/image", raw=True))
    offline = offline_check(view, source_path, candidate_path)
    assert offline["checked_rows"] == 9 and offline["converted"] == 3 and offline["literal"] == 3
    return {"rehearsal": rehearsal_id, "coverage": cover, "verify": verdict["status"],
            "offline": offline, "projection_sha256": view["projection_sha256"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                 activate, rollback, history, workspace, projection)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=[*FLOWS, "projection_restart"])
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
        state = Path(tmp) / "control.sqlite"
        if flow == "history":
            with workbench(state) as base:
                rollback(base)
            with workbench(state) as base:
                result = history(base)
        elif flow == "projection_restart":
            with workbench(state) as base:
                first = projection(base, tmp)
            with workbench(state) as base:
                reopened = request(base, f"/api/rehearsals/{first['rehearsal']}/projection")
                assert reopened["projection_sha256"] == first["projection_sha256"]
                verdict = request(base, f"/api/rehearsals/{first['rehearsal']}/projection/verify", {})
                assert verdict["status"] == "matched"
                result = {"reopened_sha256": reopened["projection_sha256"],
                          "verify": verdict["status"], "offline": first["offline"]}
        else:
            with workbench(state) as base:
                result = projection(base, tmp) if flow == "projection" else FLOWS[flow](base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
