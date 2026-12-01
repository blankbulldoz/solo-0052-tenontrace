import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .errors import DomainError

MIGRATIONS = (
    # (table, DDL used to (re)build it when a pre-approval control database is opened)
    ("lane_event", """
        CREATE TABLE lane_event_new (
            id INTEGER PRIMARY KEY,
            lane TEXT NOT NULL REFERENCES lane(name),
            generation INTEGER NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('activate','rollback','approval_commit')),
            before TEXT NOT NULL REFERENCES image(digest),
            after TEXT NOT NULL REFERENCES image(digest),
            imprint INTEGER NOT NULL REFERENCES imprint(id),
            approval INTEGER REFERENCES lane_approval(id),
            previous_head INTEGER REFERENCES lane_event(id),
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (lane, generation)
        )
    """),
)


class Control:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection(initialize=True) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_suffix(".sql").read_text())
            self.migrate(db)

    def migrate(self, db):
        columns = {row[1] for row in db.execute("PRAGMA table_info(lane_event)")}
        if columns and "approval" not in columns:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute(MIGRATIONS[0][1])
            db.execute(
                "INSERT INTO lane_event_new(id,lane,generation,action,before,after,imprint,previous_head,created) "
                "SELECT id,lane,generation,action,before,after,imprint,previous_head,created FROM lane_event"
            )
            db.execute("DROP TABLE lane_event")
            db.execute("ALTER TABLE lane_event_new RENAME TO lane_event")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA foreign_key_check")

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
            db.rollback()
            if getattr(exc, "sqlite_errorcode", None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise DomainError("control_busy", "控制库繁忙，请重新载入当前状态后再试。", status=503) from exc
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
