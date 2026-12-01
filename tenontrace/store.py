import sqlite3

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

    def add_blueprint(self, plan, impact, aliases=None):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)",
                             (plan["source"], encode(plan), encode(impact)))
            if aliases is not None:
                db.execute(
                    "INSERT INTO alias_generation(blueprint,generation,action,reason,entries) "
                    "VALUES (?,?,?,?,?)",
                    (cur.lastrowid, 0, "freeze", "冻结计划时登记", encode(aliases)))
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (cur.lastrowid,))

    def add_alias_generation(self, blueprint, generation, action, reason, entries):
        with self.control.connection(write=True) as db:
            try:
                db.execute(
                    "INSERT INTO alias_generation(blueprint,generation,action,reason,entries) VALUES (?,?,?,?,?)",
                    (blueprint, generation, action, reason, encode(entries)))
            except sqlite3.IntegrityError as exc:
                raise DomainError("alias_generation", "等价键登记代数已变化，请重新读取后再试。",
                                  status=409, details={"generation": generation}) from exc
            return alias_history(db, blueprint)

    def alias_history(self, blueprint):
        with self.control.connection() as db:
            return alias_history(db, blueprint)

    def rehearsal(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))

    def imprint(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM imprint WHERE id=?", (identifier(identity),))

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


def alias_history(db, blueprint):
    rows = db.execute(
        "SELECT generation,action,reason,entries,created FROM alias_generation "
        "WHERE blueprint=? ORDER BY generation", (blueprint,)).fetchall()
    return [{"generation": row["generation"], "action": row["action"], "reason": row["reason"],
             "entries": decode(row["entries"]), "created": row["created"]} for row in rows]
