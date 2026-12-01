from .bounds import MAX_LIST
from .errors import DomainError
from .imprints import verify
from .names import name
from .records import identifier, wanted
from .shapes import generation, object_fields


def event_at(db, lane, identity):
    if identity is None:
        return None
    row = db.execute("SELECT * FROM lane_event WHERE id=? AND lane=?", (identity, lane)).fetchone()
    return None if row is None else dict(row)


def evidence_at(db, lane, identity):
    """Seal in force after the given history pointer has been applied."""
    head = identity
    while head is not None:
        event = event_at(db, lane, head)
        if event is None:
            return None
        if event["action"] == "activate":
            return event["imprint"]
        undone = event_at(db, lane, event["previous_head"])
        head = None if undone is None else undone["previous_head"]
    return None


def lane_record(db, lane):
    current = wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))
    current["evidence"] = evidence_at(db, lane, current["head"])
    proof = None if current["evidence"] is None else db.execute(
        "SELECT checksum, json_extract(certificate,'$.certificate_sha256') AS certificate_sha256 "
        "FROM imprint WHERE id=?", (current["evidence"],)).fetchone()
    current["evidence_checksum"] = None if proof is None else proof["checksum"]
    current["evidence_certificate_sha256"] = None if proof is None else proof["certificate_sha256"]
    head = event_at(db, lane, current["head"])
    current["rebound"] = head is not None and head["action"] == "activate" and head["before"] == head["after"]
    return current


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
                          details={"current": current["generation"], "active": current["active"],
                                   "evidence": current["evidence"]})


def append(db, current, action, after, imprint):
    return db.execute(
        "INSERT INTO lane_event(lane,generation,action,before,after,imprint,previous_head) VALUES (?,?,?,?,?,?,?)",
        (current["name"], current["generation"] + 1, action, current["active"], after, imprint, current["head"]),
    ).lastrowid


def activate(store, lane, payload):
    object_fields(payload, ("generation", "imprint"))
    expected = generation(payload["generation"])
    imprint = verify(store, identifier(payload["imprint"]))
    candidate = imprint["checksum"]
    store.image(candidate)
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["origin"] != imprint["certificate"]["source"]:
            raise DomainError("wrong_predecessor", "候选的计划来源与通道登记来源不同。", status=409,
                              details={"origin": current["origin"], "source": imprint["certificate"]["source"]})
        if current["active"] == candidate and current["evidence"] == imprint["id"]:
            raise DomainError("unchanged", "候选镜像与当前审批依据都相同，无需切换。", status=409,
                              details={"current": current["generation"], "active": current["active"],
                                       "evidence": current["evidence"]})
        head = append(db, current, "activate", candidate, imprint["id"])
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
        return lane_record(db, lane)


def rollback(store, lane, payload):
    object_fields(payload, ("generation",))
    expected = generation(payload["generation"])
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["head"] is None:
            raise DomainError("no_predecessor", "通道已经处于原始镜像。", status=409)
        undone = wanted(db, "SELECT * FROM lane_event WHERE id=? AND lane=?", (current["head"], lane))
        append(db, current, "rollback", undone["before"], undone["imprint"])
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                   (undone["before"], undone["previous_head"], lane))
        return lane_record(db, lane)


def history(store, lane):
    lane = name(lane)
    with store.control.connection() as db:
        current = lane_record(db, lane)
        events = [dict(row) for row in db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?",
                                                (lane, MAX_LIST))]
        for event in events:
            event["content_unchanged"] = event["before"] == event["after"]
            event["rebound"] = event["action"] == "activate" and event["content_unchanged"]
            event["evidence_before"] = evidence_at(db, lane, event["previous_head"])
            event["evidence_after"] = evidence_at(db, lane, event["id"])
        return {"lane": current, "events": events, "truncated": current["generation"] > MAX_LIST}
