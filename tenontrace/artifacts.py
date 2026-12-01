"""制品登记处：image、cartridge、blueprint、rehearsal、imprint 五张表。

这五张表只增不改（没有任何 UPDATE/DELETE 路径），已登记的事实永久
有效，因此事务归属规则是：

- 每个读方法自成一个只读快照事务；读出的事实在之后任何时刻都可使用，
  不需要与后续写入共享事务。
- 每个写方法自成一个写事务，“写入 + 回读”在同一事务内完成：既保证
  返回行与刚写入的一致，也让并发重复登记经 INSERT OR IGNORE 幂等汇合。
- 调用方无需、也不应把多个制品方法包进同一事务；跨方法编排（如封存、
  通道命令）在用例层按顺序调用即可。

模块级函数 put_image 以 db 为第一参数，只能在调用方已持有的写事务内
调用，自身不决定事务边界。
"""
from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .records import checksum, identifier, record, wanted
from .wire import digest, encode


def put_image(db, identity, data):
    """登记镜像字节；须在调用方持有的写事务内调用。"""
    require(len(data) <= IMAGE_BYTES and identity == digest(data), "image_identity", "镜像大小或摘要与登记事实不符。")
    db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (identity, data))


def artifact_lists(db):
    """工作台总览的制品清单；须在调用方持有的只读事务内调用。"""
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
    }


class Artifacts:
    """制品表的唯一读写入口；每个公开方法即一个完整事务。"""

    def __init__(self, control):
        self.control = control

    def image(self, identity):
        with self.control.read() as db:
            result = wanted(db, "SELECT bytes FROM image WHERE digest=?", (checksum(identity),))["bytes"]
        if digest(result) != identity:
            raise DomainError("image_integrity", "控制库中的制品摘要不匹配。", status=409)
        return result

    def maybe_cartridge(self, identity):
        with self.control.read() as db:
            row = db.execute("SELECT * FROM cartridge WHERE digest=?", (checksum(identity),)).fetchone()
        return None if row is None else record(row)

    def cartridge(self, identity):
        with self.control.read() as db:
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (checksum(identity),))

    def add_cartridge(self, identity, title, data, catalog):
        with self.control.write() as db:
            put_image(db, identity, data)
            db.execute("INSERT OR IGNORE INTO cartridge(digest,title,catalog) VALUES (?,?,?)", (identity, title, encode(catalog)))
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (identity,))

    def blueprint(self, identity):
        with self.control.read() as db:
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (identifier(identity),))

    def add_blueprint(self, plan, impact):
        with self.control.write() as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)", (plan["source"], encode(plan), encode(impact)))
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (cur.lastrowid,))

    def rehearsal(self, identity):
        with self.control.read() as db:
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))

    def add_rehearsal(self, blueprint, receipt, data):
        with self.control.write() as db:
            candidate = receipt["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            cur = db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                             (blueprint, candidate, encode(receipt)))
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (cur.lastrowid,))

    def imprint(self, identity):
        with self.control.read() as db:
            return wanted(db, "SELECT * FROM imprint WHERE id=?", (identifier(identity),))

    def add_imprint(self, rehearsal, candidate, certificate):
        # INSERT OR IGNORE 与回读同事务：重复封存同一演练时幂等汇合到既有凭证。
        with self.control.write() as db:
            db.execute("INSERT OR IGNORE INTO imprint(rehearsal,checksum,certificate) VALUES (?,?,?)",
                       (rehearsal, candidate, encode(certificate)))
            return wanted(db, "SELECT * FROM imprint WHERE rehearsal=?", (rehearsal,))
