"""Exercise the installed workbench against its synthetic database pair."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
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


def browse_flow():
    """用共享控制库跑一遍浏览器式的翻页与旧链接重开。"""
    from examples.strata import strata_source

    with TemporaryDirectory(prefix="tenon-browse-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            result = browse(base, strata_source)
        with workbench(state) as base:
            result["reopened"] = stale_link(base, result["shared"])
            result["reopened_end"] = stale_link(base, result["shared_end"])
    return result


def browse(base, strata_source):
    """跨页、末页、空结果、跨来源定位与游标混用，全部走 HTTP 入口。"""
    strata = strata_source()
    first = request(base, "/api/cartridges", strata["data"])
    second = request(base, "/api/cartridges", strata["other"])
    source, other = first["digest"], second["digest"]
    assert source != other
    tables = {entry["name"]: entry for entry in first["catalog"]["tables"]}
    assert tables["strata"]["primary_key"] == ["site", "marker"]
    assert tables["strata"]["row_count"] == strata["strata_rows"] == 25
    assert tables["readings"]["row_count"] == strata["reading_rows"]

    def rows(identity, table, size=None, cursor=None):
        params = [("size", size)] if size is not None else []
        if cursor is not None:
            params.append(("cursor", cursor))
        query = urlencode(params)
        return request(base, f"/api/cartridges/{identity}/rows/{table}" + (f"?{query}" if query else ""))

    # 1. 跨页：逐页前进收集所有主键，与独立计算的全序逐行对照。
    seen, pages, cursor = [], [], None
    while True:
        page = rows(source, "strata", 5, cursor)
        assert page["source"] == source and page["table"] == "strata"
        pages.append({"start": page["start"], "end": page["end"], "rows": len(page["rows"]),
                      "remaining": page["remaining"], "has_more": page["has_more"],
                      "has_previous": page["has_previous"]})
        seen.extend(page["keys"])
        if not page["has_more"]:
            break
        cursor = page["next"]
    expected = ordered_keys(strata["data"], "strata", ["site", "marker"])
    assert [canonical(key) for key in seen] == [canonical(key) for key in expected]
    assert len(seen) == len({canonical(key) for key in seen}) == strata["strata_rows"]
    assert [p["start"] for p in pages] == [1, 6, 11, 16, 21]
    assert pages[-1] == {"start": 21, "end": 25, "rows": 5, "remaining": 0,
                         "has_more": False, "has_previous": True}

    # 2. 上一页链接回到前一页且不重复；每页的 next 游标可直接再做下一页。
    first_page = rows(source, "strata", 5)
    second_page = rows(source, "strata", 5, first_page["next"])
    back = rows(source, "strata", 5, second_page["previous"])
    assert back["keys"] == first_page["keys"] and back["start"] == 1 and back["previous"] is None
    assert first_page["previous"] is None and first_page["has_previous"] is False

    # 3. 总量提示：每页都报同一个 total，剩余量等于后续页行数之和，末页为 0。
    page, remaining_sum = rows(source, "strata", 7), 0
    assert page["total"] == strata["strata_rows"] and page["remaining"] == 18
    while page["has_more"]:
        page = rows(source, "strata", 7, page["next"])
        remaining_sum += len(page["rows"])
    assert remaining_sum == strata["strata_rows"] - 7
    assert page["remaining"] == 0 and page["has_more"] is False and page["end"] == strata["strata_rows"]
    last = page

    # 4. 样本保留存储类型与空字段：同一列里出现五种存储类型，且确有 null 值。
    kinds = {kind for row in rows(source, "strata", 64)["rows"] for kind, _ in row}
    assert {"null", "integer", "real", "text", "blob"} <= kinds
    assert any(raw is None for row in rows(source, "strata", 64)["rows"] for kind, raw in row if kind == "null")

    # 5. 空结果：空表直接显示总量 0；越过末页的游标没有行，但总量仍可读。
    empty = rows(source, "pending", 16)
    assert empty["rows"] == [] and empty["total"] == 0 and empty["start"] == 0
    assert not empty["has_more"] and not empty["has_previous"] and empty["notices"]
    past = rows(source, "strata", 5, encode_edge(source, "strata", last["keys"][-1]))
    assert past["rows"] == [] and past["total"] == strata["strata_rows"] and not past["has_more"]
    assert past["notices"]

    # 6. 切到另一份来源后点旧链接：游标属于原来源，按原来源和原表重新定位。
    shared = {"cartridge": source, "table": "strata", "size": second_page["size"],
              "cursor": second_page["after"]}
    mismatch = request(base, f"/api/cartridges/{other}/rows/strata?size=5&cursor={shared['cursor']}",
                       expected=409)
    assert mismatch["error"]["code"] == "cursor_source"
    assert mismatch["error"]["details"]["cursor_source"] == source
    assert mismatch["error"]["details"]["source"] == other
    reopened = rows(source, "strata", shared["size"], shared["cursor"])
    assert reopened["keys"] == second_page["keys"] and reopened["start"] == second_page["start"]

    # 7. 混用游标与非法参数：另一张表的游标、截断/空游标、越界每页行数都有清楚反馈。
    wrong_table = request(base, f"/api/cartridges/{source}/rows/readings?size=5&cursor={shared['cursor']}",
                          expected=409)
    assert wrong_table["error"]["code"] == "cursor_source"
    assert wrong_table["error"]["details"]["cursor_table"] == "strata"
    for bad in ("?size=5&cursor=not-a-cursor", "?size=5&cursor=", "?cursor=", "?size=65",
                "?size=0", "?size=abc", "?size=5&cursor=%E8%BF%99%E4%B8%8D%E6%98%AF%E6%B8%B8%E6%A0%87"):
        error = request(base, f"/api/cartridges/{source}/rows/strata{bad}", expected=400)["error"]
        assert error["code"] in {"cursor_shape", "page_size"}, error

    # 8. 末页链接：末页游标同样可分享，重开后落在同一批行上。
    shared_end = {"cartridge": source, "table": "strata", "size": last["size"],
                  "cursor": last["after"]}
    again = rows(source, "strata", last["size"], shared_end["cursor"])
    assert again["keys"] == last["keys"]

    return {
        "source": source,
        "other": other,
        "pages": pages,
        "order": first_page["order"],
        "distinct_rows": len(seen),
        "empty_rows": past["rows"],
        "empty_table": {"rows": empty["rows"], "total": empty["total"], "start": empty["start"],
                        "notice": empty["notices"]},
        "empty_notice": past["notices"],
        "shared": shared,
        "shared_rows": len(second_page["keys"]),
        "shared_end": shared_end,
        "shared_end_rows": len(last["keys"]),
        "notice": last["notices"],
    }


def encode_edge(identity, table, key):
    """用与服务端相同的规范化形式，把最后一行主键编成「其后」游标。"""
    from tenontrace.rows import encode_cursor
    return encode_cursor({"name": table, "primary_key": ["site", "marker"]}, identity,
                         [from_scalar(part) for part in key])


def from_scalar(part):
    import base64
    kind, raw = part
    if kind == "null":
        return None
    if kind == "integer":
        return int(raw)
    if kind == "real":
        return float.fromhex(raw)
    if kind == "text":
        return raw
    return base64.b64decode(raw)


def canonical(key):
    return tuple(tuple(part) for part in key)


def ordered_keys(data, table, primary_key):
    from tenontrace.rows import ordering
    from tenontrace.wire import scalar
    with image_connection(data) as db:
        keys = db.execute(f"SELECT {','.join(primary_key)} FROM {table} ORDER BY {ordering(primary_key)}")
        return [[scalar(value) for value in row] for row in keys]


def stale_link(base, shared):
    """重启后打开旧链接：链接自带的来源和表决定现状，页面选中项无关。"""
    query = urlencode({"size": shared["size"], "cursor": shared["cursor"]})
    page = request(base, f"/api/cartridges/{shared['cartridge']}/rows/{shared['table']}?{query}")
    return {"table": page["table"], "start": page["start"], "end": page["end"],
            "rows": len(page["keys"]), "source": page["source"],
            "same_source": page["source"] == shared["cartridge"]}


FLOWS = {f.__name__: f for f in (register, catalog, freeze, impact, rehearse, compare, seal, download,
                                  activate, rollback, history, workspace, browse_flow)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=FLOWS)
    args = parser.parse_args()
    if args.flow == "browse_flow":
        result = browse_flow()
    else:
        with TemporaryDirectory(prefix="tenon-walkthrough-") as tmp:
            state = Path(tmp) / "control.sqlite"
            with workbench(state) as base:
                result = rollback(base) if args.flow == "history" else FLOWS[args.flow](base)
            if args.flow == "history":
                with workbench(state) as base:
                    result = history(base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=1))


if __name__ == "__main__":
    main()
