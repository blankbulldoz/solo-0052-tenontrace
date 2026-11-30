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
from tenontrace.revival_sample import archived_image, evolved_image, forward_blueprint, revival_draft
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
        "revivals": 0,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


def revival_stage(base):
    """登记留档旧库、改键前向计划与继续写入的新镜像，返回三个摘要与计划编号。"""
    archive = request(base, "/api/cartridges", archived_image())
    current = request(base, "/api/cartridges", evolved_image())
    frozen = request(base, "/api/blueprints", forward_blueprint(archive["digest"]))
    return archive["digest"], current["digest"], frozen["id"]


def revival_block(base):
    """不补录缺证必填字段：恢复必须阻塞，且不产出任何旧形状制品。"""
    archive, current, plan_id = revival_stage(base)
    registered = request(base, "/api/revivals", revival_draft(current, plan_id))
    blocked = request(base, f"/api/revivals/{registered['id']}/run", {})
    receipt = blocked["receipt"]
    assert receipt["status"] == "blocked" and receipt["image"] is None
    assert receipt["error"]["code"] == "revival_missing"
    gap = receipt["error"]["details"]["gaps"][0]
    assert gap["table"] == "furnace" and gap["column"] == "note" and gap["required"] is True
    download = request(base, f"/api/revivals/{registered['id']}/image", expected=409)
    assert download["error"]["code"] == "revival_blocked"
    return {"revival": registered["id"], "gap": gap["column"], "has_image": False}


def revival_restore(base):
    """补录缺证字段后产出可打开的旧形状库，三类行与逐格来源都可核对。"""
    archive, current, plan_id = revival_stage(base)
    draft = revival_draft(current, plan_id, supplied=True)
    registered = request(base, "/api/revivals", draft)
    passed = request(base, f"/api/revivals/{registered['id']}/run", {})
    receipt = passed["receipt"]
    assert receipt["status"] == "passed" and receipt["row_classes"] == {
        "matched": 7, "inserted": 3, "deleted": 3}
    # 同一计划重复执行保持同一凭证（恢复不可变、可重做）。
    assert request(base, f"/api/revivals/{registered['id']}/run", {}) == passed
    data = request(base, f"/api/revivals/{registered['id']}/image", raw=True)
    assert digest(data) == receipt["image"]
    with image_connection(data) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        # 改键 501 经键桥接还原为旧键 401，并按留档策略保留旧炉格与批次。
        assert db.execute("SELECT cell, epoch, batch_ref FROM ingot WHERE serial=401").fetchone() == \
            ("r04", 3, "slate")
        # 老删除行 403 整行从留档找回；新插入 601 的 mass_text 由整数逆推。
        assert db.execute("SELECT mass_text FROM ingot WHERE serial=403").fetchone() == ("990",)
        assert db.execute("SELECT mass_text FROM ingot WHERE serial=601").fetchone() == ("860",)
        # 补录值进库，且来源标注为 supplied。
        assert db.execute("SELECT note FROM furnace WHERE cell='t09'").fetchone() == ("新投产炉格",)
    provenance = {(t["table"], row["class"], tuple(map(str, row.get("new_key") or []))):
                  {p["column"]: p["state"] for p in row["provenance"]}
                  for t in receipt["details"] for row in t["rows"]}
    states = {p["state"] for t in receipt["details"] for row in t["rows"] for p in row["provenance"]}
    assert {"recovered", "derived", "supplied", "conflict"} <= states
    # 漂移冲突保留双方依据，且按 archive 策略选择留档值。
    conflict = next(c for c in receipt["conflicts"] if c["column"] == "batch_ref")
    assert conflict["archived"]["value"] == "slate" and conflict["reverse"]["value"] == "basalt"
    assert conflict["resolved"] == "archive" and conflict["chosen"]["value"] == "slate"
    return {"revival": registered["id"], "image": receipt["image"],
            "classes": receipt["row_classes"], "conflicts": len(receipt["conflicts"])}


def revival_policy(base):
    """同一计划改用 current 策略：冲突改选新库值，证明冲突可换依据重做。"""
    archive, current, plan_id = revival_stage(base)
    draft = revival_draft(current, plan_id, supplied=True)
    draft["policy"] = "current"
    registered = request(base, "/api/revivals", draft)
    receipt = request(base, f"/api/revivals/{registered['id']}/run", {})["receipt"]
    data = request(base, f"/api/revivals/{registered['id']}/image", raw=True)
    with image_connection(data) as db:
        assert db.execute("SELECT epoch, batch_ref FROM ingot WHERE serial=401").fetchone() == \
            (4, "basalt")
    assert all(c["resolved"] == "current" for c in receipt["conflicts"])
    return {"policy": "current", "conflicts": len(receipt["conflicts"])}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal,
                                 download, activate, rollback, history, workspace,
                                 revival_block, revival_restore, revival_policy)}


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
