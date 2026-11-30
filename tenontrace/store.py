from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .records import checksum, identifier, record, wanted
from .wire import digest, encode


def put_image(db, expected, data):
    require(len(data) <= IMAGE_BYTES and expected == digest(data), "image_identity", "镜像大小或摘要与登记事实不符。")
    db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (expected, data))


class Store:
    def __init__(self, control):
        self.control = control

    def image(self, identity):
        with self.control.connection() as db:
            result = wanted(db, "SELECT bytes FROM image WHERE digest=?", (checksum(identity),))["bytes"]
        if digest(result) != identity:
            raise DomainError("image_integrity", "控制库中的制品摘要不匹配。", status=409)
        return result

    def maybe_cartridge(self, identity):
        with self.control.connection() as db:
            row = db.execute("SELECT * FROM cartridge WHERE digest=?", (checksum(identity),)).fetchone()
        return None if row is None else record(row)

    def cartridge(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (checksum(identity),))

    def add_cartridge(self, identity, title, data, catalog):
        with self.control.connection(write=True) as db:
            put_image(db, identity, data)
            db.execute("INSERT OR IGNORE INTO cartridge(digest,title,catalog) VALUES (?,?,?)", (identity, title, encode(catalog)))
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (identity,))

    def blueprint(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (identifier(identity),))

    def add_blueprint(self, plan, impact):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)", (plan["source"], encode(plan), encode(impact)))
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (cur.lastrowid,))

    def rehearsal(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))

    def add_rehearsal(self, blueprint, receipt, data):
        with self.control.connection(write=True) as db:
            candidate = receipt["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            cur = db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                             (blueprint, candidate, encode(receipt)))
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (cur.lastrowid,))

    def overview(self):
        with self.control.connection() as db:
            return {
                "cartridges": [dict(r) for r in db.execute(
                    "SELECT digest,title,created,json_extract(catalog,'$.total_rows') AS total_rows "
                    "FROM cartridge ORDER BY rowid DESC LIMIT ?", (MAX_LIST,))],
                "blueprints": [dict(r) for r in db.execute(
                    "SELECT id,source,created,json_extract(plan,'$.title') AS title "
                    "FROM blueprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "rehearsals": [dict(r) for r in db.execute(
                    "SELECT id,blueprint,candidate,created,json_extract(receipt,'$.status') AS status "
                    "FROM rehearsal ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "imprints": [dict(r) for r in db.execute(
                    "SELECT id,rehearsal,checksum,created FROM imprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "lanes": [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))],
                "live_sessions": [dict(r) for r in db.execute(
                    "SELECT name,blueprint,status,seal_budget,captured,applied,latest,last_rehearsal,imprint "
                    "FROM live_session ORDER BY name LIMIT ?", (MAX_LIST,))],
            }

    def live_session(self, name):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM live_session WHERE name=?", (name,))

    def maybe_live_session(self, name):
        with self.control.connection() as db:
            row = db.execute("SELECT * FROM live_session WHERE name=?", (name,)).fetchone()
        return None if row is None else record(row)

    def add_live_session(self, name, blueprint, plan_source, seal_budget, base):
        with self.control.connection(write=True) as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO live_session(name,blueprint,plan_source,seal_budget,base,latest) "
                "VALUES (?,?,?,?,?,?)", (name, blueprint, plan_source, seal_budget, base, base))
            if not inserted.rowcount:
                raise DomainError("live_session_exists", "活库追平会话已经存在。", status=409)
            return wanted(db, "SELECT * FROM live_session WHERE name=?", (name,))

    def live_batches(self, name):
        with self.control.connection() as db:
            return [record(r) for r in db.execute(
                "SELECT * FROM live_batch WHERE session=? ORDER BY seq", (name,))]

    def pending_live_batches(self, name):
        with self.control.connection() as db:
            return [record(r) for r in db.execute(
                "SELECT * FROM live_batch WHERE session=? AND state='pending' ORDER BY seq", (name,))]

    def add_live_batch(self, name, seq, label, before, after, delta):
        with self.control.connection(write=True) as db:
            cur = db.execute(
                "INSERT INTO live_batch(session,seq,state,label,before,after,delta) "
                "VALUES (?,?,'pending',?,?,?,?)", (name, seq, label, before, after, encode(delta)))
            db.execute("UPDATE live_session SET captured=captured+1, latest=? WHERE name=?", (after, name))
            return wanted(db, "SELECT * FROM live_batch WHERE id=?", (cur.lastrowid,))

    def mark_live_batch(self, batch_id, state, rehearsal):
        with self.control.connection(write=True) as db:
            db.execute("UPDATE live_batch SET state=?,rehearsal=?,updated=CURRENT_TIMESTAMP WHERE id=?",
                       (state, rehearsal, batch_id))
            if state == "applied":
                db.execute("UPDATE live_session SET applied=applied+1,last_rehearsal=? WHERE name="
                           "(SELECT session FROM live_batch WHERE id=?)", (rehearsal, batch_id))

    def mark_live_session_rehearsal(self, name, rehearsal):
        with self.control.connection(write=True) as db:
            db.execute("UPDATE live_session SET last_rehearsal=? WHERE name=?", (rehearsal, name))

    def seal_live_session(self, name, rehearsal, imprint, latest):
        with self.control.connection(write=True) as db:
            db.execute(
                "UPDATE live_session SET status='sealed',last_rehearsal=?,imprint=?,latest=?,"
                "sealed_at=CURRENT_TIMESTAMP WHERE name=?", (rehearsal, imprint, latest, name))
            return wanted(db, "SELECT * FROM live_session WHERE name=?", (name,))
