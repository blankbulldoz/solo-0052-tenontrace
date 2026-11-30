"""持续源变更追平（live catch-up）。

一个追平会话绑定一份冻结计划与计划来源。外部活库在演练期间继续写入，工作台只
在采集和封口的瞬间对活库做短冻结快照；逐行重建发生在解冻后的快照上，因此暂停
写入的时间只够核对尾部变更。每个源事务对应一个可独立重放的变更批，中断后用同
一批快照继续即可幂等续跑。封口要求候选与「最后一个完整源事务的冻结快照 + 同一
冻结计划」的独立重建逐表等价，且追平批数不超过封口预算。
"""
from .bounds import DEFAULT_SEAL_BUDGET, LIVE_BATCHES, LIVE_DELTA_ROWS, MAX_SEAL_BUDGET
from .cartridges import inspect_image
from .deltas import assert_tail_matches, diff_snapshots
from .engine import image_connection
from .errors import DomainError, require
from .imprints import seal
from . import lanes
from .names import label, name
from . import rehearsal as rehearsal_mod
from .shapes import object_fields
from .wire import digest

# 演练用故障注入开关：置位后下一次 capture 在批次落 pending、重建前抛出，模拟进程中断。
CRASH_HOOK = False


def _open_session(store, payload):
    object_fields(payload, ("name", "blueprint"), ("seal_budget",))
    session_name = name(payload["name"])
    blueprint = store.blueprint(payload["blueprint"])
    require(blueprint["id"], "record_id", "需要冻结计划编号。")
    budget = payload.get("seal_budget", DEFAULT_SEAL_BUDGET)
    require(type(budget) is int and 0 <= budget <= MAX_SEAL_BUDGET, "seal_budget",
            "封口预算须为允许范围内的非负整数。")
    found = store.maybe_live_session(session_name)
    require(found is None, "live_session_exists", "活库追平会话已经存在。", status=409)
    plan_source = blueprint["plan"]["source"]
    store.cartridge(plan_source)
    return store.add_live_session(session_name, blueprint["id"], plan_source, budget, plan_source)


def open_session(store, payload):
    return _open_session(store, payload)


def _register_snapshot(store, title, data):
    facts = inspect_image(data)
    checksum = digest(data)
    found = store.maybe_cartridge(checksum)
    if found is None:
        store.add_cartridge(checksum, label(title), data, facts)
    return checksum, facts


def _rebuild(store, session, snapshot_digest):
    entry = rehearsal_mod.execute(store, session["blueprint"], source_override=snapshot_digest)
    return entry


def _resume_pending(store, session):
    """重放所有仍为 pending 的批次。同一快照重建是确定性的，重放天然幂等。"""
    resumed = []
    for batch in store.pending_live_batches(session["name"]):
        run = _rebuild(store, session, batch["after"])
        state = "applied" if run["receipt"]["status"] == "passed" else "blocked"
        store.mark_live_batch(batch["id"], state, run["id"])
        resumed.append({"seq": batch["seq"], "state": state, "rehearsal": run["id"],
                        "candidate": run["receipt"]["candidate"]})
        if state == "blocked":
            break
    return resumed


def capture(store, session_name, payload):
    global CRASH_HOOK
    object_fields(payload, ("snapshot",), ("label",))
    session = store.live_session(name(session_name))
    require(session["status"] == "open", "live_sealed", "会话已经封口，不能再追平新批次。")
    data = payload["snapshot"]
    require(isinstance(data, (bytes, bytearray)), "live_snapshot", "追平入口需要原始 SQLite 快照字节。")
    data = bytes(data)

    # 中断后续跑：先把上一轮已落库但未完成重建的 pending 批次处理完。
    resumed = _resume_pending(store, session)
    blocked = next((item for item in resumed if item["state"] == "blocked"), None)
    require(blocked is None, "live_blocked",
            "存在阻塞的追平批次，请先解决源数据或调整计划后再采集新快照。",
            details=blocked or {})

    after_digest, after_facts = _register_snapshot(store, f"追平快照 {session['name']}", data)
    if after_digest == session["latest"]:
        # 与尾部完全相同的快照是空追平，直接返回现状，不产生新批次。
        return _status(store, session, note="snapshot_unchanged", resumed=resumed)

    seq = session["captured"] + 1
    require(seq <= LIVE_BATCHES, "live_batch_budget", "追平批次数超出会话上限。")
    before_digest = session["latest"]
    before_facts = store.cartridge(before_digest)["catalog"]
    with image_connection(store.image(before_digest)) as before_db, image_connection(data) as after_db:
        delta = diff_snapshots(before_db, after_db, before_facts, after_facts,
                               row_limit=LIVE_DELTA_ROWS)
    batch_label = label(payload.get("label", f"batch-{seq}"))
    batch = store.add_live_batch(session["name"], seq, batch_label, before_digest, after_digest, delta)

    if CRASH_HOOK:
        # 演练专用故障注入：批次已落 pending 但重建尚未发生，模拟进程中断。
        CRASH_HOOK = False
        raise DomainError("live_injected_crash", "已模拟中断：批次落库后、重建前退出。", status=503)

    run = _rebuild(store, session, after_digest)
    state = "applied" if run["receipt"]["status"] == "passed" else "blocked"
    store.mark_live_batch(batch["id"], state, run["id"])
    return _status(store, store.live_session(session["name"]),
                   note=state, resumed=resumed, batch=batch["seq"],
                   rehearsal=run["id"], candidate=run["receipt"]["candidate"], delta=delta)


def _equivalent_rebuild(store, session, snapshot_digest):
    """独立重建并与最近一次通过候选逐表对照，给出封口等价证据。

    零追平批次时候选即计划基线，先在尾部快照（= 基线）上补一次通过演练作为候选。
    """
    if session["last_rehearsal"] is None:
        baseline = _rebuild(store, session, snapshot_digest)
        require(baseline["receipt"]["status"] == "passed", "live_seal_blocked",
                "基线快照的重建未通过，不能封口。", details=baseline["receipt"].get("error"))
        store.mark_live_session_rehearsal(session["name"], baseline["id"])
        session = store.live_session(session["name"])
    run = _rebuild(store, session, snapshot_digest)
    require(run["receipt"]["status"] == "passed", "live_seal_blocked",
            "尾部快照的独立重建未通过，不能封口。", details=run["receipt"].get("error"))
    latest = store.rehearsal(session["last_rehearsal"])
    require(latest["receipt"]["status"] == "passed", "live_seal_blocked",
            "缺少可封口的通过候选。")
    oracle = {t["table"]: t for t in run["receipt"]["tables"]}
    current = {t["table"]: t for t in latest["receipt"]["tables"]}
    require(oracle.keys() == current.keys(), "live_equivalence",
            "封口重建与候选的目标表集合不一致。")
    for table, evidence in current.items():
        require(evidence == oracle[table], "live_equivalence",
                "候选与最后完整源事务的冻结计划重建结果不相等。", table=table)
    return run, latest


def _within_budget(session):
    # 零追平批次时候选即基线，始终可封口；否则 applied 不得超过封口预算。
    return session["applied"] == 0 or session["applied"] <= session["seal_budget"]


def seal_session(store, session_name, payload):
    object_fields(payload, ("snapshot",), ("lane", "generation"))
    session = store.live_session(name(session_name))
    require(session["status"] == "open", "live_sealed", "会话已经封口。")

    # 先续跑所有 pending 批次，保证中断后从同一批变更继续。
    resumed = _resume_pending(store, session)
    blocked = next((item for item in resumed if item["state"] == "blocked"), None)
    require(blocked is None, "live_blocked", "存在阻塞的追平批次，无法封口。", details=blocked or {})
    session = store.live_session(session_name)

    # 封口快照须是工作台已登记的字节（采集时短冻结生成），按摘要取回并重新核对。
    tail_digest = payload["snapshot"]
    data = store.image(tail_digest)

    # 暂停写入只够核对尾部：封口快照必须正好落在已追平的最后一个完整事务上。
    assert_tail_matches(session, tail_digest, session["latest"])

    # 超过封口预算：只拒绝封口，外部旧库仍可继续写入并稍后再试。
    if not _within_budget(session):
        raise DomainError("live_seal_budget",
                          "追平批数已超过封口预算，本次封口被拒；旧库可继续写入，稍后可重新尝试。",
                          status=409, details={"applied": session["applied"],
                                               "budget": session["seal_budget"]})

    run, latest = _equivalent_rebuild(store, session, tail_digest)
    imprint = seal(store, latest["id"])
    sealed = store.seal_live_session(session["name"], latest["id"], imprint["id"], tail_digest)
    result = _status(store, sealed, note="sealed", resumed=resumed,
                     rehearsal=latest["id"], imprint=imprint["id"],
                     equivalence={"oracle_rehearsal": run["id"], "candidate_rehearsal": latest["id"],
                                  "tables": latest["receipt"]["tables"]})
    if "lane" in payload:
        result["lane"] = _activate(store, session, imprint, payload)
    return result


def _activate(store, session, imprint, payload):
    lane_name = name(payload["lane"])
    generation = payload.get("generation")
    require(type(generation) is int, "generation", "切换需要当前通道代数。")
    return lanes.activate(store, lane_name, {"generation": generation, "imprint": imprint["id"]})


def session_view(store, session_name):
    session = store.live_session(name(session_name))
    batches = store.live_batches(session["name"])
    return {"session": session, "batches": batches,
            "within_budget": _within_budget(session),
            "remaining_budget": max(0, session["seal_budget"] - session["applied"])}


def _status(store, session, *, note=None, resumed=None, batch=None, rehearsal=None,
            candidate=None, delta=None, **extra):
    result = session_view(store, session["name"])
    result["note"] = note
    result["resumed"] = resumed or []
    if batch is not None:
        result["captured_batch"] = batch
    if rehearsal is not None:
        result["rehearsal"] = rehearsal
    if candidate is not None:
        result["candidate"] = candidate
    if delta is not None:
        result["delta"] = delta
    result.update(extra)
    return result
