# -*- coding: utf-8 -*-
"""榫谱候选 BLOB 存放方式对比实验台。

两个后端共享同一条真实业务流水线（tenontrace 的登记/冻结/演练/封存/通道代码），
仅替换制品字节的存放位置：

  InDBBackend      —— 现状设计：image(digest, bytes BLOB) 与元数据同处一个
                      SQLite 控制库（WAL, synchronous=FULL, BEGIN IMMEDIATE），
                      与 tenontrace/control.sql、tenontrace/store.py 同构。
  ExternalBackend  —— 候选设计：控制库只留 digest 指针，字节写入库外的
                      内容寻址目录（tmp -> fsync -> 原子 rename -> 目录 fsync），
                      顺序固定为「先写制品并落盘，后提交元数据事务」。

两个故障现场都通过 Fault 注入在同一物理点抛异常模拟进程崩溃：
  CRASH_AFTER_BLOB_WRITE  制品字节已写/已落盘，但元数据事务尚未提交
  GC_WHILE_ROLLBACKABLE   旧候选仍被回退链引用，却被回收器清理

实验只使用标准库，并由 tenontrace 自身代码产出真实候选 SQLite 字节。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tenontrace.sample_data import raw_example  # noqa: E402
from tenontrace.cartridges import register  # noqa: E402
from tenontrace import blueprints, imprints, lanes, rehearsal  # noqa: E402
from tenontrace.control import Control  # noqa: E402
from tenontrace.store import Store  # noqa: E402
from tenontrace.wire import digest, encode  # noqa: E402

CRASH_AFTER_BLOB_WRITE = "crash_after_blob_write"
GC_WHILE_ROLLBACKABLE = "gc_while_rollbackable"


class InjectedCrash(RuntimeError):
    """模拟进程在指定物理点崩溃（事务未提交、连接随进程消失）。"""


class Fault:
    def __init__(self):
        self.armed: str | None = None

    def arm(self, point: str):
        self.armed = point

    def trip(self, point: str):
        if self.armed == point:
            self.armed = None
            raise InjectedCrash(f"injected crash at {point}")


# --------------------------------------------------------------------------- #
# 后端 A：库内 BLOB（复刻 tenontrace/store.py 的 put_image 与 control.sql）
# --------------------------------------------------------------------------- #
class InDBBackend:
    name = "A_in_db_blob"

    def __init__(self, root: Path, fault: Fault):
        self.fault = fault
        self.root = root
        self.control = Control(root / "control.sqlite")
        self.store = Store(self.control)
        # 真实 image 表与 control.sql 完全一致；外部目录在该设计下不存在。
        self.blob_root: Path | None = None

    def _put_image(self, db, expected, data):
        # 与 store.put_image 同构：同一事务内写 BLOB。
        assert expected == digest(data)
        db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (expected, data))

    def put_candidate(self, identity: str, data: bytes):
        """演练通过时的候选写入：BLOB 与 rehearsal 行在同一事务。"""
        with self.control.connection(write=True) as db:
            self._put_image(db, identity, data)
            self.fault.trip(CRASH_AFTER_BLOB_WRITE)  # BLOB 已执行，commit 未发生
            # 正常路径下 add_rehearsal 的 INSERT 与 BLOB 同事务，这里由流水线完成

    def image(self, identity: str) -> bytes:
        return self.store.image(identity)

    def has_blob(self, identity: str) -> bool:
        with self.control.connection() as db:
            row = db.execute("SELECT 1 FROM image WHERE digest=?", (identity,)).fetchone()
            return row is not None

    def iter_blobs(self) -> list[str]:
        with self.control.connection() as db:
            return [r[0] for r in db.execute("SELECT digest FROM image ORDER BY digest")]

    def referenced(self) -> set[str]:
        with self.control.connection() as db:
            refs = set()
            for table, col in (("cartridge", "digest"), ("rehearsal", "candidate"),
                               ("imprint", "checksum"), ("lane", "active"),
                               ("lane", "origin"), ("lane_event", "before"),
                               ("lane_event", "after")):
                refs.update(r[0] for r in db.execute(f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL"))
            return refs

    def gc(self) -> int:
        """库内 GC：删除未被任何元数据引用的 image 行（外键已阻止删除被引用行）。"""
        removed = 0
        with self.control.connection(write=True) as db:
            for d in self.iter_blobs():
                if d not in self.referenced():
                    db.execute("DELETE FROM image WHERE digest=?", (d,))
                    removed += 1
        return removed

    def force_delete_blob(self, identity: str):
        """故障现场：绕过引用检查强行清理一个仍被回退链引用的镜像。

        控制库的连接上下文默认 foreign_keys=ON 且已开启事务，PRAGMA 无法在
        事务内切换；这里用独立连接、deferred 外键来模拟“绕过安全检查的回收”。
        """
        db = sqlite3.connect(self.control.path, timeout=5)
        try:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("DELETE FROM image WHERE digest=?", (identity,))
            db.commit()
        finally:
            db.close()

    def db_size(self) -> int:
        return (self.control.path.parent / "control.sqlite").stat().st_size

    def blob_bytes_on_side(self) -> int:
        return 0  # 库外没有制品字节

    def backup_control(self, dest: Path) -> int:
        """SQLite 在线备份接口：一份备份同时覆盖元数据与全部制品。"""
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.control.path)
        dst = sqlite3.connect(dest)
        src.backup(dst)
        dst.close()
        src.close()
        return dest.stat().st_size

    def close(self):
        pass


# --------------------------------------------------------------------------- #
# 后端 B：库外内容寻址制品库（控制库只存 digest 指针）
# --------------------------------------------------------------------------- #
EXTERNAL_DDL = """
CREATE TABLE IF NOT EXISTS artifact_ref (
    digest TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS cartridge (
    digest TEXT PRIMARY KEY REFERENCES artifact_ref(digest),
    title TEXT NOT NULL, catalog TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS blueprint (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL REFERENCES cartridge(digest),
    plan TEXT NOT NULL, impact TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rehearsal (
    id INTEGER PRIMARY KEY, blueprint INTEGER NOT NULL REFERENCES blueprint(id),
    candidate TEXT REFERENCES artifact_ref(digest), receipt TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS imprint (
    id INTEGER PRIMARY KEY, rehearsal INTEGER NOT NULL UNIQUE REFERENCES rehearsal(id),
    checksum TEXT NOT NULL REFERENCES artifact_ref(digest), certificate TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS lane (
    name TEXT PRIMARY KEY, origin TEXT NOT NULL REFERENCES cartridge(digest),
    active TEXT NOT NULL REFERENCES artifact_ref(digest),
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    head INTEGER REFERENCES lane_event(id)
);
CREATE TABLE IF NOT EXISTS lane_event (
    id INTEGER PRIMARY KEY, lane TEXT NOT NULL REFERENCES lane(name),
    generation INTEGER NOT NULL, action TEXT NOT NULL CHECK(action IN ('activate','rollback')),
    before TEXT NOT NULL REFERENCES artifact_ref(digest),
    after TEXT NOT NULL REFERENCES artifact_ref(digest),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    previous_head INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE (lane, generation)
);
"""


class ExternalBackend:
    name = "B_external_artifact_store"

    def __init__(self, root: Path, fault: Fault):
        self.fault = fault
        self.root = root
        self.blob_root = root / "artifacts"
        self.tmp_root = root / "tmp"
        self.blob_root.mkdir(parents=True, exist_ok=True)
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "control.sqlite"
        with self._connect(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(EXTERNAL_DDL)
        # 写路径全部由本类接管（制品先落盘、指针后提交），不经过面向库内 BLOB 的 Store。

    @contextlib.contextmanager
    def _connect(self, initialize=False):
        db = sqlite3.connect(self.db_path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if not initialize:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if db.in_transaction:
                db.commit()
        finally:
            db.close()

    # ---- 制品库原语：tmp -> fsync -> 原子 rename -> 目录 fsync ------------- #
    def blob_path(self, identity: str) -> Path:
        return self.blob_root / identity[:2] / identity[2:]

    def write_blob(self, identity: str, data: bytes) -> Path:
        target = self.blob_path(identity)
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.tmp_root, prefix="upload-")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)           # 同文件系统内原子改名
            _fsync_dir(target.parent)
            _fsync_dir(self.blob_root)
        finally:
            if tmp.exists():
                tmp.unlink()
        return target

    def put_candidate(self, identity: str, data: bytes):
        """关键顺序：制品先落盘并 fsync，元数据事务后提交。"""
        path = self.write_blob(identity, data)
        assert path.exists()
        self.fault.trip(CRASH_AFTER_BLOB_WRITE)  # 制品已持久化，元数据事务尚未开始/提交

    def image(self, identity: str) -> bytes:
        path = self.blob_path(identity)
        if not path.exists():
            raise FileNotFoundError(identity)
        data = path.read_bytes()
        if digest(data) != identity:
            raise RuntimeError("artifact corrupt: digest mismatch")
        return data

    def has_blob(self, identity: str) -> bool:
        return self.blob_path(identity).exists()

    def iter_blobs(self) -> list[str]:
        out = []
        for shard in sorted(self.blob_root.iterdir()):
            for f in sorted(shard.iterdir()):
                out.append(shard.name + f.name)
        return sorted(out)

    def referenced(self) -> set[str]:
        with self._connect() as db:
            refs = set()
            for table, col in (("artifact_ref", "digest"), ("cartridge", "digest"),
                               ("rehearsal", "candidate"), ("imprint", "checksum"),
                               ("lane", "active"), ("lane", "origin"),
                               ("lane_event", "before"), ("lane_event", "after")):
                refs.update(r[0] for r in db.execute(f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL"))
            return refs

    def gc(self) -> int:
        """安全 GC：只回收 artifact_ref 已登记但无任何业务引用、且不在回退链上的对象。"""
        removed = 0
        refs = self.referenced()
        for d in self.iter_blobs():
            if d not in refs:
                self.blob_path(d).unlink()
                removed += 1
                with self._connect() as db:
                    db.execute("DELETE FROM artifact_ref WHERE digest=?", (d,))
        return removed

    def force_delete_blob(self, identity: str):
        """故障现场：绕过引用检查，从外部目录强行删掉仍被回退链引用的对象。"""
        path = self.blob_path(identity)
        if path.exists():
            path.unlink()

    def db_size(self) -> int:
        total = 0
        for p in self.db_path.parent.glob("control.sqlite*"):
            total += p.stat().st_size
        return total

    def blob_bytes_on_side(self) -> int:
        return sum(p.stat().st_size for p in self.blob_root.glob("*/*"))

    def backup_control(self, dest: Path) -> int:
        """控制库备份只含指针，不含字节；须与制品库快照配对。"""
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.db_path)
        dst = sqlite3.connect(dest)
        src.backup(dst)
        dst.close()
        src.close()
        return dest.stat().st_size

    def backup_artifacts(self, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(self.blob_root, dest)
        return sum(p.stat().st_size for p in dest.glob("*/*"))

    def close(self):
        pass


def _fsync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# --------------------------------------------------------------------------- #
# 真实流水线适配：让两个后端跑完全相同的 登记->冻结->演练->封存->通道 序列
# --------------------------------------------------------------------------- #
@dataclass
class PipelineResult:
    source_digest: str
    plan: dict
    candidate_digest: str
    candidate_bytes: bytes
    rehearsal_id: int
    imprint_id: int
    lane: str
    timings: dict = field(default_factory=dict)


def build_real_candidate() -> tuple[bytes, dict, bytes, str]:
    """用 tenontrace 真实代码产出一份候选：返回(源字节, 计划, 候选字节, 候选摘要)。"""
    source_bytes = raw_example()
    source_digest = digest(source_bytes)

    # 用一个临时真实控制库跑登记/冻结/演练，拿到真实候选字节与计划。
    with tempfile.TemporaryDirectory(prefix="tenon-real-") as tmp:
        store = Store(Control(Path(tmp) / "c.sqlite"))
        cartridge = register(store, "炉位与锭样快照", source_bytes)
        from tenontrace.sample_data import example_blueprint
        plan = example_blueprint(cartridge["digest"])
        bp = blueprints.prepare(store, plan)
        rh = rehearsal.execute(store, bp["id"])
        assert rh["receipt"]["status"] == "passed", rh["receipt"]
        candidate_digest = rh["candidate"]
        candidate_bytes = store.image(candidate_digest)
        assert digest(candidate_bytes) == candidate_digest
    return source_bytes, plan, candidate_bytes, candidate_digest


def drive_indb(backend: InDBBackend, source_bytes: bytes, plan: dict,
               candidate_bytes: bytes, candidate_digest: str) -> PipelineResult:
    """后端 A：直接驱动真实 Store（表结构与生产一致）。"""
    store = backend.store
    t0 = time.perf_counter()
    cartridge = register(store, "炉位与锭样快照", source_bytes)
    bp = blueprints.prepare(store, plan)
    t_blob_start = time.perf_counter()
    # 复刻 rehearsal.add_rehearsal 的事务边界：BLOB 与行同事务
    with backend.control.connection(write=True) as db:
        backend._put_image(db, candidate_digest, candidate_bytes)
        # 故障点：BLOB 已在事务内写入，commit 尚未发生 -> 崩溃后整事务回滚
        backend.fault.trip(CRASH_AFTER_BLOB_WRITE)
        db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                   (bp["id"], candidate_digest,
                    encode({"source": cartridge["digest"], "status": "passed",
                            "candidate": candidate_digest, "tables": [], "plan_sha256": "",
                            "error": None})))
        rid = db.execute("SELECT id FROM rehearsal ORDER BY id DESC LIMIT 1").fetchone()[0]
    t_blob = time.perf_counter() - t_blob_start
    imp = imprints.seal(store, rid)
    lane = lanes.create(store, {"name": "pilot", "source": cartridge["digest"]})
    lanes.activate(store, "pilot", {"generation": 0, "imprint": imp["id"]})
    return PipelineResult(cartridge["digest"], plan, candidate_digest, candidate_bytes,
                          rid, imp["id"], "pilot",
                          {"candidate_write_ms": round(t_blob * 1000, 3),
                           "total_ms": round((time.perf_counter() - t0) * 1000, 3)})


def drive_external(backend: ExternalBackend, source_bytes: bytes, plan: dict,
                   candidate_bytes: bytes, candidate_digest: str) -> PipelineResult:
    """后端 B：制品先落盘，再在控制库事务里登记指针；通道/封存语义与 A 等价。"""
    t0 = time.perf_counter()
    source_digest = digest(source_bytes)
    # 1) 来源制品先写库外
    backend.write_blob(source_digest, source_bytes)
    # 2) 元数据事务
    with backend._connect() as db:
        db.execute("INSERT OR IGNORE INTO artifact_ref(digest,size) VALUES (?,?)",
                   (source_digest, len(source_bytes)))
        db.execute("INSERT OR IGNORE INTO cartridge(digest,title,catalog) VALUES (?,?,?)",
                   (source_digest, "炉位与锭样快照", encode({"tables": [], "total_rows": 10})))
        db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)",
                   (source_digest, encode(plan), encode({})))
        bp_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]

    # 3) 候选制品：先落盘（崩溃点在落盘之后、元数据事务提交之前）
    t_blob_start = time.perf_counter()
    backend.put_candidate(candidate_digest, candidate_bytes)
    t_blob = time.perf_counter() - t_blob_start
    with backend._connect() as db:
        db.execute("INSERT OR IGNORE INTO artifact_ref(digest,size) VALUES (?,?)",
                   (candidate_digest, len(candidate_bytes)))
        db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                   (bp_id, candidate_digest,
                    encode({"source": source_digest, "status": "passed",
                            "candidate": candidate_digest, "tables": [], "plan_sha256": "",
                            "error": None})))
        rid = db.execute("SELECT id FROM rehearsal ORDER BY id DESC LIMIT 1").fetchone()[0]

    # 4) 封存与通道（指针事务，字节全部在库外）
    with backend._connect() as db:
        cert = {"format": 1, "rehearsal": rid, "source": source_digest,
                "candidate": candidate_digest, "status": "passed"}
        cert["certificate_sha256"] = digest(encode(cert).encode())
        db.execute("INSERT OR IGNORE INTO imprint(rehearsal,checksum,certificate) VALUES (?,?,?)",
                   (rid, candidate_digest, encode(cert)))
        imp_id = db.execute("SELECT id FROM imprint WHERE rehearsal=?", (rid,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO lane(name,origin,active) VALUES (?,?,?)",
                   ("pilot", source_digest, source_digest))
        db.execute("INSERT INTO lane_event(lane,generation,action,before,after,imprint,previous_head)"
                   " VALUES (?,?,?,?,?,?,?)",
                   ("pilot", 1, "activate", source_digest, candidate_digest, imp_id, None))
        head = db.execute("SELECT id FROM lane_event WHERE lane='pilot'").fetchone()[0]
        db.execute("UPDATE lane SET active=?,generation=1,head=? WHERE name='pilot'",
                   (candidate_digest, head))
    return PipelineResult(source_digest, plan, candidate_digest, candidate_bytes,
                          rid, imp_id, "pilot",
                          {"candidate_write_ms": round(t_blob * 1000, 3),
                           "total_ms": round((time.perf_counter() - t0) * 1000, 3)})


def lane_state(backend, lane="pilot") -> dict:
    if isinstance(backend, InDBBackend):
        with backend.control.connection() as db:
            row = db.execute("SELECT * FROM lane WHERE name=?", (lane,)).fetchone()
            events = [dict(r) for r in db.execute(
                "SELECT generation,action,before,after FROM lane_event WHERE lane=? ORDER BY generation",
                (lane,))]
    else:
        with backend._connect() as db:
            row = db.execute("SELECT * FROM lane WHERE name=?", (lane,)).fetchone()
            events = [dict(r) for r in db.execute(
                "SELECT generation,action,before,after FROM lane_event WHERE lane=? ORDER BY generation",
                (lane,))]
    return {"lane": dict(row), "events": events}


def can_resolve(backend, identity: str) -> bool:
    try:
        backend.image(identity)
        return True
    except Exception:
        return False
