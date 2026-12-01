"""Explicit relation-schema versions for the control library.

Version 1 (the historical layout) keeps lane events in ``lane_event`` without a
shared numbering column and lets ``lane.head`` point at any event row.  Version
2 adds a shared ledger table (``control_schema``), a stable ``log_id`` that
continues across upgrades, and a composite ``(lane, head)`` reference so the
database itself refuses a head event that belongs to another lane.

The upgrade runs in three committed steps (mark -> rebuild -> verify) so an
interrupted run can be recognised and resumed, and hand-made cross-lane heads
are repaired with a recorded reason instead of being copied into a state the
new constraints cannot represent.
"""

import json
import sqlite3

from .errors import DomainError

SCHEMA = 2

EVENT_DDL = """CREATE TABLE lane_event (
    id INTEGER PRIMARY KEY,
    log_id INTEGER NOT NULL UNIQUE,
    lane TEXT NOT NULL REFERENCES lane(name),
    generation INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('activate','rollback')),
    before TEXT NOT NULL REFERENCES image(digest),
    after TEXT NOT NULL REFERENCES image(digest),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    previous_head INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (lane, generation),
    UNIQUE (lane, id)
)"""

LANE_DDL = """CREATE TABLE lane (
    name TEXT PRIMARY KEY,
    origin TEXT NOT NULL REFERENCES cartridge(digest),
    active TEXT NOT NULL REFERENCES image(digest),
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    head INTEGER,
    FOREIGN KEY (name, head) REFERENCES lane_event(lane, id)
)"""


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _lane_foreign_keys(db):
    return {row[3]: row[2] for row in db.execute("PRAGMA foreign_key_list(lane)")}


def _ledger(db):
    if "control_schema" not in _tables(db):
        return []
    return [dict(row) for row in db.execute("SELECT * FROM control_schema ORDER BY id")]


def _latest_record(db):
    if "control_schema" not in _tables(db):
        return None
    return next(iter(db.execute("SELECT * FROM control_schema WHERE version=? ORDER BY id DESC LIMIT 1",
                                (SCHEMA,))), None)


def inspect(db):
    """Return ``(version, state)`` for an open control connection.

    States: ``empty`` and ``current`` (nothing to do), ``upgradeable`` (old
    layout ready for the one-way install), ``resume`` (a previous run committed
    the new layout but never verified it), ``unrecognized``.
    """
    tables = _tables(db)
    if "lane_event" not in tables and "lane" not in tables:
        return 0, "empty"
    if "lane_event" not in tables or "lane" not in tables:
        return 0, "unrecognized"
    if "log_id" not in _columns(db, "lane_event"):
        return 1, "upgradeable"
    if _lane_foreign_keys(db).get("head") != "lane_event" or \
            _columns(db, "lane_event") & {"log_id"} != {"log_id"}:
        return 1, "unrecognized"
    record = _latest_record(db)
    if record is not None and record["state"] in {"installing", "failed"}:
        return 1, "resume"
    return SCHEMA, "current"


def check(control):
    with control.connection() as db:
        version, state = inspect(db)
    if state == "unrecognized":
        raise DomainError("schema_unrecognized", "控制库的关系模式不在本程序可识别的版本内，"
                          "请核对升级记录后再启动。", status=409, details={"version": version})
    return version, state


def declare_current(db):
    record = _latest_record(db)
    if record is not None and record["state"] in {"installed", "repaired", "declared"}:
        return
    db.execute("INSERT INTO control_schema(version,label,state,from_version,note) VALUES (?,?,?,?,?)",
               (SCHEMA, f"schema-{SCHEMA}", "declared", None,
                "控制库按本程序约定处于第 2 版关系模式。"))


# ---------------------------------------------------------------- audit/repair

def _audit(db):
    """Check that saved facts can be represented under version 2.

    Returns ``(fatal, repairs)``.  Fatal findings mean a pointer or artifact is
    missing entirely: the old file is left untouched and nothing is upgraded.
    Repairable findings are cross-lane or dangling head links; they are replaced
    with the newest event of the same lane that explains the preserved active
    digest, and each replacement is recorded in ``lane_repair``.
    """
    lanes = [dict(row) for row in db.execute("SELECT name,origin,active,generation,head FROM lane")]
    events = [dict(row) for row in db.execute(
        "SELECT id,lane,generation,action,before,after,imprint,previous_head FROM lane_event ORDER BY id")]
    by_id = {event["id"]: event for event in events}
    images = {row[0] for row in db.execute("SELECT digest FROM image")}
    cartridges = {row[0] for row in db.execute("SELECT digest FROM cartridge")}
    imprints = {row[0] for row in db.execute("SELECT id FROM imprint")}
    lane_names = {lane["name"] for lane in lanes}

    fatal = []
    for lane in lanes:
        if lane["origin"] not in cartridges:
            fatal.append({"kind": "origin_missing", "lane": lane["name"], "value": lane["origin"]})
        if lane["active"] not in images:
            fatal.append({"kind": "active_missing", "lane": lane["name"], "value": lane["active"]})
    for event in events:
        if event["lane"] not in lane_names:
            fatal.append({"kind": "event_lane_missing", "event": event["id"], "value": event["lane"]})
        for column in ("before", "after"):
            if event[column] not in images:
                fatal.append({"kind": f"event_{column}_missing", "event": event["id"], "value": event[column]})
        if event["imprint"] not in imprints:
            fatal.append({"kind": "event_imprint_missing", "event": event["id"], "value": event["imprint"]})
    if fatal:
        return fatal, []

    repairs = []
    for lane in lanes:
        head = lane["head"]
        if head is None:
            continue
        event = by_id.get(head)
        if event is None:
            reason = "head_missing"
        elif event["lane"] != lane["name"]:
            reason = "head_other_lane"
        elif event["after"] != lane["active"]:
            reason = "head_active_mismatch"
        else:
            continue
        replacement = next((candidate["id"] for candidate in reversed(events)
                            if candidate["lane"] == lane["name"] and candidate["after"] == lane["active"]), None)
        repairs.append({"lane": lane["name"], "kind": reason, "event": None,
                        "previous_head": head, "new_head": replacement})
    for event in events:
        pointer = event["previous_head"]
        if pointer is None:
            continue
        target = by_id.get(pointer)
        if target is None:
            reason = "previous_head_missing"
        elif target["lane"] != event["lane"]:
            reason = "previous_head_other_lane"
        else:
            continue
        repairs.append({"lane": event["lane"], "kind": reason, "event": event["id"],
                        "previous_head": pointer, "new_head": None})
    return [], repairs


# ---------------------------------------------------------------- migration

def _connection(control, *, foreign_keys):
    db = sqlite3.connect(control.path, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    db.execute("PRAGMA synchronous=FULL")
    return db


def _mark(db, *, state, from_version, note):
    now = db.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    latest = _latest_record(db)
    if state == "failed" and latest is not None and latest["state"] == "failed" and latest["note"] == note:
        return
    db.execute("UPDATE control_schema SET state='superseded', finished=? "
               "WHERE version=? AND state IN ('installing','failed')", (now, SCHEMA))
    db.execute("INSERT INTO control_schema(version,label,state,from_version,note,started) "
               "VALUES (?,?,?,?,?,?)",
               (SCHEMA, f"schema-{SCHEMA}", state, from_version, note, now))


def _repairs(db):
    return [dict(row) for row in db.execute(
        "SELECT id,lane,kind,previous_value,new_value,detected AS recorded FROM lane_repair ORDER BY id")]


def upgrade(control):
    """Install version 2 on top of version 1, or resume a committed install."""
    db = _connection(control, foreign_keys=True)
    try:
        db.execute("BEGIN IMMEDIATE")
        version, state = inspect(db)
        if state in {"empty", "current"}:
            db.execute("COMMIT")
            return _result(control, version, "current")
        if state == "resume":
            db.execute("COMMIT")
            return _finalize(control)
        if state != "upgradeable":
            db.execute("ROLLBACK")
            raise DomainError("schema_unrecognized", "控制库的关系模式不在本程序可识别的版本内。", status=409)
        fatal, repairs = _audit(db)
        if fatal:
            _mark(db, state="failed", from_version=1,
                  note=json.dumps({"reason": "audit", "findings": fatal}, ensure_ascii=False, sort_keys=True))
            db.execute("COMMIT")
            raise DomainError("schema_conflict", "旧控制库存在无法保真升级的事实，既有记录未改写，失败原因已登记，请修复后重启。",
                             status=409, details={"findings": fatal})
        _mark(db, state="installing", from_version=1,
              note=json.dumps({"reason": "upgrade", "repairs": len(repairs), "log_id": 0},
                              ensure_ascii=False, sort_keys=True))
        db.execute("COMMIT")
    except DomainError:
        raise
    except sqlite3.Error:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()

    db = _connection(control, foreign_keys=False)
    try:
        db.execute("BEGIN IMMEDIATE")
        # Another process may have completed the rebuild between our mark and
        # this transaction; the ledger then already describes the new layout.
        if "log_id" in _columns(db, "lane_event"):
            db.execute("COMMIT")
            return _finalize(control)
        # Rename the old tables first: SQLite rewrites the old lane -> lane_event
        # reference during those renames, and the rebuilt tables are created
        # afterwards so no rewrite can reach them.
        db.execute("ALTER TABLE lane_event RENAME TO lane_event_v1")
        db.execute("ALTER TABLE lane RENAME TO lane_v1")
        db.execute(EVENT_DDL)
        db.execute("INSERT INTO lane_event(id,log_id,lane,generation,action,before,after,imprint,"
                   "previous_head,created) SELECT id,id,lane,generation,action,before,after,imprint,"
                   "previous_head,created FROM lane_event_v1 ORDER BY id")
        db.execute(LANE_DDL)
        db.execute("INSERT INTO lane(name,origin,active,generation,head) "
                   "SELECT name,origin,active,generation,head FROM lane_v1")
        db.execute("DROP TABLE lane_event_v1")
        db.execute("DROP TABLE lane_v1")
        db.execute("CREATE INDEX IF NOT EXISTS lane_event_lane ON lane_event(lane, generation)")
        for repair in repairs:
            if repair["event"] is None:
                db.execute("UPDATE lane SET head=? WHERE name=?", (repair["new_head"], repair["lane"]))
            else:
                db.execute("UPDATE lane_event SET previous_head=NULL WHERE id=?", (repair["event"],))
            db.execute("INSERT INTO lane_repair(lane,kind,previous_value,new_value) VALUES (?,?,?,?)",
                       (repair["lane"], repair["kind"], json.dumps(repair["previous_head"]),
                        json.dumps(repair["new_head"])))
        db.execute("COMMIT")
    except Exception:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    return _finalize(control)


def _finalize(control):
    db = _connection(control, foreign_keys=True)
    try:
        db.execute("BEGIN IMMEDIATE")
        version, state = inspect(db)
        if state == "current" and version == SCHEMA:
            verified = next((r for r in reversed(_ledger(db))
                             if r["version"] == SCHEMA and r["state"] in {"installed", "repaired"}), None)
            if verified is not None:
                # Another process finished the same upgrade between our mark and
                # this transaction: keep its single, complete result.
                db.execute("COMMIT")
                return _result(control, 1, verified["state"])
        if state not in {"current", "resume"}:
            db.execute("ROLLBACK")
            raise DomainError("schema_pending", "结构升级尚未完成，请检查控制库后重试。", status=503)
        violations = [dict(zip(("table", "rowid", "parent", "fkid"), row))
                      for row in db.execute("PRAGMA foreign_key_check")]
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        repairs = _repairs(db)
        note = json.dumps({"reason": "verify", "repairs": len(repairs),
                           "foreign_key_check": len(violations), "integrity_check": integrity},
                          ensure_ascii=False, sort_keys=True)
        if violations or integrity != "ok":
            _mark(db, state="failed", from_version=1, note=note)
            db.execute("COMMIT")
            raise DomainError("schema_verify", "升级后的控制库未通过引用或完整性核对。", status=409,
                             details={"violations": violations[:20], "integrity": integrity})
        _mark(db, state="repaired" if repairs else "installed", from_version=1, note=note)
        db.execute("COMMIT")
    finally:
        db.close()
    return _result(control, 1, "repaired" if repairs else "installed")


def repair_attention(control):
    """Cross-lane heads found impossible under the new reference stay visible."""
    with control.connection() as db:
        if "lane_repair" not in _tables(db):
            return []
        return [dict(row) for row in db.execute(
            "SELECT id,lane,kind,previous_value,new_value,detected AS recorded FROM lane_repair "
            "WHERE kind LIKE 'head_%' ORDER BY id")]


def _result(control, from_version, state):
    with control.connection() as db:
        return {"from": from_version, "to": SCHEMA, "state": state,
                "repairs": _repairs(db) if "lane_repair" in _tables(db) else [],
                "ledger": _ledger(db)}


def status(control):
    with control.connection() as db:
        version, state = inspect(db)
        return {"version": version, "schema": SCHEMA, "state": state,
                "ledger": _ledger(db),
                "repairs": _repairs(db) if "lane_repair" in _tables(db) else []}


def ledger(control):
    with control.connection() as db:
        return _ledger(db)
