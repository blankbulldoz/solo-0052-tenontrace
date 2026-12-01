from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .records import checksum, identifier, record, wanted
from .wire import digest, encode


def put_image(db, expected, data):
    require(len(data) <= IMAGE_BYTES and expected == digest(data), "image_identity", "镜像大小或摘要与登记事实不符。")
    db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (expected, data))


def blueprint_record(db, identity):
    return wanted(
        db,
        "SELECT b.id,b.source,b.plan,b.impact,b.created,c.title AS source_title,c.created AS source_created "
        "FROM blueprint b LEFT JOIN cartridge c ON c.digest=b.source WHERE b.id=?",
        (identity,),
    )


def rehearsal_record(db, identity):
    return wanted(
        db,
        "SELECT r.id,r.blueprint,r.candidate,r.receipt,r.created,"
        "b.source AS source,json_extract(b.plan,'$.title') AS plan_title,"
        "c.title AS source_title "
        "FROM rehearsal r LEFT JOIN blueprint b ON b.id=r.blueprint "
        "LEFT JOIN cartridge c ON c.digest=b.source WHERE r.id=?",
        (identity,),
    )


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
            return blueprint_record(db, identifier(identity))

    def add_blueprint(self, plan, impact):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)", (plan["source"], encode(plan), encode(impact)))
            return blueprint_record(db, cur.lastrowid)

    def rehearsal(self, identity):
        with self.control.connection() as db:
            return rehearsal_record(db, identifier(identity))

    def rehearsals_for(self, blueprint):
        with self.control.connection() as db:
            return [rehearsal_record(db, row["id"]) for row in db.execute(
                "SELECT id FROM rehearsal WHERE blueprint=? ORDER BY id DESC LIMIT ?",
                (identifier(blueprint), MAX_LIST))]

    def add_rehearsal(self, blueprint, receipt, data):
        with self.control.connection(write=True) as db:
            candidate = receipt["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            cur = db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                             (blueprint, candidate, encode(receipt)))
            return rehearsal_record(db, cur.lastrowid)

    def overview(self):
        with self.control.connection() as db:
            return {
                "cartridges": [dict(r) for r in db.execute(
                    "SELECT digest,title,created,json_extract(catalog,'$.total_rows') AS total_rows "
                    "FROM cartridge ORDER BY rowid DESC LIMIT ?", (MAX_LIST,))],
                "blueprints": [dict(r) for r in db.execute(
                    "SELECT b.id,b.source,b.created,json_extract(b.plan,'$.title') AS title,"
                    "c.title AS source_title,json_extract(b.impact,'$.rows_copied') AS rows_copied "
                    "FROM blueprint b LEFT JOIN cartridge c ON c.digest=b.source "
                    "ORDER BY b.id DESC LIMIT ?", (MAX_LIST,))],
                "rehearsals": [dict(r) for r in db.execute(
                    "SELECT r.id,r.blueprint,r.candidate,r.created,b.source AS source,"
                    "json_extract(r.receipt,'$.status') AS status,"
                    "json_extract(b.plan,'$.title') AS plan_title,c.title AS source_title "
                    "FROM rehearsal r LEFT JOIN blueprint b ON b.id=r.blueprint "
                    "LEFT JOIN cartridge c ON c.digest=b.source "
                    "ORDER BY r.id DESC LIMIT ?", (MAX_LIST,))],
                "imprints": [dict(r) for r in db.execute(
                    "SELECT i.id,i.rehearsal,i.checksum,i.created,b.source AS source,"
                    "json_extract(b.plan,'$.title') AS plan_title,c.title AS source_title "
                    "FROM imprint i JOIN rehearsal r ON r.id=i.rehearsal "
                    "JOIN blueprint b ON b.id=r.blueprint JOIN cartridge c ON c.digest=b.source "
                    "ORDER BY i.id DESC LIMIT ?", (MAX_LIST,))],
                "lanes": [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))],
            }
