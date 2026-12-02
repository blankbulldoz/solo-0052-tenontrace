"""Shared helpers and fixed time points for the TenonTrace per-lane recovery drill.

All paths are anchored to this package directory so the drill is relocatable.
The scenario clock is the drill's declared timeline (Asia/Shanghai, +08:00);
real wall-clock time is only used for run logs and file/ledger generation.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DRILL_DIR = Path(__file__).resolve().parent
REPO_ROOT = DRILL_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# --- The two lanes of the story -------------------------------------------------
LANE_RECOVER = "cast_night"  # 指定通道：夜班切到后来决定撤销的候选，本次恢复对象
LANE_KEEP = "cast_day"       # 另一通道：在当前库持续交付，必须原样保住并保留回退能力

# --- Explicit scenario time points (Asia/Shanghai) ------------------------------
T_SHARED_IMAGE = "2026-11-28T08:00:00+08:00"   # 两条通道共用镜像登记
T_BRANCH = "2026-11-29T09:30:00+08:00"         # 当前库从此更早快照开分支
T_RECOVERY_POINT = "2026-12-01T02:40:00+08:00"  # 恢复点副本（夜班切换之后、撤销决定之前）
T_CURRENT = "2026-12-02T04:30:00+08:00"         # 当前工位副本（演习接收之前）

TAG_BRANCH = "20261129T0930"
TAG_R = "20261201T0240"
TAG_C = "20261202T0430"

COPY_BRANCH = DRILL_DIR / "copies" / f"branch-base-{TAG_BRANCH}.sqlite"
COPY_R = DRILL_DIR / "copies" / f"recovery-point-{TAG_R}.sqlite"
COPY_C = DRILL_DIR / "copies" / f"current-{TAG_C}.sqlite"
SCENARIO_JSON = DRILL_DIR / "copies" / "scenario.json"

BUILD_DIR = DRILL_DIR / "runtime" / "build"
WORKSTATION_DB = DRILL_DIR / "workstation" / "control.sqlite"

MAP_JSON = DRILL_DIR / "received" / "numbering-map.json"
REPORT_JSON = DRILL_DIR / "received" / "reception-report.json"
BACKUP_DIR = DRILL_DIR / "received" / "backup"

DEPLOY_DIR = DRILL_DIR / "acceptance" / "deploy"
DEPLOY_DB = DEPLOY_DIR / "control.sqlite"
DOWNLOAD_DIR = DRILL_DIR / "acceptance" / "downloads"
EVIDENCE_JSON = DRILL_DIR / "acceptance" / "evidence.json"
ACCEPTANCE_MD = DRILL_DIR / "acceptance" / "ACCEPTANCE_REPORT.md"
SERVER_LOG = DRILL_DIR / "acceptance" / "server.log"


# --- encoding / hashing ----------------------------------------------------------
def canonical_encode(value) -> str:
    """Same canonical JSON encoding as tenontrace.wire.encode."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path | str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def utc_sqlite_stamp(iso_with_offset: str) -> str:
    """Convert an ISO-8601 timestamp with offset to SQLite CURRENT_TIMESTAMP form (UTC)."""
    dt = datetime.fromisoformat(iso_with_offset).astimezone()  # local then to UTC below
    from datetime import timezone
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def epoch_seconds(iso_with_offset: str) -> float:
    return datetime.fromisoformat(iso_with_offset).timestamp()


def write_json(path: Path | str, obj) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_json(path: Path | str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --- sqlite helpers --------------------------------------------------------------
def connect_ro(path: Path | str) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def connect_rw(path: Path | str) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def backup_database(src: Path | str, dst: Path | str, *, journal_mode: str = "DELETE") -> Path:
    """Consistent online copy via the SQLite backup API (also drains WAL).

    The destination is normalized to a single-file rollback-journal database so
    published time-point copies are self-contained; the workbench flips its own
    state back to WAL on startup.
    """
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(dst) + suffix)
        if p.exists():
            p.unlink()
    source = sqlite3.connect(str(src), timeout=30)
    target = sqlite3.connect(str(dst), timeout=30)
    try:
        source.backup(target)
        if journal_mode:
            row = target.execute(f"PRAGMA journal_mode={journal_mode}").fetchone()
            if row and str(row[0]).lower() != journal_mode.lower():
                raise RuntimeError(f"cannot normalize {dst} to journal_mode={journal_mode}: {row[0]}")
    finally:
        target.close()
        source.close()
    for suffix in ("-wal", "-shm", "-journal"):
        p = Path(str(dst) + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    return dst


def image_blob(db_path: Path | str, digest: str) -> bytes:
    db = connect_ro(db_path)
    try:
        row = db.execute("SELECT bytes FROM image WHERE digest=?", (digest,)).fetchone()
        if row is None:
            raise KeyError(f"image {digest} not found in {db_path}")
        return bytes(row["bytes"])
    finally:
        db.close()


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


# --- HTTP helper for the real workbench -----------------------------------------
def http_request(base: str, path: str, data=None, *, raw: bool = False,
                 expected: int | None = None, timeout: float = 30):
    headers: dict[str, str] = {}
    body = None
    if isinstance(data, (dict, list)):
        body = canonical_encode(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif isinstance(data, (bytes, bytearray)):
        body = bytes(data)
        headers["Content-Type"] = "application/vnd.sqlite3"
    request = Request(base.rstrip("/") + path, data=body, headers=headers,
                      method="POST" if data is not None else "GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
            status = response.status
            meta = {"content_type": response.headers.get("Content-Type", ""),
                    "etag": response.headers.get("ETag")}
    except HTTPError as exc:
        payload = exc.read()
        status = exc.code
        meta = {"content_type": exc.headers.get("Content-Type", ""),
                "etag": exc.headers.get("ETag")}
    if expected is not None and status != expected:
        raise AssertionError(
            f"HTTP {path}: expected status {expected}, got {status}: {payload[:1200]!r}")
    if raw:
        return status, payload, meta
    return status, json.loads(payload.decode("utf-8")), meta


def wait_ready(base: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    last = "no attempt"
    while time.time() < deadline:
        try:
            status, _body, _meta = http_request(base, "/api/workspace", timeout=3)
            if status == 200:
                return True
            last = f"status {status}"
        except Exception as exc:  # server still starting
            last = repr(exc)
        time.sleep(0.4)
    raise RuntimeError(f"workbench at {base} did not become ready: {last}")


@contextmanager
def serve_workbench(state_path: Path | str):
    """In-process real TenonTrace HTTP server (used by the scenario builder)."""
    from examples.walkthrough import workbench  # namespace package on REPO_ROOT
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with workbench(state_path) as base:
        wait_ready(base)
        yield base
