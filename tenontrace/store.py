from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .records import checksum, identifier, record, wanted
from .wire import decode, digest, encode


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

    def raw_image(self, identity):
        with self.control.connection() as db:
            row = db.execute("SELECT bytes FROM image WHERE digest=?", (checksum(identity),)).fetchone()
        return None if row is None else row["bytes"]

    def restore_image(self, identity, data):
        """Rewrite bytes for a known digest, replacing a corrupted row with verified content."""
        require(digest(data) == checksum(identity), "image_identity", "修复字节与摘要不符。")
        with self.control.connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (checksum(identity), data))
            db.execute("UPDATE image SET bytes=? WHERE digest=?", (data, checksum(identity)))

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

    def rehearsal_plan(self, identity):
        with self.control.connection() as db:
            entry = wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))
            plan = wanted(db, "SELECT * FROM blueprint WHERE id=?", (entry["blueprint"],))
        return entry, plan

    def audit(self, identity):
        with self.control.connection() as db:
            rows = db.execute(
                "SELECT * FROM audit_event WHERE imprint=? ORDER BY id DESC LIMIT ?",
                (identifier(identity), MAX_LIST)).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["findings"] = decode(event["findings"])
            if event["disposition"] is not None:
                event["disposition"] = decode(event["disposition"])
            events.append(event)
        return events

    def add_audit(self, imprint, action, *, scope, findings, expected=None, observed=None, bytes_=0, disposition=None):
        with self.control.connection(write=True) as db:
            cur = db.execute(
                "INSERT INTO audit_event(imprint,action,scope,expected,observed,bytes,findings,disposition) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (identifier(imprint), action, scope, expected, observed, bytes_, encode(findings), disposition))
            return record(db.execute("SELECT * FROM audit_event WHERE id=?", (cur.lastrowid,)).fetchone())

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
            }
