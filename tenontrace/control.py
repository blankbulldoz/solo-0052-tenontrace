import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .errors import DomainError

# The control database schema version.  It tracks the relational shape only;
# the JSON documents inside carry their own explicit ``format`` marker and are
# never rewritten by opening the control database.
CONTROL_VERSION = 2


def settle(db):
    """Record the control schema version without touching any stored document."""
    found = db.execute("PRAGMA user_version").fetchone()[0]
    if found > CONTROL_VERSION:
        raise RuntimeError(
            f"控制库记录的控制结构版本为 {found}，高于当前工作台支持的版本 {CONTROL_VERSION}。"
            "请使用更新版本打开，或先从备份恢复一份控制库；当前版本不会降级写入。"
        )
    if found != CONTROL_VERSION:
        db.execute(f"PRAGMA user_version={CONTROL_VERSION}")
    return found


class Control:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.recorded_version = None
        with self.connection(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_suffix(".sql").read_text())
            self.recorded_version = settle(db)

    @contextmanager
    def connection(self, *, write=False, initialize=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if not initialize:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            if db.in_transaction:
                db.commit()
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise DomainError("control_busy", "控制库繁忙，请重新载入当前状态后再试。", status=503) from exc
            raise
        finally:
            db.close()
