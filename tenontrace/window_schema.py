"""兼容窗口工作镜像的账本结构与连接。

工作镜像在已批准投影目标表之外，额外携带窗口账本：
``window_row_state`` 记录每行的双方写法、代数与墓碑；
``window_ledger`` 保存逐次提交的可重放事实；
``window_quarantine`` 收留无法对译的值；
两个视图同时给出整数重量与文本重量，供两套程序读同一关系。
"""
import sqlite3
from contextlib import contextmanager

from .engine import check_engine, validate_header
from .names import quote

STATE_TABLE = "window_row_state"
LEDGER_TABLE = "window_ledger"
QUARANTINE_TABLE = "window_quarantine"
BOOKKEEPING = (STATE_TABLE, LEDGER_TABLE, QUARANTINE_TABLE)

_BOOKKEEPING_DDL = f'''
CREATE TABLE {STATE_TABLE} (
    target_table TEXT NOT NULL,
    row_key TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('alive','tombstone')),
    legacy_mass TEXT,
    new_mass INTEGER,
    last_side TEXT NOT NULL CHECK(last_side IN ('legacy','new')),
    sequence INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    PRIMARY KEY (target_table, row_key)
) WITHOUT ROWID;
CREATE TABLE {LEDGER_TABLE} (
    sequence INTEGER PRIMARY KEY,
    generation INTEGER NOT NULL,
    side TEXT NOT NULL CHECK(side IN ('legacy','new')),
    action TEXT NOT NULL CHECK(action IN ('upsert','delete')),
    target_table TEXT NOT NULL,
    row_key TEXT NOT NULL,
    detail TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE {QUARANTINE_TABLE} (
    sequence INTEGER PRIMARY KEY,
    side TEXT NOT NULL CHECK(side IN ('legacy','new')),
    target_table TEXT NOT NULL,
    reason TEXT NOT NULL,
    payload TEXT NOT NULL
) WITHOUT ROWID;
'''


def crosswalk_views(table, pair):
    """同一重量列的两种读视图：新程序读整数，旧程序读文本。"""
    quoted = quote(table)
    if pair is None or pair["table"] != table:
        return f"CREATE VIEW {quote(table + '_new_view')} AS SELECT * FROM {quoted};\n"
    canonical, legacy = pair["canonical"], pair["legacy"]
    return f'''
CREATE VIEW {quote(table + "_new_view")} AS SELECT * FROM {quoted};
CREATE VIEW {quote(table + "_legacy_view")} AS
SELECT *, CAST({quote(canonical)} AS TEXT) AS {quote(legacy)} FROM {quoted};
'''


def install_bookkeeping(db):
    db.executescript(_BOOKKEEPING_DDL)


@contextmanager
def window_connection(data=None):
    """可写的内存镜像连接；打开时从字节载入并复制为可写副本。"""
    check_engine()
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if hasattr(db, "enable_load_extension"):
            db.enable_load_extension(False)
        db.execute("PRAGMA foreign_keys=ON")
        if data is not None:
            validate_header(data)
            loader = sqlite3.connect(":memory:", isolation_level=None)
            try:
                loader.deserialize(data)
                loader.backup(db)
            finally:
                loader.close()
        yield db
    finally:
        db.close()
