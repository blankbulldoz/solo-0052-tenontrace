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


PIECE_FIELDS = ["serial", "cell", "epoch", "batch_ref", "coating", "unit"]


def piece_fields(serial, cell, epoch, batch_ref="slate", coating=None, unit="mg"):
    return dict(zip(PIECE_FIELDS, (serial, cell, epoch, batch_ref, coating, unit)))


def new_piece(serial, cell, epoch, mass_mg, **extra):
    return piece_fields(serial, cell, epoch, **extra) | {"mass_mg": mass_mg}


def legacy_piece(serial, cell, epoch, mass_text, **extra):
    return piece_fields(serial, cell, epoch, **extra) | {"mass_text": mass_text}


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
        "cartridges": 1, "blueprints": 2, "rehearsals": 2, "imprints": 1, "lanes": 1, "windows": 0,
    }
    return {"lists": list(after), "imprint": exported["id"], "lane": lane["name"]}


def sealed_example(base):
    """登记样例、冻结合同、演练并封存，返回蓝图编号、封存编号与来源摘要。"""
    demo(base)
    draft = demo(base)["blueprint"]
    blueprint = request(base, "/api/blueprints", draft)
    run = request(base, f"/api/blueprints/{blueprint['id']}/rehearse", {})
    assert run["receipt"]["status"] == "passed"
    sealed = request(base, f"/api/rehearsals/{run['id']}/seal", {})
    return blueprint["id"], sealed["id"], sealed["certificate"]["source"]


def open_window_flow(base):
    blueprint, sealed, source = sealed_example(base)
    window = request(base, "/api/windows", {"name": "cutover", "blueprint": blueprint, "imprint": sealed})
    assert window["status"] == "open" and window["generation"] == 0 and window["head"] is not None
    # 窗口起点：工作镜像摘要独立登记，但三张合同表内容与封存镜像逐行一致
    sealed_bytes = request(base, f"/api/imprints/{sealed}/image", raw=True)
    working_bytes = request(base, "/api/windows/cutover/image", raw=True)
    assert digest(working_bytes) == window["head"] != digest(sealed_bytes)
    with image_connection(sealed_bytes) as sealed_db, image_connection(working_bytes) as db:
        for table in ("heat_cell", "cast_piece", "assay_log"):
            cols = ",".join(row[1] for row in sealed_db.execute(f"PRAGMA table_info({table})"))
            assert sealed_db.execute(f"SELECT {cols} FROM {table} ORDER BY 1,2").fetchall() == \
                db.execute(f"SELECT {cols} FROM {table} ORDER BY 1,2").fetchall()
    # 工作镜像同时携带合同表、账本表和两套读法视图
    with image_connection(working_bytes) as db:
        objects = {row[0] for row in db.execute("SELECT name FROM sqlite_schema")}
        assert {"heat_cell", "cast_piece", "assay_log", "window_row_state",
                "window_ledger", "window_quarantine",
                "cast_piece_legacy_view", "cast_piece_new_view"} <= objects
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT mass_text, mass_mg FROM cast_piece_legacy_view WHERE serial=401").fetchone() == ("1250", 1250)
    # 只能绑定该蓝图自己的通过封存
    other = request(base, "/api/blueprints", demo(base)["blueprint"])
    rejected = request(base, "/api/windows",
                       {"name": "cutover2", "blueprint": other["id"], "imprint": sealed}, expected=400)
    assert rejected["error"]["code"] == "window_contract"
    duplicate = request(base, "/api/windows",
                        {"name": "cutover", "blueprint": blueprint, "imprint": sealed}, expected=409)
    assert duplicate["error"]["code"] == "window_exists"
    return {"window": window["name"], "generation": window["generation"], "head": window["head"]}


def window_write_flow(base):
    blueprint, sealed, _ = sealed_example(base)
    request(base, "/api/windows", {"name": "cutover", "blueprint": blueprint, "imprint": sealed})
    legacy = "/api/windows/cutover/legacy"
    new = "/api/windows/cutover/new"

    # 旧程序写文本重量 1300，对译为整数 1300
    first = request(base, legacy, {"action": "upsert", "table": "cast_piece", "key": {"serial": 401},
                                   "fields": legacy_piece(401, "r04", 3, "1300")})
    assert first["accepted"] and first["generation"] == 1
    assert first["receipt"]["crosswalk"]["direction"] == "text_to_integer"
    assert first["receipt"]["crosswalk"]["paired_integer"] == 1300

    # 新程序对同一行写整数 1425：后写覆盖先写，文本视图读到 '1425'
    second = request(base, new, {"action": "upsert", "table": "cast_piece", "key": {"serial": 401},
                                 "fields": new_piece(401, "r04", 3, 1425)})
    assert second["receipt"]["outcome"] == "updated" and second["generation"] == 2
    working = request(base, "/api/windows/cutover/image", raw=True)
    with image_connection(working) as db:
        assert db.execute("SELECT mass_mg FROM cast_piece WHERE serial=401").fetchone() == (1425,)
        assert db.execute("SELECT mass_text FROM cast_piece_legacy_view WHERE serial=401").fetchone() == ("1425",)
        state = db.execute(
            "SELECT status,legacy_mass,new_mass,last_side FROM window_row_state "
            "WHERE target_table='cast_piece'").fetchall()
        assert ("alive", "1425", 1425, "new") in state

    # 无法对译的文本重量进隔离归宿，目标行保持原值且窗口代数不前进
    bad = request(base, legacy, {"action": "upsert", "table": "cast_piece", "key": {"serial": 402},
                                 "fields": legacy_piece(402, "r04", 4, "12.5")})
    assert bad["quarantined"] and bad["reason"]["code"] == "untranslatable_mass" and bad["generation"] == 2
    with image_connection(request(base, "/api/windows/cutover/image", raw=True)) as db:
        assert db.execute("SELECT mass_mg FROM cast_piece WHERE serial=402").fetchone() == (1500,)
        assert db.execute("SELECT reason FROM window_quarantine").fetchone() == ("untranslatable_mass",)

    # 同代并发：两个提交都声称自己基于第 2 代，只有一方成功
    payload = {"action": "upsert", "table": "cast_piece", "key": {"serial": 402},
               "fields": new_piece(402, "r04", 4, 1550), "expected_generation": 2}

    def contend():
        try:
            return request(base, new, payload)
        except RuntimeError as exc:
            if exc.args[0][1] != 409:
                raise
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = list(pool.map(lambda _: contend(), range(2)))
    assert (one is None) != (two is None)
    stale = request(base, new, {**payload}, expected=409)
    assert stale["error"]["code"] == "stale_generation"

    # 一方删除、另一方再更新：先删无子女行，再复活同一行
    deleted = request(base, new, {"action": "delete", "table": "cast_piece",
                                  "key": {"serial": 404}, "fields": {}})
    assert deleted["receipt"]["outcome"] == "deleted"
    revived = request(base, legacy, {"action": "upsert", "table": "cast_piece", "key": {"serial": 404},
                                     "fields": legacy_piece(404, None, 4, "210", batch_ref=None)})
    assert revived["receipt"]["outcome"] == "revived"

    # 有子女的父行删除被外键拒绝，整个提交回滚
    blocked = request(base, legacy, {"action": "delete", "table": "cast_piece",
                                     "key": {"serial": 403}, "fields": {}}, expected=409)
    assert blocked["error"]["code"] == "window_foreign_key"

    history = request(base, "/api/windows/cutover")
    entries = [(row["sequence"], row["side"], row["action"]) for row in history["ledger"]]
    ordered = sorted(entries)
    assert ordered[0] == (1, "legacy", "upsert")
    assert ("new", "upsert") in [(s, a) for _, s, a in ordered]
    assert ("new", "delete") in [(s, a) for _, s, a in ordered]
    assert len(history["quarantine"]) == 1
    return {"commits": len(history["ledger"]), "quarantined": len(history["quarantine"]),
            "generation": history["window"]["generation"]}


def window_close_flow(base):
    blueprint, sealed, source = sealed_example(base)
    request(base, "/api/windows", {"name": "cutover", "blueprint": blueprint, "imprint": sealed})
    request(base, "/api/windows/cutover/legacy",
            {"action": "upsert", "table": "cast_piece", "key": {"serial": 401},
             "fields": legacy_piece(401, "r04", 3, "1300")})
    request(base, "/api/windows/cutover/new",
            {"action": "upsert", "table": "cast_piece", "key": {"serial": 402},
             "fields": new_piece(402, "r04", 4, 1660)})
    request(base, "/api/windows/cutover/new",
            {"action": "delete", "table": "cast_piece", "key": {"serial": 404}, "fields": {}})

    closed = request(base, "/api/windows/cutover/close", {})
    window = closed["window"]
    assert window["status"] == "closed" and window["clean_image"] == closed["clean_image"]
    # 投影合同逐行证据覆盖所有存活行，金额对译全部成立
    assert all(item["storage_classes_ok"] for item in closed["contract"])
    mass_checks = [item for item in closed["contract"] if item["mass_roundtrip_ok"] is not None]
    assert mass_checks and all(item["mass_roundtrip_ok"] for item in mass_checks)
    assert {item["table"] for item in closed["evidence"]} == {"heat_cell", "cast_piece", "assay_log"}

    # 退出后的目标库：只剩合同表与索引，无账本、无视图，外键和完整性通过
    clean = request(base, "/api/windows/cutover/image?kind=clean", raw=True)
    with image_connection(clean) as db:
        objects = db.execute("SELECT type,name FROM sqlite_schema ORDER BY name").fetchall()
        assert {name for kind, name in objects if kind == "table"} == {"heat_cell", "cast_piece", "assay_log"}
        assert not [name for kind, name in objects if kind == "view"]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT mass_mg FROM cast_piece WHERE serial=401").fetchone() == (1300,)
        assert db.execute("SELECT mass_mg FROM cast_piece WHERE serial=402").fetchone() == (1660,)
        assert db.execute("SELECT 1 FROM cast_piece WHERE serial=404").fetchone() is None
        assert db.execute("SELECT count(*) FROM assay_log").fetchone() == (3,)
        # STRICT/WITHOUT ROWID 合同仍在
        strict = {row[1]: row[5] for row in db.execute("PRAGMA table_list")}
        assert strict["cast_piece"] == 1

    # 审计镜像仍保留账本与隔离记录，干净镜像摘要独立可下载
    audit = request(base, "/api/windows/cutover/image?kind=audit", raw=True)
    with image_connection(audit) as db:
        assert db.execute("SELECT count(*) FROM window_ledger").fetchone() == (3,)
    assert digest(clean) == closed["clean_image"]
    assert digest(audit) == closed["audit_image"] != closed["clean_image"]

    # 关闭后写接口全部拒绝，履历仍可读
    rejected = request(base, "/api/windows/cutover/new",
                       {"action": "upsert", "table": "cast_piece", "key": {"serial": 401},
                        "fields": new_piece(401, "r04", 3, 1)}, expected=409)
    assert rejected["error"]["code"] == "window_closed"
    again = request(base, "/api/windows/cutover/close", {}, expected=409)
    assert again["error"]["code"] == "window_closed"
    return {"clean_image": closed["clean_image"][:16], "contract_rows": len(closed["contract"]),
            "audit_ledger": 3}


FLOWS = {f.__name__: f for f in (
    register, catalog, freeze, impact, rehearse, compare, seal, download,
    activate, rollback, history, workspace, open_window_flow, window_write_flow, window_close_flow)}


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
