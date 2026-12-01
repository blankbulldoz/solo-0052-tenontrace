"""通道切换与回退的并发验证。

两个封存候选从同一代起跑，用屏障同步的线程发起真正重叠的切换请求，再让
切换与回退相撞，随后再回退一次并重开状态库。检查分四层：

1. 重叠：同一阶段的请求时间窗确实相交，否则本次运行没有制造竞争。
2. 相关：每个 200 都能在 lane_event 中找到对应事件，每个 4xx 都找不到，
   借此区分正常的 409 与“事件已记录但请求被告知失败”。
3. 指针：lane 行的代数、活动镜像和 previous_head 撤销链与事件表一致，
   借此识别“事件已记录但指针未跟上”。
4. 串行：枚举全部请求的排列，重放通道状态机，至少存在一条串行历史能
   同时解释观察到的响应、代数、活动镜像和落库的最终状态。

失败时把完整证据（请求时序、响应、控制库转储、模型搜索结论、异常分类）
打印为 JSON，并保留状态目录；成功时打印摘要。`--runs N` 重复执行，
`--evidence 路径` 把证据写入文件。
"""
import argparse
import copy
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import contextmanager
from itertools import permutations
from pathlib import Path
from threading import Barrier, Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.http import make_server
from tenontrace.store import Store
from tenontrace.wire import digest

LANE = "pilot"
EVENT_FIELDS = ("generation", "action", "before", "after", "imprint", "previous_head")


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


def post(base, rid, path, payload):
    record = {"rid": rid, "path": path, "payload": payload}
    data = json.dumps(payload).encode()
    request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    record["t_send"] = time.perf_counter()
    try:
        response = urlopen(request, timeout=8)
    except HTTPError as exc:
        response = exc
    except Exception as exc:  # 传输层失败本身也是证据
        record.update(status=None, transport_error=repr(exc), t_recv=time.perf_counter())
        return record
    with response:
        record.update(status=response.status, body=json.loads(response.read()))
    record["t_recv"] = time.perf_counter()
    return record


def fetch(base, path, *, raw=False):
    try:
        response = urlopen(base + path, timeout=8)
    except HTTPError as exc:
        response = exc
    except Exception as exc:
        return {"status": None, "transport_error": repr(exc)}
    with response:
        data = response.read()
    if raw:
        return {"status": response.status, "sha256": digest(data), "bytes": len(data)}
    return {"status": response.status, "body": json.loads(data)}


def race(base, specs):
    """屏障对齐后同时放行，使请求在服务器端真正重叠。"""
    barrier = Barrier(len(specs))
    records = {}

    def worker(spec):
        try:
            barrier.wait(timeout=10)
        except Exception as exc:
            records[spec["rid"]] = {"rid": spec["rid"], "path": spec["path"], "payload": spec["payload"],
                                    "status": None, "transport_error": f"barrier: {exc!r}"}
            return
        records[spec["rid"]] = post(base, spec["rid"], spec["path"], spec["payload"])

    threads = [Thread(target=worker, args=(spec,), name=spec["rid"], daemon=True) for spec in specs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    for spec in specs:  # 线程未归队也要有记录，便于定位
        records.setdefault(spec["rid"], {"rid": spec["rid"], "path": spec["path"], "payload": spec["payload"],
                                         "status": None, "transport_error": "thread_timeout"})
    return [records[spec["rid"]] for spec in specs]


def drop_assay(draft):
    draft["targets"].pop()
    draft["omit"] = ["assay"]
    draft["targets"][0]["columns"].pop()


def prepare(base):
    """登记样例，跑出两份不同的通过演练并封存，再开通通道。"""
    demo = post(base, "setup-example", "/api/example", {})
    assert demo["status"] == 200, demo
    source = demo["body"]["cartridge"]["digest"]
    drafts = {"A": demo["body"]["blueprint"], "B": copy.deepcopy(demo["body"]["blueprint"])}
    drop_assay(drafts["B"])
    imprints = {}
    for tag, draft in drafts.items():
        blueprint = post(base, f"setup-blueprint-{tag}", "/api/blueprints", draft)
        assert blueprint["status"] == 200, blueprint
        rehearsal = post(base, f"setup-rehearse-{tag}", f"/api/blueprints/{blueprint['body']['id']}/rehearse", {})
        assert rehearsal["status"] == 200 and rehearsal["body"]["receipt"]["status"] == "passed", rehearsal
        sealed = post(base, f"setup-seal-{tag}", f"/api/rehearsals/{rehearsal['body']['id']}/seal", {})
        assert sealed["status"] == 200, sealed
        imprints[tag] = {"id": sealed["body"]["id"], "candidate": sealed["body"]["checksum"],
                         "source": sealed["body"]["certificate"]["source"]}
    assert imprints["A"]["candidate"] != imprints["B"]["candidate"]
    assert imprints["A"]["source"] == imprints["B"]["source"] == source
    lane = post(base, "setup-lane", "/api/lanes", {"name": LANE, "source": source})
    assert lane["status"] == 200 and lane["body"]["generation"] == 0 and lane["body"]["active"] == source, lane
    return source, imprints


def drive(base, imprints):
    """四个阶段：同代双切换、切换与回退相撞、回退后再同代双切换、最后一次回退。"""
    requests, records, phases = {}, {}, {}

    def activate(rid, generation, tag):
        requests[rid] = {"kind": "activate", "generation": generation, "imprint": tag}
        return {"rid": rid, "path": f"/api/lanes/{LANE}/activate",
                "payload": {"generation": generation, "imprint": imprints[tag]["id"]}}

    def rollback(rid, generation):
        requests[rid] = {"kind": "rollback", "generation": generation, "imprint": None}
        return {"rid": rid, "path": f"/api/lanes/{LANE}/rollback", "payload": {"generation": generation}}

    def run_phase(phase, specs):
        phases[phase] = [spec["rid"] for spec in specs]
        for record in race(base, specs):
            records[record["rid"]] = record

    run_phase("p1", [activate("p1-activate-a", 0, "A"), activate("p1-activate-b", 0, "B")])
    winner = next((requests[rid]["imprint"] for rid in phases["p1"] if records[rid]["status"] == 200), None)
    loser = {"A": "B", "B": "A"}.get(winner, "A")  # 第一阶段的落选候选在第二阶段重试
    run_phase("p2", [activate("p2-activate-retry", 1, loser), rollback("p2-rollback", 1)])
    run_phase("p3", [activate("p3-activate-a", 2, "A"), activate("p3-activate-b", 2, "B")])
    run_phase("p4", [rollback("p4-rollback", 3)])
    return requests, records, phases


def dump_state(path):
    """绕过接口直接读控制库，拿到落库的指针与事件真相。"""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        lane = db.execute("SELECT * FROM lane WHERE name=?", (LANE,)).fetchone()
        events = [dict(row) for row in db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation", (LANE,))]
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        db.close()
    return {"lane": dict(lane) if lane is not None else None, "events": events, "integrity_check": integrity}


def simulate(order, requests, imprints, origin):
    """按给定顺序串行重放通道状态机，返回每个请求的结果与最终状态。"""
    active, generation, head = origin, 0, None
    events, outcomes = {}, {}
    for rid in order:
        request = requests[rid]
        if request["kind"] == "activate":
            imprint = imprints[request["imprint"]]
            if generation != request["generation"]:
                outcomes[rid] = (409, "stale_generation")
            elif active != imprint["source"]:
                outcomes[rid] = (409, "wrong_predecessor")
            elif active == imprint["candidate"]:
                outcomes[rid] = (400, "unchanged")
            else:
                event = {"id": len(events) + 1, "generation": generation + 1, "action": "activate",
                         "before": active, "after": imprint["candidate"], "imprint": imprint["id"],
                         "previous_head": head}
                events[event["id"]] = event
                head, active, generation = event["id"], imprint["candidate"], generation + 1
                outcomes[rid] = (200, {"generation": generation, "active": active, "head": head})
        else:
            if generation != request["generation"]:
                outcomes[rid] = (409, "stale_generation")
            elif head is None:
                outcomes[rid] = (409, "no_predecessor")
            else:
                undone = events[head]
                event = {"id": len(events) + 1, "generation": generation + 1, "action": "rollback",
                         "before": active, "after": undone["before"], "imprint": undone["imprint"],
                         "previous_head": head}
                events[event["id"]] = event
                active, generation, head = undone["before"], generation + 1, undone["previous_head"]
                outcomes[rid] = (200, {"generation": generation, "active": active, "head": head})
    return outcomes, {"active": active, "generation": generation, "head": head}, events


def outcome_matches(outcome, record):
    status, payload = outcome
    if record["status"] != status:
        return False
    if status == 200:
        body = record["body"]
        return (body.get("generation"), body.get("active"), body.get("head")) == (
            payload["generation"], payload["active"], payload["head"])
    return record["body"].get("error", {}).get("code") == payload


def final_matches(lane, events, dump):
    db_lane = dump["lane"]
    if db_lane is None or (lane["active"], lane["generation"], lane["head"]) != (
            db_lane["active"], db_lane["generation"], db_lane["head"]):
        return False
    if len(events) != len(dump["events"]):
        return False
    return all(all(event[field] == row[field] for field in EVENT_FIELDS)
               for event, row in zip(events.values(), dump["events"]))


def find_witnesses(requests, records, imprints, origin, dump):
    """枚举请求的串行排列，找出能解释全部观察与落库状态的历史。"""
    busy = [rid for rid in requests if records[rid]["status"] == 503]
    unmodelable = [rid for rid in requests
                   if records[rid]["status"] not in (200, 400, 409, 503)]
    rids = [rid for rid in requests if records[rid]["status"] in (200, 400, 409)]
    witnesses = []
    checked = 0
    if not unmodelable:
        for order in permutations(rids):
            checked += 1
            outcomes, lane, events = simulate(order, requests, imprints, origin)
            if all(outcome_matches(outcomes[rid], records[rid]) for rid in rids) \
                    and final_matches(lane, events, dump):
                witnesses.append(list(order))
    return {"witnesses": len(witnesses), "first_witness": witnesses[0] if witnesses else None,
            "permutations_checked": checked, "busy_dropped": busy, "unmodelable": unmodelable}


def overlap_detail(records, rids):
    pair = [records[rid] for rid in rids]
    if any("t_send" not in record or "t_recv" not in record for record in pair):
        return {"ok": False, "reason": "transport_error"}
    earliest_send = min(record["t_send"] for record in pair)
    latest_send = max(record["t_send"] for record in pair)
    earliest_recv = min(record["t_recv"] for record in pair)
    return {"ok": latest_send <= earliest_recv,
            "send_spread_ms": round((latest_send - earliest_send) * 1000, 3),
            "overlap_ms": round((earliest_recv - latest_send) * 1000, 3)}


def correlate(requests, records, imprints, dump, origin):
    """逐请求核对事件有无，并核对 lane 指针与事件链，产出异常分类。"""
    lane, events = dump["lane"], dump["events"]
    by_generation = {event["generation"]: event for event in events}
    by_id = {event["id"]: event for event in events}
    classifications, anomalies = {}, []

    def anomaly(check, kind, **detail):
        anomalies.append({"check": check, "class": kind, **detail})

    for rid, request in requests.items():
        record = records[rid]
        generation = request["generation"] + 1
        event = by_generation.get(generation)
        matched = event is not None and event["action"] == request["kind"] and (
            request["kind"] == "rollback" or event["imprint"] == imprints[request["imprint"]]["id"])
        if record["status"] == 200:
            if matched and event["after"] == record["body"].get("active"):
                classifications[rid] = "success"
            else:
                classifications[rid] = "anomaly"
                anomaly("request_event_correlation", "success_without_event", rid=rid, generation=generation)
        elif record["status"] in (400, 409):
            if matched:  # 被拒请求却留下事件：绝不允许
                classifications[rid] = "anomaly"
                anomaly("request_event_correlation", "rejected_but_recorded", rid=rid, event=event["id"])
            else:
                classifications[rid] = "legit_conflict"
        elif record["status"] == 503:
            classifications[rid] = "busy_no_effect"
        else:
            classifications[rid] = "anomaly"
            anomaly("request_event_correlation", "unexpected_status", rid=rid, status=record["status"])

    succeeded = sum(1 for record in records.values() if record["status"] == 200)
    if len(events) != succeeded:
        anomaly("request_event_correlation", "event_count_mismatch", events=len(events), succeeded=succeeded)

    if lane is None:
        anomaly("pointer_consistency", "lane_missing")
        return classifications, anomalies
    if events:
        top = by_generation[max(by_generation)]
        if lane["generation"] != top["generation"]:
            anomaly("pointer_consistency", "pointer_lag", field="generation",
                    lane=lane["generation"], event=top["id"], event_generation=top["generation"])
        if lane["active"] != top["after"]:
            anomaly("pointer_consistency", "pointer_lag", field="active",
                    lane=lane["active"], event=top["id"], event_after=top["after"])
    elif lane["generation"] != 0 or lane["head"] is not None or lane["active"] != origin:
        anomaly("pointer_consistency", "pointer_lag", field="origin",
                lane={"generation": lane["generation"], "head": lane["head"], "active": lane["active"]})

    generations = sorted(by_generation)
    if generations != list(range(1, len(events) + 1)):
        anomaly("pointer_consistency", "generation_gap", generations=generations)
    active = origin
    for generation in generations:
        event = by_generation[generation]
        if event["before"] != active:
            anomaly("pointer_consistency", "history_chain_break", event=event["id"],
                    expected_before=active, actual_before=event["before"])
        active = event["after"]

    seen, head, expected_after = [], lane["head"], lane["active"]
    while head is not None:
        event = by_id.get(head)
        if event is None:
            anomaly("pointer_consistency", "undo_chain_break", head=head, reason="head 指向不存在的事件")
            break
        if head in seen:
            anomaly("pointer_consistency", "undo_chain_break", head=head, reason="previous_head 成环")
            break
        if event["after"] != expected_after:
            anomaly("pointer_consistency", "undo_chain_break", head=head, reason="撤销链镜像不衔接",
                    expected_after=expected_after, actual_after=event["after"])
        seen.append(head)
        expected_after = event["before"]
        head = event["previous_head"]
    else:
        if expected_after != origin:
            anomaly("pointer_consistency", "undo_chain_break", reason="撤销链末端未回到来源镜像",
                    expected_after=expected_after, origin=origin)
    return classifications, anomalies


def analyze(bundle, requests, records, phases, imprints, origin):
    dump = bundle["db_dump_after_reopen"]
    bundle["overlap"] = {phase: overlap_detail(records, rids) for phase, rids in phases.items()}
    bundle["model"] = find_witnesses(requests, records, imprints, origin, dump)
    classifications, anomalies = correlate(requests, records, imprints, dump, origin)
    bundle["classifications"] = classifications
    bundle["anomalies"] = anomalies

    before, after = bundle["db_dump_after_close"], dump
    views_equal = bundle["api_view_before_close"].get("body") == bundle["api_view_after_reopen"].get("body")
    lane = after["lane"] or {}
    image = bundle["image_after_reopen"]
    bundle["reopen"] = {
        "integrity": (before["integrity_check"], after["integrity_check"]),
        "state_unchanged": before["lane"] == after["lane"] and before["events"] == after["events"],
        "api_view_unchanged": views_equal,
        "image_matches_pointer": image.get("sha256") == lane.get("active"),
    }
    checks = [
        {"name": "overlap", "ok": all(detail["ok"] for detail in bundle["overlap"].values()),
         "detail": bundle["overlap"]},
        {"name": "request_event_correlation",
         "ok": not [a for a in anomalies if a["check"] == "request_event_correlation"],
         "detail": classifications},
        {"name": "pointer_consistency",
         "ok": not [a for a in anomalies if a["check"] == "pointer_consistency"]},
        {"name": "serializable", "ok": bundle["model"]["witnesses"] > 0, "detail": bundle["model"]},
        {"name": "reopen_persistence",
         "ok": bundle["reopen"]["integrity"] == ("ok", "ok")
         and all(value for key, value in bundle["reopen"].items() if key != "integrity"),
         "detail": bundle["reopen"]},
    ]
    bundle["checks"] = checks
    bundle["ok"] = all(check["ok"] for check in checks)
    return bundle


def run_once(state_dir):
    state = Path(state_dir) / "control.sqlite"
    bundle = {"state_dir": state_dir}
    with workbench(state) as base:
        origin, imprints = prepare(base)
        bundle["origin"] = origin
        bundle["imprints"] = imprints
        requests, records, phases = drive(base, imprints)
        bundle["requests"] = [records[rid] for rid in requests]
        bundle["phases"] = phases
        bundle["api_view_before_close"] = fetch(base, f"/api/lanes/{LANE}")
    bundle["db_dump_after_close"] = dump_state(state)
    with workbench(state) as base:  # 状态库重开
        bundle["api_view_after_reopen"] = fetch(base, f"/api/lanes/{LANE}")
        bundle["image_after_reopen"] = fetch(base, f"/api/lanes/{LANE}/image", raw=True)
    bundle["db_dump_after_reopen"] = dump_state(state)
    return analyze(bundle, requests, records, phases, imprints, origin)


def summarize(bundle, run):
    records = {record["rid"]: record for record in bundle["requests"]}
    conflicts = {}
    for record in bundle["requests"]:
        if record["status"] in (400, 409):
            code = record["body"]["error"]["code"]
            conflicts[code] = conflicts.get(code, 0) + 1
    lane = bundle["db_dump_after_reopen"]["lane"]
    return {"run": run,
            "winners": {phase: next((rid for rid in rids if records[rid]["status"] == 200), None)
                        for phase, rids in bundle["phases"].items()},
            "conflicts": conflicts,
            "witnesses": bundle["model"]["witnesses"],
            "serial_history": bundle["model"]["first_witness"],
            "final": {"generation": lane["generation"], "active": lane["active"][:16],
                      "back_at_origin": lane["active"] == bundle["origin"]},
            "overlap_ms": {phase: detail.get("overlap_ms") for phase, detail in bundle["overlap"].items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1, help="重复完整场景的次数")
    parser.add_argument("--evidence", type=Path, help="把完整证据写入该 JSON 文件")
    args = parser.parse_args()
    summaries = []
    for run in range(1, args.runs + 1):
        state_dir = tempfile.mkdtemp(prefix="tenon-lane-race-")
        try:
            bundle = run_once(state_dir)
        except Exception as exc:  # 检查器自身之外的失败也要留下现场
            bundle = {"ok": False, "state_dir": state_dir, "check_error": repr(exc)}
        if args.evidence:
            args.evidence.write_text(json.dumps(bundle, ensure_ascii=False, indent=2))
        if not bundle["ok"]:
            print(json.dumps(bundle, ensure_ascii=False, indent=2))
            print(f"检查失败，状态目录保留在 {bundle['state_dir']}", file=sys.stderr)
            return 1
        shutil.rmtree(state_dir, ignore_errors=True)
        summaries.append(summarize(bundle, run))
    print(json.dumps({"ok": True, "runs": args.runs, "summaries": summaries}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
