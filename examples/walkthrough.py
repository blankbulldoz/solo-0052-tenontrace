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
from tenontrace.sample_data import example_blueprint, raw_example, raw_example_alt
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


def sealed_imprint(base, source_digest, mutate=None):
    """从一份来源冻结计划、演练并封存，返回封存凭证。"""
    draft = example_blueprint(source_digest)
    if mutate:
        mutate(draft)
    blueprint = request(base, "/api/blueprints", draft)
    run = request(base, f"/api/blueprints/{blueprint['id']}/rehearse", {})
    assert run["receipt"]["status"] == "passed"
    return request(base, f"/api/rehearsals/{run['id']}/seal", {})


def recovery(base):
    # 两批来源：第一批锭样快照与第二批炉位快照，结构相同、字节不同。
    first = request(base, "/api/cartridges", raw_example())
    second = request(base, "/api/cartridges", raw_example_alt())
    source_a, source_b = first["digest"], second["digest"]
    assert source_a != source_b

    imprint_a1 = sealed_imprint(base, source_a)
    imprint_a2 = sealed_imprint(base, source_a, drop_assay)
    imprint_b1 = sealed_imprint(base, source_b)

    lane = request(base, "/api/lanes", {"name": "pilot", "source": source_a,
                                        "window_depth": 4, "window_policy": "lineage"})
    assert lane["generation"] == 0 and lane["window_depth"] == 4 and lane["window_policy"] == "lineage"
    lane_name = lane["name"]

    def act(operation, payload, *, expected=200):
        return request(base, f"/api/lanes/{lane_name}/{operation}", payload, expected=expected)

    # 第一代：切换到同源候选 A1。
    lane = act("activate", {"generation": 0, "imprint": imprint_a1["id"]})
    assert lane["generation"] == 1 and lane["active"] == imprint_a1["checksum"]
    # 第二代：回退到来源 A，才能切换另一候选。
    lane = act("rollback", {"generation": 1})
    assert lane["generation"] == 2 and lane["active"] == source_a
    # 第三代：切换到同源候选 A2（窗口内更早的同源旧候选）。
    lane = act("activate", {"generation": 2, "imprint": imprint_a2["id"]})
    assert lane["generation"] == 3 and lane["active"] == imprint_a2["checksum"]
    # 第四代：回退前驱，回到 A 原始镜像。
    lane = act("rollback", {"generation": 3})
    assert lane["generation"] == 4 and lane["active"] == source_a

    preview = request(base, f"/api/lanes/{lane_name}")["window"]
    assert preview["policy"] == "lineage" and preview["generations"] == [4, 3, 2, 1]
    assert [target["generation"] for target in preview["targets"]] == [4, 3, 2, 1]
    assert all(target["same_lineage"] for target in preview["targets"])
    assert preview["rejected"] == []

    # 第五代：跨代恢复到第 1 代（A1），跨越第 4、3、2 代的历史视图。
    lane = act("restore", {"generation": 4, "target_generation": 1})
    assert lane["generation"] == 5 and lane["active"] == imprint_a1["checksum"]
    log = request(base, f"/api/lanes/{lane_name}")
    restore_event = log["events"][0]
    assert restore_event["action"] == "restore"
    assert restore_event["note"] == {"policy": "lineage", "target_generation": 1,
                                     "crossed_generations": [4, 3, 2], "lineage": source_a}

    # 回到原始镜像后改挂第二批来源。
    lane = act("rollback", {"generation": 5})
    assert lane["active"] == source_a and lane["head"] is None
    lane = act("rebase", {"generation": 6, "source": source_b})
    assert lane["generation"] == 7 and lane["origin"] == source_b and lane["active"] == source_b
    rebase_event = request(base, f"/api/lanes/{lane_name}")["events"][0]
    assert rebase_event["action"] == "rebase" and rebase_event["lineage"] == source_b
    assert rebase_event["origin_snapshot"] == source_a
    # 换来源后仍在原始镜像时不能再次换来源到自身。
    assert act("rebase", {"generation": 7, "source": source_b}, expected=409)["error"]["code"] == "unchanged"

    # 第八代：在新来源上切换 B1。
    lane = act("activate", {"generation": 7, "imprint": imprint_b1["id"]})
    assert lane["generation"] == 8 and lane["active"] == imprint_b1["checksum"]

    view = request(base, f"/api/lanes/{lane_name}")
    window = view["window"]
    # 窗口最近四代 = 8、7、6、5；其中第 6、5 代来自旧批次 A。
    assert window["generations"] == [8, 7, 6, 5]
    lineage_targets = {target["generation"]: target for target in window["targets"]}
    assert set(lineage_targets) == {8, 7}
    assert all(target["lineage"] == source_b for target in window["targets"])
    assert {row["generation"]: row["reason"] for row in window["rejected"]} == {
        6: "outside_lineage", 5: "outside_lineage"}

    # 同源口径下，旧批次候选即使曾在本通道生效也不得越权恢复。
    denied = act("restore", {"generation": 8, "target_generation": 5}, expected=409)
    assert denied["error"]["code"] == "outside_lineage"
    assert denied["error"]["details"]["lineage"] == source_a

    # 切换为“曾经生效顺序”口径后，旧批次候选重新可用。
    lane = request(base, f"/api/lanes/{lane_name}/window", {"window_policy": "history"})
    assert lane["window_policy"] == "history"
    window = request(base, f"/api/lanes/{lane_name}")["window"]
    assert [target["generation"] for target in window["targets"]] == [8, 7, 6, 5]
    assert window["rejected"] == []

    # 第九代：跨代恢复到旧批次的第 6 代（原始镜像 A）。
    lane = act("restore", {"generation": 8, "target_generation": 6})
    assert lane["generation"] == 9 and lane["active"] == source_a
    restore_event = request(base, f"/api/lanes/{lane_name}")["events"][0]
    assert restore_event["note"]["crossed_generations"] == [8, 7]
    assert restore_event["note"]["policy"] == "history"

    # 交错防护：拿着过期代数恢复必须被拒，刷新后窗口视图重新计算。
    stale = act("restore", {"generation": 8, "target_generation": 7}, expected=409)
    assert stale["error"]["code"] == "stale_generation"
    # 把窗口缩到 3 代，第 5 代落到窗口外，旧视图里的目标不再可恢复。
    request(base, f"/api/lanes/{lane_name}/window", {"window_depth": 3})
    outside = act("restore", {"generation": 9, "target_generation": 5}, expected=409)
    assert outside["error"]["code"] == "outside_window"
    assert outside["error"]["details"]["window_generations"] == [9, 8, 7]

    # 跨代恢复后仍可回退前驱，并保留换来源前的原始来源事实。
    lane = act("rollback", {"generation": 9})
    assert lane["generation"] == 10 and lane["active"] == imprint_b1["checksum"]
    lane = act("rollback", {"generation": 10})
    assert lane["active"] == source_b and lane["head"] is not None

    page = request(base, "/", raw=True).decode()
    js = request(base, "/static/lane.js", raw=True).decode()
    assert 'id="restore-lane"' in page and 'id="window-config"' in page and 'id="rebase-lane"' in page
    assert "recovery-window" in js and "crossed_generations" in js

    history = request(base, f"/api/lanes/{lane_name}")
    actions = [event["action"] for event in history["events"]]
    assert actions[0] == "rollback" and "restore" in actions and "rebase" in actions
    return {"generation": history["lane"]["generation"], "events": len(actions),
            "lineages": sorted({source_a, source_b})}


FLOWS = {f.__name__: f for f in (
    register, catalog, freeze, impact, rehearse, compare, seal, download,
    activate, rollback, recovery, history, workspace)}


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
