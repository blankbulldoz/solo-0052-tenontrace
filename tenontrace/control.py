import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .errors import DomainError


class Control:
    """控制库连接工厂，只提供两种事务入口，不决定事务里做什么。

    调用点按自己的事务归属二选一，从代码上即可读出边界：
    - read()  只读快照事务：纯查询，结果在事务内自洽。
    - write() 写事务（BEGIN IMMEDIATE）：进入即占写锁并排队并发写者，
      “读取当前状态 → 校验 → 写入” 必须整体放进同一个 write()。
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_suffix(".sql").read_text())

    @contextmanager
    def read(self):
        with self._connection() as db:
            yield db

    @contextmanager
    def write(self):
        with self._connection(write=True) as db:
            yield db

    @contextmanager
    def _connection(self, *, write=False, initialize=False):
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
