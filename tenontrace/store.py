from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .receipts import acknowledge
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

    def add_queued_rehearsal(self, blueprint, plan, limit):
        with self.control.connection(write=True) as db:
            pending = db.execute("SELECT count(*) AS n FROM rehearsal WHERE state IN ('queued','running')").fetchone()["n"]
            if pending >= limit:
                raise DomainError("queue_full", "演练队列已满，请稍后重试。", status=429,
                                  details={"limit": limit, "pending": pending})
            cur = db.execute("INSERT INTO rehearsal(blueprint,state,receipt) VALUES (?,'queued',?)",
                             (blueprint, encode(acknowledge(plan, "queued"))))
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (cur.lastrowid,))

    def claim_rehearsal(self, identity):
        with self.control.connection(write=True) as db:
            cur = db.execute("UPDATE rehearsal SET state='running', receipt=json_set(receipt,'$.status','running') "
                             "WHERE id=? AND state='queued'", (identifier(identity),))
            if not cur.rowcount:
                return None
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identity,))

    def finish_rehearsal(self, identity, final, data):
        with self.control.connection(write=True) as db:
            row = db.execute("SELECT state FROM rehearsal WHERE id=?", (identifier(identity),)).fetchone()
            if row is None or row["state"] != "running":
                return None
            candidate = final["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            db.execute("UPDATE rehearsal SET state='done', candidate=?, receipt=? WHERE id=?",
                       (candidate, encode(final), identity))
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identity,))

    def cancel_rehearsal(self, identity):
        with self.control.connection(write=True) as db:
            cur = db.execute("UPDATE rehearsal SET state='cancelled', receipt=json_set(receipt,'$.status','cancelled') "
                             "WHERE id=? AND state='queued'", (identifier(identity),))
            if not cur.rowcount:
                raise DomainError("cancel_state", "只有排队中的演练可以取消。", status=409)
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identity,))

    def interrupt_unfinished(self):
        with self.control.connection(write=True) as db:
            cur = db.execute("UPDATE rehearsal SET state='interrupted', receipt=json_set(receipt,'$.status','interrupted') "
                             "WHERE state IN ('queued','running')")
            return cur.rowcount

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
                    "SELECT id,blueprint,candidate,state,created,json_extract(receipt,'$.status') AS status "
                    "FROM rehearsal ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "imprints": [dict(r) for r in db.execute(
                    "SELECT id,rehearsal,checksum,created FROM imprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "lanes": [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))],
            }
