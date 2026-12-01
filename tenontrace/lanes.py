import time

from .bounds import APPROVAL_TTL_MAX, APPROVAL_TTL_MIN, APPROVAL_TTL_SECONDS, MAX_LIST
from .errors import DomainError, require
from .imprints import view
from .names import name
from .records import identifier, record, wanted
from .shapes import generation, object_fields

APPROVAL_LABELS = {
    "open": "待生效",
    "committed": "已生效",
    "expired": "已过期",
    "stale_generation": "代数失效",
    "stale_predecessor": "前驱失效",
}


def lane_record(db, lane):
    return wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))


def approval_record(db, key):
    return wanted(db, "SELECT * FROM lane_approval WHERE id=?", (identifier(key),))


def ttl_field(payload):
    if "ttl_seconds" not in payload:
        return APPROVAL_TTL_SECONDS
    ttl = payload["ttl_seconds"]
    require(type(ttl) is int and APPROVAL_TTL_MIN <= ttl <= APPROVAL_TTL_MAX,
            "approval_ttl", "批准有效期须在允许的秒数范围内。",
            minimum=APPROVAL_TTL_MIN, maximum=APPROVAL_TTL_MAX)
    return ttl


def stamp(now=None):
    return time.time() if now is None else now


def create(store, payload):
    object_fields(payload, ("name", "source"))
    lane = name(payload["name"])
    source = store.cartridge(payload["source"])["digest"]
    with store.control.connection(write=True) as db:
        inserted = db.execute("INSERT OR IGNORE INTO lane(name,origin,active) VALUES (?,?,?)", (lane, source, source))
        if not inserted.rowcount:
            raise DomainError("lane_exists", "通道已经存在。", status=409)
        return lane_record(db, lane)


def check_generation(current, expected):
    if current["generation"] != expected:
        raise DomainError("stale_generation", "通道代数已变化，请重新核对指针。", status=409,
                          details={"current": current["generation"], "active": current["active"]})


def check_predecessor(current, imprint):
    if current["active"] != imprint["certificate"]["source"]:
        raise DomainError("wrong_predecessor", "候选的来源与通道当前指针不同。", status=409,
                          details={"active": current["active"], "source": imprint["certificate"]["source"]})


def append_event(db, current, action, after, imprint_id, approval_id=None):
    return db.execute(
        "INSERT INTO lane_event(lane,generation,action,before,after,imprint,approval,previous_head) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (current["name"], current["generation"] + 1, action, current["active"], after,
         imprint_id, approval_id, current["head"]),
    ).lastrowid


def activate(store, lane, payload):
    """直接切换（保留给既有工作流）：代数与来源前置条件在同一事务内原子决定。"""
    object_fields(payload, ("generation", "imprint"))
    expected = generation(payload["generation"])
    imprint = view(store, identifier(payload["imprint"]))
    candidate = imprint["checksum"]
    store.image(candidate)
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        check_predecessor(current, imprint)
        require(current["active"] != candidate, "unchanged", "候选与当前镜像相同，无需切换。")
        head = append_event(db, current, "activate", candidate, imprint["id"])
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
        return lane_record(db, lane)


def request_approval(store, lane, payload):
    """登记一份可过期的批准：只冻结候选、前驱和代数，不改变通道指针。"""
    object_fields(payload, ("generation", "imprint"), ("ttl_seconds",))
    expected = generation(payload["generation"])
    ttl = ttl_field(payload)
    imprint = view(store, identifier(payload["imprint"]))
    candidate = imprint["checksum"]
    store.image(candidate)
    now = stamp()
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        check_predecessor(current, imprint)
        require(current["active"] != candidate, "unchanged", "候选与当前镜像相同，无需切换。")
        cur = db.execute(
            "INSERT INTO lane_approval(lane,imprint,candidate,predecessor,lane_generation,ttl_seconds,expires_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (current["name"], imprint["id"], candidate, current["active"],
             current["generation"], ttl, _iso(now + ttl)),
        )
        return _approval_view(approval_record(db, cur.lastrowid), now)


def commit_approval(store, lane, payload):
    """凭批准编号生效：在同一事务内复核过期、代数、前驱和重复生效，再原子移动指针。"""
    object_fields(payload, ("approval",))
    approval_id = identifier(payload["approval"])
    lane = name(lane)
    now = stamp()
    with store.control.connection(write=True) as db:
        approval = approval_record(db, approval_id)
        if approval["lane"] != lane:
            raise DomainError("not_found", "批准不属于该通道。", status=404)
        current = lane_record(db, lane)
        status = _evaluate(approval, current, now)
        if status != "open":
            _settle(db, approval, status, now)
            db.commit()
            raise _approval_error(status, approval, current)
        head = append_event(db, current, "approval_commit", approval["candidate"],
                            approval["imprint"], approval_id)
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                   (approval["candidate"], head, lane))
        db.execute("UPDATE lane_approval SET status='committed',event=?,decided_at=? WHERE id=?",
                   (head, _iso(now), approval_id))
        return {
            "lane": lane_record(db, lane),
            "approval": _approval_view(approval_record(db, approval_id), now),
            "event": dict(wanted(db, "SELECT * FROM lane_event WHERE id=?", (head,))),
        }


def _evaluate(approval, current, now):
    if approval["status"] != "open":
        return approval["status"]
    if now >= _epoch(approval["expires_at"]):
        return "expired"
    if current["active"] != approval["predecessor"]:
        return "stale_predecessor"
    if current["generation"] != approval["lane_generation"]:
        return "stale_generation"
    return "open"


def _settle(db, approval, status, now):
    if approval["status"] == "open":
        db.execute("UPDATE lane_approval SET status=?,decided_at=? WHERE id=?",
                   (status, _iso(now), approval["id"]))


def _approval_error(status, approval, current):
    messages = {
        "expired": ("approval_expired", "批准已超过有效期，不能生效，请重新批准。"),
        "stale_generation": ("stale_generation", "批准时的通道代数已变化，批准失效。"),
        "stale_predecessor": ("stale_predecessor", "批准时的前驱指针已变化，批准失效。"),
        "committed": ("approval_replayed", "该批准已经生效，不能重复切换。"),
    }
    code, message = messages[status]
    return DomainError(code, message, status=409, details={
        "approval": approval["id"], "status": status,
        "approved_generation": approval["lane_generation"], "current_generation": current["generation"],
        "predecessor": approval["predecessor"], "active": current["active"],
        "candidate": approval["candidate"],
    })


def rollback(store, lane, payload):
    object_fields(payload, ("generation",))
    expected = generation(payload["generation"])
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["head"] is None:
            raise DomainError("no_predecessor", "通道已经处于原始镜像。", status=409)
        head = wanted(db, "SELECT * FROM lane_event WHERE id=? AND lane=?", (current["head"], lane))
        event_id = append_event(db, current, "rollback", head["before"], head["imprint"])
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                   (head["before"], head["previous_head"], lane))
        _invalidate_open(db, lane, current, stamp())
        return lane_record(db, lane)


def _invalidate_open(db, lane, previous, now):
    """回退改变代数与指针后，仍开放的批准按观察到的失效原因落账，保留可核对结论。"""
    rows = db.execute(
        "SELECT * FROM lane_approval WHERE lane=? AND status='open'", (lane,)
    ).fetchall()
    for row in rows:
        approval = record(row)
        if now >= _epoch(approval["expires_at"]):
            status = "expired"
        elif previous["active"] != approval["predecessor"]:
            status = "stale_predecessor"
        elif previous["generation"] != approval["lane_generation"]:
            status = "stale_generation"
        else:
            continue
        db.execute("UPDATE lane_approval SET status=?,decided_at=? WHERE id=?",
                   (status, _iso(now), approval["id"]))


def approval_view(store, lane, approval_id):
    now = stamp()
    with store.control.connection() as db:
        lane = name(lane)
        approval = approval_record(db, approval_id)
        if approval["lane"] != lane:
            raise DomainError("not_found", "批准不属于该通道。", status=404)
        current = lane_record(db, lane)
        return _approval_view(approval, now, current)


def _approval_view(approval, now, current=None):
    result = dict(approval)
    result["status_label"] = APPROVAL_LABELS[approval["status"]]
    result["expires_epoch"] = _epoch(approval["expires_at"])
    result["remaining_seconds"] = max(0, round(result["expires_epoch"] - now))
    live_status = approval["status"]
    if live_status == "open" and now >= result["expires_epoch"]:
        live_status = "expired"
    result["live_status"] = live_status
    result["live_status_label"] = APPROVAL_LABELS[live_status]
    result["predecessor_matches"] = None if current is None else current["active"] == approval["predecessor"]
    result["generation_matches"] = None if current is None else current["generation"] == approval["lane_generation"]
    return result


def history(store, lane):
    now = stamp()
    with store.control.connection() as db:
        lane = name(lane)
        current = lane_record(db, lane)
        events = [dict(row) for row in db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?",
                                                (lane, MAX_LIST))]
        approvals = [_approval_view(record(row), now, current) for row in db.execute(
            "SELECT * FROM lane_approval WHERE lane=? ORDER BY id DESC LIMIT ?", (lane, MAX_LIST))]
        return {"lane": current, "events": events, "approvals": approvals,
                "truncated": current["generation"] > MAX_LIST}


def _iso(epoch_seconds):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _epoch(iso_text):
    from datetime import datetime, timezone
    text = iso_text[:-1] if iso_text.endswith("Z") else iso_text
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()
