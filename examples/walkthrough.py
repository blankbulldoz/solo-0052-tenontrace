"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import copy
import json
import shutil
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
from tenontrace.maintenance import disk
from tenontrace.sample_data import example_blueprint, raw_example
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


def deploy(base):
    """部署练习库：通过、封存、两条通道共享同一镜像，其中一条先回退到来源。

    同时留一份未交付试跑和一份阻塞凭证，维护时前者可清、后者不含候选。
    """
    entry = run(base)
    sealed = request(base, f"/api/rehearsals/{entry['id']}/seal", {})
    source = sealed["certificate"]["source"]
    request(base, "/api/lanes", {"name": "pilot", "source": source})
    pilot = request(base, "/api/lanes/pilot/activate", {"generation": 0, "imprint": sealed["id"]})
    request(base, "/api/lanes", {"name": "drill", "source": source})
    request(base, "/api/lanes/drill/activate", {"generation": 0, "imprint": sealed["id"]})
    drill = request(base, "/api/lanes/drill/rollback", {"generation": 1})
    trial = run(base, lambda draft: draft["targets"][-1]["columns"].__setitem__(
        -1, {**draft["targets"][-1]["columns"][-1], "from": {"literal": "trial"}}))
    blocked = run(base, invalid_values)
    return {"entry": entry, "sealed": sealed, "pilot": pilot, "drill": drill,
            "trial": trial, "blocked": blocked}


def mirror(base, identity):
    data = request(base, f"/api/imprints/{identity}/image", raw=True)
    return digest(data), len(data)


def maintain_flow(base, state, *, remount):
    """先列可清范围，再维护；重开控制库后核对两条通道仍能下载摘要并回退。"""
    delivered = deploy(base)
    entry, sealed, trial = (delivered[key] for key in ("entry", "sealed", "trial"))
    assert delivered["pilot"]["generation"] == 1 and delivered["pilot"]["active"] == sealed["checksum"]
    assert delivered["drill"]["generation"] == 2 and delivered["drill"]["active"] == delivered["drill"]["origin"]
    blocked = delivered["blocked"]["receipt"]
    assert blocked["status"] == "blocked" and blocked["candidate"] is None
    before = request(base, "/api/maintenance")
    trial_bytes = next(image["bytes"] for image in before["images"] if image["digest"] == trial["candidate"])
    assert trial_bytes == sum(item["bytes"] for item in before["trials"])
    sealed_row = next(image for image in before["images"] if image["digest"] == sealed["checksum"])
    assert sealed_row["retained"] and any("封存" in reason for reason in sealed_row["reasons"])
    assert any("当前指针" in reason for reason in sealed_row["reasons"])
    assert any("drill" in reason for reason in sealed_row["reasons"]), sealed_row["reasons"]
    assert before["disk"]["wal"] == 0
    deployed = disk(state)
    result = request(base, "/api/maintenance", {})
    assert [item["candidate"] for item in result["pruned"]] == [trial["candidate"]]
    assert result["reclaimed_bytes"] == trial_bytes
    assert result["disk"]["after"]["main"] < result["disk"]["before"]["main"]
    assert result["before"]["free_bytes"] == 0 and result["staged"]["free_bytes"] > 0
    assert result["after"]["free_bytes"] == 0 and result["after"]["freelist_pages"] == 0
    assert result["wal"]["truncate"]["wal"] == 0
    assert result["ledger"]["recorded"]
    replay = request(base, "/api/maintenance", {})
    assert replay["pruned"] == [] and not replay["ledger"]["recorded"]
    unsealed = request(base, f"/api/rehearsals/{trial['id']}")
    assert unsealed["receipt"]["status"] == "pruned" and unsealed["candidate"] is None
    kept = request(base, f"/api/rehearsals/{entry['id']}")
    assert kept["candidate"] == sealed["checksum"] and kept["receipt"]["status"] == "passed"
    assert mirror(base, sealed["id"]) == (sealed["checksum"], sealed_row["bytes"])
    origin = request(base, f"/api/cartridges/{sealed['certificate']['source']}/image", raw=True)
    assert digest(origin) == sealed["certificate"]["source"]
    # 重开：同一控制库、新的服务实例；两条通道各自恢复，共享镜像仍可下载与回退。
    with remount() as reopened:
        assert request(reopened, "/api/maintenance")["trials"] == []
        assert mirror(reopened, sealed["id"]) == (sealed["checksum"], sealed_row["bytes"])
        pilot = request(reopened, "/api/lanes/pilot")
        assert pilot["lane"]["generation"] == 1 and pilot["lane"]["active"] == sealed["checksum"]
        assert digest(request(reopened, "/api/lanes/pilot/image", raw=True)) == sealed["checksum"]
        drill = request(reopened, "/api/lanes/drill")
        assert drill["lane"]["generation"] == 2 and drill["lane"]["active"] == drill["lane"]["origin"]
        assert digest(request(reopened, "/api/lanes/drill/image", raw=True)) == drill["lane"]["origin"]
        back = request(reopened, "/api/lanes/pilot/rollback", {"generation": 1})
        assert back["generation"] == 2 and back["active"] == back["origin"] == sealed["certificate"]["source"]
        history = request(reopened, "/api/lanes/pilot")
        assert [event["action"] for event in history["events"]] == ["rollback", "activate"]
        drill_again = request(reopened, "/api/lanes/drill/rollback", {"generation": 2}, expected=409)
        assert drill_again["error"]["code"] == "no_predecessor"
        assert mirror(reopened, sealed["id"]) == (sealed["checksum"], sealed_row["bytes"])
    return {"sealed": sealed["id"], "trial": trial["id"], "reclaimed_bytes": result["reclaimed_bytes"],
            "main_bytes": [result["disk"]["before"]["main"], result["disk"]["after"]["main"]],
            "free_pages": [result["before"]["freelist_pages"], result["staged"]["freelist_pages"],
                           result["after"]["freelist_pages"]],
            "wal_bytes": [result["wal"]["before"]["wal"], result["wal"]["vacuum"]["wal"],
                          result["wal"]["truncate"]["wal"]],
            "lanes": {"pilot": "candidate→origin", "drill": "origin"}, "blocked": blocked["error"]["code"]}


def maintain(base):
    """单进程入口：不重开，直接核对维护后的摘要与回退。"""
    with TemporaryDirectory(prefix="tenon-maintain-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as opened:
            return maintain_flow(opened, state, remount=lambda: workbench(state))


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                activate, rollback, history, workspace, maintain)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=FLOWS)
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
        state = Path(tmp) / "control.sqlite"
        if flow == "maintain":
            with workbench(state) as base:
                result = maintain_flow(base, state, remount=lambda: workbench(state))
        else:
            with workbench(state) as base:
                result = rollback(base) if flow == "history" else FLOWS[flow](base)
            if flow == "history":
                with workbench(state) as base:
                    result = history(base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
