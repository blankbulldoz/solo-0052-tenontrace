"""身份延续对照演练：同一来源冻结两版候选，逐行核对换键、合并、改值与替换。

运行：python3 -m examples.lineage
全程使用临时控制库，经真实 HTTP 接口登记来源、冻结两版计划、演练并对照。
机器输出（JSON）的 state 区分 key_changed（键变了）与 replaced（行被替换）。
"""
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.http import make_server
from tenontrace.lineage_demo import plan_v1, plan_v2, raw_snapshot, TITLE
from tenontrace.store import Store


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


def call(base, path, data=None, *, binary=False):
    headers = {}
    payload = None
    if binary:
        headers["Content-Type"] = "application/vnd.sqlite3"
        payload = data
    elif data is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(data).encode()
    with urlopen(Request(base + path, data=payload, headers=headers), timeout=8) as response:
        return json.loads(response.read())


def run():
    with TemporaryDirectory(prefix="tenon-lineage-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            cartridge = call(base, "/api/cartridges", raw_snapshot(), binary=True)
            source = cartridge["digest"]
            first = call(base, "/api/blueprints", plan_v1(source))
            second = call(base, "/api/blueprints", plan_v2(source))
            left = call(base, f"/api/blueprints/{first['id']}/rehearse", {})
            right = call(base, f"/api/blueprints/{second['id']}/rehearse", {})
            assert left["receipt"]["status"] == right["receipt"]["status"] == "passed"
            result = call(base, f"/api/rehearsals/compare?left={left['id']}&right={right['id']}")
            assert result["same_source"] and not result["same_bytes"]
            by_table = {t["table"]: t for t in result["tables"]}
            piece = by_table["piece_v1"]["rows"]
            station = by_table["station_v1"]["rows"]
            assert piece["counts"] == {
                "identical": 1, "key_changed": 1, "content_changed": 1, "replaced": 1,
                "merged": 0, "unpaired_left": 0, "unpaired_right": 0}
            assert station["counts"]["merged"] == 2 and station["counts"]["key_changed"] == 1
            assert by_table["retired_v1"]["state"] == "removed"
            assert by_table["note_v2"]["state"] == "added"
            merge = station["merge_groups"][0]
            assert merge["target_key"] == [["text", "station_b"]]
            assert sorted(o["source_key"][0][1] for o in merge["origins"]) == ["201", "202"]
            ids = {(i["source_key"][0][1]): i["state"] for i in piece["identities"]}
            assert ids == {"101": "key_changed", "102": "content_changed",
                           "103": "replaced", "104": "identical"}
        # 重新打开：结论冻结在凭证里，重启服务后在旧版候选上仍可逐行复核。
        with workbench(state) as base:
            reopened = call(base, f"/api/rehearsals/compare?left={left['id']}&right={right['id']}")
            assert reopened == result
            left_receipt = call(base, f"/api/rehearsals/{left['id']}")
            assert left_receipt["receipt"]["tables"][0]["lineage"][0]["origins"][0]["source_table"] \
                == "identity_probe"
    return {
        "source": source,
        "left_rehearsal": left["id"], "right_rehearsal": right["id"],
        "piece_identities": ids,
        "station_counts": station["counts"],
        "merge_group": {"target_key": merge["target_key"],
                        "source_keys": [o["source_key"] for o in merge["origins"]]},
        "removed_table": "retired_v1", "added_table": "note_v2",
        "reopened_identical": True,
    }


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, sort_keys=True, indent=2))
