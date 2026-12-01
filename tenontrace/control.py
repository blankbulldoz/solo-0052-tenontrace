import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .errors import DomainError


class Control:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_suffix(".sql").read_text())
            columns = {row[1] for row in db.execute("PRAGMA table_info(rehearsal)")}
            if "state" not in columns:
                db.execute("ALTER TABLE rehearsal ADD COLUMN state TEXT NOT NULL DEFAULT 'done' "
                           "CHECK(state IN ('queued','running','done','cancelled','interrupted'))")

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
