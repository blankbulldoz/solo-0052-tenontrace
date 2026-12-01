from .bounds import IMAGE_BYTES, MAX_LIST
from .documents import annotate, annotate_receipt, marker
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
            row = wanted(db, "SELECT * FROM blueprint WHERE id=?", (identifier(identity),))
        return annotate("plan", row, row["plan"])

    def add_blueprint(self, plan, impact):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)", (plan["source"], encode(plan), encode(impact)))
            return annotate("plan", wanted(db, "SELECT * FROM blueprint WHERE id=?", (cur.lastrowid,)), plan)

    def rehearsal(self, identity):
        with self.control.connection() as db:
            row = wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))
        return annotate_receipt(row)

    def add_rehearsal(self, blueprint, receipt, data):
        with self.control.connection(write=True) as db:
            candidate = receipt["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            cur = db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                             (blueprint, candidate, encode(receipt)))
            return annotate_receipt(wanted(db, "SELECT * FROM rehearsal WHERE id=?", (cur.lastrowid,)))

    def overview(self):
        with self.control.connection() as db:
            return {
                "cartridges": [dict(r) for r in db.execute(
                    "SELECT digest,title,created,json_extract(catalog,'$.total_rows') AS total_rows "
                    "FROM cartridge ORDER BY rowid DESC LIMIT ?", (MAX_LIST,))],
                "blueprints": [annotate("plan", {"id": r["id"], "source": r["source"], "created": r["created"],
                                                 "title": r["title"]}, marker(r["format"]))
                               for r in db.execute(
                    "SELECT id,source,created,json_extract(plan,'$.title') AS title,"
                    "json_extract(plan,'$.format') AS format "
                    "FROM blueprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "rehearsals": [annotate("receipt", {"id": r["id"], "blueprint": r["blueprint"],
                                                    "candidate": r["candidate"], "created": r["created"],
                                                    "status": r["status"]}, marker(r["format"]))
                               for r in db.execute(
                    "SELECT id,blueprint,candidate,created,json_extract(receipt,'$.status') AS status,"
                    "json_extract(receipt,'$.format') AS format "
                    "FROM rehearsal ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "imprints": [annotate("certificate", {"id": r["id"], "rehearsal": r["rehearsal"],
                                                       "checksum": r["checksum"], "created": r["created"]},
                                      marker(r["format"]))
                             for r in db.execute(
                    "SELECT id,rehearsal,checksum,created,json_extract(certificate,'$.format') AS format "
                    "FROM imprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "lanes": [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))],
            }
