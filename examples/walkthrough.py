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


BUDGET_DOC = {"cell": {"field_values": 4, "rows": 2}, "plan": {"field_values": 4, "rows": 3}}


def trim_remarks(draft):
    draft["title"] = "删备注完整搬行"
    for index in (0, 2):
        target = draft["targets"][index]
        target["columns"] = [column for column in target["columns"] if column["name"] not in {"note", "memo"}]


def abandon_rows(draft):
    draft["title"] = "放弃空备注子行"
    draft["targets"][1]["drop"] = [{"column": "coating", "null": True}]
    draft["targets"][2]["drop"] = [{"column": "memo", "null": True}, {"column": "reading", "equals": 2}]


def budget(base):
    assert request(base, "/api/budget")["budget"] is None
    posted = request(base, "/api/budget", BUDGET_DOC)
    assert posted["document"] == BUDGET_DOC
    assert request(base, "/api/budget")["budget"]["digest"] == posted["digest"]

    # 方案一：删备注但完整搬行，只损失字段值
    first = plan(base, trim_remarks)
    assert first["impact"]["losses"]["totals"] == {"field_values": 4, "rows": 0}
    run = request(base, f"/api/blueprints/{first['id']}/rehearse", {})
    assert run["receipt"]["status"] == "passed" and run["receipt"]["budget"]["digest"] == posted["digest"]
    denied = request(base, f"/api/rehearsals/{run['id']}/seal", {}, expected=400)
    assert denied["error"]["code"] == "loss_approval"
    approval = request(base, f"/api/blueprints/{first['id']}/approve", {})
    assert approval["budget"] == posted["digest"]
    sealed = request(base, f"/api/rehearsals/{run['id']}/seal", {})
    assert sealed["certificate"]["budget"]["digest"] == posted["digest"]

    # 方案二：明确放弃部分子行（空备注与空 BLOB），同一子行被多条规则命中只计一次
    second = plan(base, abandon_rows)
    cells = {cell["source"]: cell for cell in second["impact"]["losses"]["cells"]}
    assert cells["assay"]["rows"] == 1 and [rule["hits"] for rule in cells["assay"]["rules"]] == [1, 1]
    assert cells["ingot"]["rows"] == 2 and cells["ingot"]["field_values"] == 0
    request(base, f"/api/blueprints/{second['id']}/approve", {})
    run = request(base, f"/api/blueprints/{second['id']}/rehearse", {})
    assert run["receipt"]["status"] == "passed"
    assert [table["rows"] for table in run["receipt"]["tables"]] == [3, 2, 2]
    request(base, f"/api/rehearsals/{run['id']}/seal", {})

    # 整份计划层超额：子行放弃合计超出计划层上限
    def abandon_more(draft):
        abandon_rows(draft)
        draft["title"] = "放弃更多子行"
        draft["targets"][2]["drop"].append({"column": "memo", "equals": "留痕"})

    third = plan(base, abandon_more)
    error = request(base, f"/api/blueprints/{third['id']}/rehearse", {})["receipt"]["error"]
    assert error["code"] == "loss_budget" and error["stage"] == "budget" and error["details"]["layer"] == "plan"

    # 收紧炉格层后方案二卡在炉格层；旧版本预算的凭证不再放行
    tighter = request(base, "/api/budget", {"cell": {"field_values": 4, "rows": 1},
                                            "plan": {"field_values": 4, "rows": 3}})
    error = request(base, f"/api/blueprints/{second['id']}/rehearse", {})["receipt"]["error"]
    assert error["code"] == "loss_budget" and error["details"]["layer"] == "cell"
    assert error["details"]["violations"][0]["table"] == "ingot"
    stale = request(base, f"/api/rehearsals/{sealed['rehearsal']}/seal", {}, expected=409)
    assert stale["error"]["code"] == "budget_version"

    # 预算变化后重新核对：按新版本重批、重演并封存方案一
    request(base, f"/api/blueprints/{first['id']}/approve", {})
    rerun = request(base, f"/api/blueprints/{first['id']}/rehearse", {})
    assert rerun["receipt"]["status"] == "passed" and rerun["receipt"]["budget"]["digest"] == tighter["digest"]
    request(base, f"/api/rehearsals/{rerun['id']}/seal", {})

    # 通道切换同样核对预算版本，恢复原版本后放行
    lane = request(base, "/api/lanes", {"name": "pilot", "source": sealed["certificate"]["source"]})
    path = f"/api/lanes/{lane['name']}/activate"
    blocked = request(base, path, {"generation": 0, "imprint": sealed["id"]}, expected=409)
    assert blocked["error"]["code"] == "budget_version"
    restored = request(base, "/api/budget", BUDGET_DOC)
    assert restored["digest"] == posted["digest"]
    done = request(base, path, {"generation": 0, "imprint": sealed["id"]})
    assert done["generation"] == 1 and done["active"] == sealed["checksum"]
    return {"schemes": 2, "blocked_layers": ["plan", "cell"], "lane_generation": done["generation"]}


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
    assert before.pop("budget") is None
    assert all(not records for records in before.values())
    exported, lane = open_lane(base)
    after = request(base, "/api/workspace")
    assert after.pop("budget") is None
    assert {key: len(rows) for key, rows in after.items()} == {
        "cartridges": 1, "blueprints": 2, "rehearsals": 2, "imprints": 1, "lanes": 1,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, budget, rehearse, compare, seal, download, activate, rollback, history, workspace)}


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
