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

    def deliveries(self):
        with self.control.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT d.*, (SELECT count(*) FROM delivery s WHERE s.digest=d.digest) AS shared_count "
                "FROM delivery d ORDER BY d.id DESC LIMIT ?", (MAX_LIST,))]

    def delivery(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM delivery WHERE id=?", (identifier(identity),))

    def add_delivery(self, identity, title, previous, note):
        with self.control.connection(write=True) as db:
            if previous is not None:
                wanted(db, "SELECT id FROM delivery WHERE id=?", (identifier(previous),))
            cur = db.execute("INSERT INTO delivery(digest,title,previous,note) VALUES (?,?,?,?)",
                             (identity, title, previous, note))
            return wanted(db, "SELECT * FROM delivery WHERE id=?", (cur.lastrowid,))

    def deliveries_for_digest(self, identity):
        with self.control.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM delivery WHERE digest=? ORDER BY id DESC LIMIT ?", (checksum(identity), MAX_LIST))]

    def delivery_chain(self, identity):
        chain = []
        with self.control.connection() as db:
            current = identifier(identity)
            seen = set()
            while current is not None and current not in seen and len(seen) < MAX_LIST:
                seen.add(current)
                row = wanted(db, "SELECT * FROM delivery WHERE id=?", (current,))
                chain.append(dict(row))
                current = row["previous"]
        chain.reverse()
        return chain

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
                "deliveries": [dict(r) for r in db.execute(
                    "SELECT d.id,d.digest,d.title,d.previous,d.note,d.created,"
                    "json_extract(c.catalog,'$.total_rows') AS total_rows,"
                    "(SELECT count(*) FROM delivery s WHERE s.digest=d.digest) AS shared_count "
                    "FROM delivery d JOIN cartridge c ON c.digest=d.digest "
                    "ORDER BY d.id DESC LIMIT ?", (MAX_LIST,))],
                "cartridges": [dict(r) for r in db.execute(
                    "SELECT c.digest,c.title,c.created,json_extract(c.catalog,'$.total_rows') AS total_rows,"
                    "(SELECT count(*) FROM delivery d WHERE d.digest=c.digest) AS delivery_count,"
                    "(SELECT max(d.id) FROM delivery d WHERE d.digest=c.digest) AS latest_delivery "
                    "FROM cartridge c ORDER BY c.rowid DESC LIMIT ?", (MAX_LIST,))],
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
