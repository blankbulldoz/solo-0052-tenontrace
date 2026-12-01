import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .control_schema import SCHEMA, check, declare_current, status, upgrade
from .errors import DomainError


class Control:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._script = Path(__file__).with_suffix(".sql").read_text()
        with self.connection(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(self._script)
        version, state = check(self)
        if state == "current":
            with self.connection(write=True) as db:
                declare_current(db)
            info = status(self)
            self.schema = {"from": version, "to": SCHEMA, "state": info["state"],
                           "repairs": info["repairs"], "ledger": info["ledger"]}
        elif state in {"upgradeable", "resume"}:
            self.schema = upgrade(self)
        else:
            raise DomainError(
                "schema_unrecognized", "控制库的关系模式不在本程序可识别的版本内，请核对升级记录后再启动。",
                status=503, details={"version": version, "state": state, "schema": SCHEMA})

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
