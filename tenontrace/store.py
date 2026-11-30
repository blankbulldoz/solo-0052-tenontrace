import json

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

    def shard_set(self, identity):
        with self.control.connection() as db:
            entry = wanted(db, "SELECT * FROM shard_set WHERE id=?", (identifier(identity),))
            entry["manifest"] = json.loads(entry["manifest"])
            entry["members"] = [dict(row) for row in db.execute(
                "SELECT name, ordinal, digest, bytes, range_key FROM shard WHERE set_id=? "
                "ORDER BY ordinal", (entry["id"],))]
            return entry

    def find_shard_set(self, imprint, manifest_digest):
        with self.control.connection() as db:
            rows = db.execute("SELECT id, manifest FROM shard_set WHERE imprint=? ORDER BY id DESC",
                              (imprint,)).fetchall()
        for row in rows:
            if json.loads(row["manifest"]).get("manifest_sha256") == manifest_digest:
                return row["id"]
        return None

    def add_shard_set(self, imprint, plan, manifest, images):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO shard_set(imprint,plan,manifest) VALUES (?,?,?)",
                             (imprint, encode(plan), encode(manifest)))
            set_id = cur.lastrowid
            for ordinal, item in enumerate(manifest["shards"]):
                digest_value = item["sha256"]
                data = images[item["name"]]
                put_image(db, digest_value, data)
                db.execute("INSERT INTO shard(set_id,name,digest,bytes,ordinal,range_key) "
                           "VALUES (?,?,?,?,?,?)",
                           (set_id, item["name"], digest_value, item["bytes"], ordinal,
                            item["range_key"]))
            return set_id

    def shard(self, set_id, name):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM shard WHERE set_id=? AND name=?", (set_id, name))

    def shard_bytes(self, set_id, name):
        row = self.shard(set_id, name)
        data = self.image(row["digest"])
        require(len(data) == row["bytes"], "shard_integrity", "分片大小与登记事实不符。", shard=name)
        return data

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
                "shard_sets": [dict(r) for r in db.execute(
                    "SELECT s.id,s.imprint,s.created,json_extract(s.manifest,'$.width') AS width,"
                    "json_array_length(json_extract(s.manifest,'$.shards')) AS shards "
                    "FROM shard_set s ORDER BY s.id DESC LIMIT ?", (MAX_LIST,))],
            }
