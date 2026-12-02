"""回退取证现场：用真实封存、切换、回退生成 A→B→C→B 通道历史，并演练取证程序。

四个入口都在临时控制库中重建同一现场（C 的封存源是 B 的镜像）：

- scene       生成历史并导出全部证据（代数、head 事件、封存证书、下载摘要）。
- audit-full  情况一：历史都可读，沿事件链与 head 撤销栈判定下一次回退目标。
- audit-head  情况二：只有最近事件和已有候选，用证书与下载摘要判定同一目标。
- conflict    外部工单顺序与通道前驱冲突时，核对矛盾点并列出还缺的证据。
"""
import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.http import make_server
from tenontrace.sample_data import example_blueprint, raw_example
from tenontrace.store import Store
from tenontrace.wire import digest

LANE = "release"
MARKS = ("A", "B", "C")
HANDOVER_NOTE = "上一次发版是 B"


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


def request(base, path, data=None, *, expected=200, raw=False, title=None):
    headers = {}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    elif data is not None:
        headers["Content-Type"] = "application/vnd.sqlite3"
        if title is not None:
            headers["X-Tenon-Title"] = title
    try:
        response = urlopen(Request(base + path, data=data, headers=headers), timeout=8)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read()
        if response.status != expected:
            raise RuntimeError((path, response.status, expected, body[:1000]))
        return body if raw else json.loads(body)


def keep(column, kind):
    return {"name": column, "kind": kind, "from": {"column": column}}


def plan_a(source):
    draft = example_blueprint(source)
    draft["title"] = "候选 A"
    draft["targets"][1]["columns"].append(
        {"name": "release_mark", "kind": "TEXT", "from": {"literal": "A"}})
    return draft


def chain_plan(source, mark):
    marker = {"name": "release_mark", "kind": "TEXT", "from": {"literal": mark}}
    return {"source": source, "title": f"候选 {mark}", "targets": [
        {"name": "heat_cell", "source": "heat_cell", "key": ["cell", "epoch"],
         "columns": [keep("cell", "TEXT"), keep("epoch", "INTEGER"), keep("note", "TEXT")]},
        {"name": "cast_piece", "source": "cast_piece", "key": ["serial"],
         "columns": [keep("serial", "INTEGER"), keep("cell", "TEXT"), keep("epoch", "INTEGER"),
                     keep("mass_mg", "INTEGER"), keep("batch_ref", "TEXT"), keep("coating", "BLOB"),
                     keep("unit", "TEXT"), marker],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay_log", "key": ["serial", "reading"],
         "columns": [keep("serial", "INTEGER"), keep("reading", "INTEGER"), keep("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def seal_plan(base, plan):
    blueprint = request(base, "/api/blueprints", plan)
    rehearsed = request(base, f"/api/blueprints/{blueprint['id']}/rehearse", {})
    assert rehearsed["receipt"]["status"] == "passed", rehearsed["receipt"]
    return request(base, f"/api/rehearsals/{rehearsed['id']}/seal", {})


def build_scene(base):
    """生成 A→B→C→B：三次封存、三次切换、一次回退；C 的封存源是 B 的镜像。"""
    source = request(base, "/api/cartridges", raw_example(), title="base snapshot")["digest"]
    imprints = {"A": seal_plan(base, plan_a(source))}
    lane = request(base, "/api/lanes", {"name": LANE, "source": source})
    assert lane["generation"] == 0 and lane["active"] == lane["origin"] == source
    for mark, parent in (("B", "A"), ("C", "B")):
        image = request(base, f"/api/imprints/{imprints[parent]['id']}/image", raw=True)
        assert digest(image) == imprints[parent]["checksum"]
        cartridge = request(base, "/api/cartridges", image, title=f"release {parent} image")
        assert cartridge["digest"] == imprints[parent]["checksum"]
        imprints[mark] = seal_plan(base, chain_plan(cartridge["digest"], mark))
    assert imprints["A"]["certificate"]["source"] == source
    assert imprints["B"]["certificate"]["source"] == imprints["A"]["checksum"]
    assert imprints["C"]["certificate"]["source"] == imprints["B"]["checksum"]
    for generation, mark in enumerate(MARKS):
        lane = request(base, f"/api/lanes/{LANE}/activate",
                       {"generation": generation, "imprint": imprints[mark]["id"]})
        assert lane["active"] == imprints[mark]["checksum"] and lane["generation"] == generation + 1
    lane = request(base, f"/api/lanes/{LANE}/rollback", {"generation": 3})
    assert lane["generation"] == 4 and lane["active"] == imprints["B"]["checksum"]
    return {"source": source, "imprints": imprints, "lane": lane}


def candidates_by_checksum(base):
    found = {}
    for row in request(base, "/api/workspace")["imprints"]:
        imprint = request(base, f"/api/imprints/{row['id']}")
        found[imprint["checksum"]] = imprint
    return found


def imprint_title(base, imprint):
    blueprint = request(base, f"/api/blueprints/{imprint['certificate']['blueprint']}")
    return blueprint["plan"]["title"]


def lane_download_digest(base):
    return digest(request(base, f"/api/lanes/{LANE}/image", raw=True))


def short(image):
    return f"{image[:12]}…"


def scene(base):
    """可重做的现场：导出四份证据，供接手人独立核对。"""
    built = build_scene(base)
    imprints = built["imprints"]
    view = request(base, f"/api/lanes/{LANE}")
    events = sorted(view["events"], key=lambda event: event["generation"])
    assert [event["action"] for event in events] == ["activate", "activate", "activate", "rollback"]
    assert [event["imprint"] for event in events] == [imprints[mark]["id"] for mark in MARKS] + [imprints["C"]["id"]]
    downloads = {"lane_active": lane_download_digest(base),
                 "lane_origin": digest(request(base, f"/api/cartridges/{built['source']}/image", raw=True))}
    for mark in MARKS:
        downloads[f"imprint_{mark}"] = digest(
            request(base, f"/api/imprints/{imprints[mark]['id']}/image", raw=True))
    assert downloads["lane_active"] == view["lane"]["active"] == imprints["B"]["checksum"]
    with image_connection(request(base, f"/api/lanes/{LANE}/image", raw=True)) as db:
        marks = [row[0] for row in db.execute("SELECT DISTINCT release_mark FROM cast_piece")]
    assert marks == ["B"], marks
    return {
        "handover_note": HANDOVER_NOTE,
        "ground_truth": "A→B→C→B：第 3 代切换到 C，第 4 代回退到 B；C 的封存源是 B 的镜像",
        "lane": view["lane"],
        "events": view["events"],
        "truncated": view["truncated"],
        "certificates": {mark: {"imprint": imprints[mark]["id"],
                                "title": imprint_title(base, imprints[mark]),
                                "checksum": imprints[mark]["checksum"],
                                "source": imprints[mark]["certificate"]["source"],
                                "certificate_sha256": imprints[mark]["certificate"]["certificate_sha256"]}
                         for mark in MARKS},
        "downloads": downloads,
        "live_release_mark": marks,
    }


def audit_full(base):
    """情况一：历史都可读。沿事件链定位 head，下一次回退目标 = head.before。"""
    built = build_scene(base)
    view = request(base, f"/api/lanes/{LANE}")
    lane, events = view["lane"], view["events"]
    assert not view["truncated"] and len(events) == lane["generation"], "历史不完整，改用情况二"
    ordered = sorted(events, key=lambda event: event["generation"])
    assert [event["generation"] for event in ordered] == list(range(1, lane["generation"] + 1))
    for earlier, later in zip(ordered, ordered[1:]):
        assert earlier["after"] == later["before"], "事件链断裂，停止取证"
    by_id = {event["id"]: event for event in events}
    head = by_id[lane["head"]]
    assert head["action"] == "activate" and head["after"] == lane["active"]
    stack, node = [], head
    while node is not None:
        stack.append(node)
        node = by_id.get(node["previous_head"])
    candidates = candidates_by_checksum(base)
    live = candidates[lane["active"]]
    target_image = head["before"]
    assert target_image == live["certificate"]["source"], "head 事件与封存证书冲突，停止取证"
    target = candidates[target_image]
    assert target["id"] == built["imprints"]["A"]["id"]
    following = stack[1]["before"] if len(stack) > 1 else None
    assert following == lane["origin"]
    story = [f"第 {event['generation']} 代 {event['action']}：{short(event['before'])} → {short(event['after'])}"
             for event in ordered]
    return {
        "scenario": "情况一：历史都可读",
        "procedure": ["校验事件链连续且与代数一致", "取 lane.head 指向的事件",
                      "下一次回退目标 = head.before", "用活跃证书的 source 交叉核对"],
        "generation": lane["generation"],
        "story": story,
        "undo_stack": [f"第 {event['generation']} 代事件（{event['action']}，回退将恢复 {short(event['before'])}）"
                       for event in stack],
        "live": {"imprint": live["id"], "title": imprint_title(base, live), "image": lane["active"]},
        "next_rollback": {"imprint": target["id"], "title": imprint_title(base, target),
                          "image": target_image, "rollback_with_generation": lane["generation"]},
        "rollback_after_that": {"image": following, "note": "来源镜像，无封存证书"},
        "handover_note_verdict": "便签说对了一半：当前生效的确是 B，但最后一次动作是回退，最后一次发版是 C",
    }


def audit_head(base):
    """情况二：只有最近事件和已有候选。下一次回退目标 = 活跃证书的 source。"""
    built = build_scene(base)
    view = request(base, f"/api/lanes/{LANE}")
    lane = view["lane"]
    latest = max(view["events"], key=lambda event: event["generation"])
    candidates = candidates_by_checksum(base)
    download = lane_download_digest(base)
    assert download == lane["active"], "下载摘要与通道指针不一致，停止取证"
    live = candidates.get(lane["active"])
    assert live is not None, "活跃镜像无封存证书；若等于 origin 则已在源头，无可回退"
    target_image = live["certificate"]["source"]
    target = candidates.get(target_image)
    assert target is not None and target["id"] == built["imprints"]["A"]["id"]
    assert latest["action"] == "rollback" and latest["after"] == lane["active"]
    undone = next(imprint for imprint in candidates.values() if imprint["id"] == latest["imprint"])
    hidden = lane["generation"] - len(candidates)
    assert hidden >= 1, "代数超出候选可解释的变更数，交接便签漏记了变更"
    return {
        "scenario": "情况二：只有最近事件和已有候选",
        "used_evidence": {"lane": ["generation", "active", "head"],
                          "event": f"仅最近一条：第 {latest['generation']} 代 {latest['action']}",
                          "candidates": len(candidates), "download_sha256": download},
        "procedure": ["下载摘要确认当前服务镜像 == lane.active", "在已有候选中找 checksum == active 的证书",
                      "下一次回退目标 = 该证书的 source", "最近事件只作佐证，不从中读目标"],
        "latest_event_reading": {
            "fact": f"最后一次变更是回退：{short(latest['before'])} → {short(latest['after'])}",
            "undone": {"imprint": undone["id"], "title": imprint_title(base, undone)},
            "warning": "最近事件的 before/after 描述被撤销的那一步，不代表下一次回退方向",
        },
        "generation_check": f"代数 {lane['generation']} 对候选 {len(candidates)}：至少 {hidden} 次变更是回退，便签漏记",
        "next_rollback": {"imprint": target["id"], "title": imprint_title(base, target),
                          "image": target_image, "rollback_with_generation": lane["generation"],
                          "rule": "下一次回退目标 = 当前活跃证书的 source（head 事件恒为 activate 且 before == 该值）"},
        "unprovable_without_log": ["第 1 至第 3 代每次变更的确切内容与时间点",
                                   "撤销栈的完整深度（再下一次回退只能由证书链推断）"],
        "missing_evidence": ["lane_event 第 1 至第 3 代事件行："
                             "用 SQLite 备份接口取控制库后 SELECT * FROM lane_event WHERE lane='release' ORDER BY generation"],
    }


def conflict(base):
    """外部工单顺序与通道前驱冲突：以通道事实为准，列出两侧各自还缺的证据。"""
    built = build_scene(base)
    imprints = built["imprints"]
    view = request(base, f"/api/lanes/{LANE}")
    lane, events = view["lane"], view["events"]
    latest = max(events, key=lambda event: event["generation"])
    tickets = [{"id": "OP-101", "action": "release", "tag": "A"},
               {"id": "OP-102", "action": "release", "tag": "B"},
               {"id": "OP-103", "action": "release", "tag": "C"}]
    ticket_tip = tickets[-1]["tag"]
    ticket_live = imprints[ticket_tip]["checksum"]
    contradictions = []
    if ticket_live != lane["active"]:
        contradictions.append({
            "claim": f"工单链最新发版 {ticket_tip} 仍在服务",
            "channel_fact": f"lane.active 与下载摘要均为 {short(lane['active'])}（候选 B），"
                            f"且第 {latest['generation']} 代事件是 {latest['action']}",
            "verdict": "矛盾：工单侧缺一条回退记录",
        })
    last_activate = max((event for event in events if event["action"] == "activate"),
                        key=lambda event: event["generation"])
    assert last_activate["imprint"] == imprints["C"]["id"]
    contradictions.append({
        "claim": f"交接便签：{HANDOVER_NOTE}",
        "channel_fact": f"最后一次发版（activate）是第 {last_activate['generation']} 代的 C；"
                        f"最后一次动作是第 {latest['generation']} 代回退到 B",
        "verdict": "便签描述的是回退后的状态，不是一次新发版",
    })
    chain_ok = (imprints["A"]["certificate"]["source"] == lane["origin"]
                and imprints["B"]["certificate"]["source"] == imprints["A"]["checksum"]
                and imprints["C"]["certificate"]["source"] == imprints["B"]["checksum"])
    assert chain_ok
    refuted_order = ["A", "C", "B"]
    broken = next((left, right) for left, right in zip(refuted_order, refuted_order[1:])
                  if imprints[right]["certificate"]["source"] != imprints[left]["checksum"])
    return {
        "handover_note": HANDOVER_NOTE,
        "tickets": tickets,
        "contradictions": contradictions,
        "ticket_order_vs_certificates": {
            "ticket_order": [ticket["tag"] for ticket in tickets],
            "certificate_chain": "来源 S ← A ← B ← C（每份证书的 source 指向前一份的 checksum）",
            "verdict": "工单发版顺序与证书链一致，但工单链不完整：缺第 4 代回退",
        },
        "counterfactual_refuted": {
            "hypothetical_ticket_order": refuted_order,
            "verdict": f"若工单写成 {broken[0]}→{broken[1]}，证书即可证伪：{broken[1]} 的封存源不是 {broken[0]}，"
                       "切换前置条件（候选来源 == 通道当前指针）不可能满足",
        },
        "next_rollback": {
            "ticket_order_would_say": {"tag": "B", "reason": "按工单“C 的前一个”"},
            "channel_predecessor_says": {"tag": "A", "image": imprints["A"]["checksum"],
                                         "reason": "活跃证书 B 的 source == A 的 checksum"},
            "authoritative": "通道前驱（证书 + head 事件），工单只记录意图",
        },
        "missing_evidence": {
            "ticket_side": "回退工单：第 4 代 rollback(C→B) 没有对应工单，需补登记或作废工单链结论",
            "channel_side_if_log_lost": "lane_event 事件行：历史被截断或只剩最近事件时，"
                                        "从控制库（SQLite 备份接口）补 SELECT * FROM lane_event；"
                                        "补齐前结论标记为未证实，不按工单执行回退",
        },
    }


FLOWS = {"scene": scene, "audit-full": audit_full, "audit-head": audit_head, "conflict": conflict}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=FLOWS)
    flow = parser.parse_args().flow
    with TemporaryDirectory(prefix="tenon-forensics-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            result = FLOWS[flow](base)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
