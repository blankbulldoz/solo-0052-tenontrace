import sqlite3

from .bounds import MAX_LIST
from .control_schema import status as schema_status
from .errors import DomainError, require
from .imprints import view
from .names import name
from .records import identifier, wanted
from .shapes import generation, object_fields


def lane_record(db, lane):
    return wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))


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


def append(db, current, action, after, imprint):
    log_id = db.execute("SELECT coalesce(max(log_id),0)+1 FROM lane_event").fetchone()[0]
    return db.execute(
        "INSERT INTO lane_event(log_id,lane,generation,action,before,after,imprint,previous_head) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (log_id, current["name"], current["generation"] + 1, action, current["active"], after, imprint,
         current["head"]),
    ).lastrowid


def activate(store, lane, payload):
    object_fields(payload, ("generation", "imprint"))
    expected = generation(payload["generation"])
    imprint = view(store, identifier(payload["imprint"]))
    candidate = imprint["checksum"]
    store.image(candidate)
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["active"] != imprint["certificate"]["source"]:
            raise DomainError("wrong_predecessor", "候选的来源与通道当前指针不同。", status=409,
                              details={"active": current["active"], "source": imprint["certificate"]["source"]})
        require(current["active"] != candidate, "unchanged", "候选与当前镜像相同，无需切换。")
        head = append(db, current, "activate", candidate, imprint["id"])
        try:
            db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
        except sqlite3.IntegrityError as exc:
            raise DomainError("head_lane_mismatch", "控制库拒绝把另一通道的事件设为当前 head。", status=409) from exc
        return lane_record(db, lane)


def rollback(store, lane, payload):
    object_fields(payload, ("generation",))
    expected = generation(payload["generation"])
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["head"] is None:
            raise DomainError("no_predecessor", "通道已经处于原始镜像。", status=409)
        head = wanted(db, "SELECT * FROM lane_event WHERE id=? AND lane=?", (current["head"], lane))
        append(db, current, "rollback", head["before"], head["imprint"])
        try:
            db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                       (head["before"], head["previous_head"], lane))
        except sqlite3.IntegrityError as exc:
            raise DomainError("head_lane_mismatch", "控制库拒绝把另一通道的事件设为当前 head。", status=409) from exc
        return lane_record(db, lane)


def history(store, lane):
    with store.control.connection() as db:
        current = lane_record(db, name(lane))
        events = [dict(row) for row in db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?",
                                                (lane, MAX_LIST))]
        return {"lane": current, "events": events, "truncated": current["generation"] > MAX_LIST,
                "schema": schema_status(store.control)}
