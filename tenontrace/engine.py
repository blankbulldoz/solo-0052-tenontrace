import sqlite3
from contextlib import contextmanager

from .bounds import IMAGE_BYTES, SQL_STEPS
from .errors import DomainError, require


def check_engine():
    if sqlite3.sqlite_version_info < (3, 37) or not hasattr(sqlite3.Connection, "deserialize"):
        raise RuntimeError("需要支持序列化的 SQLite 3.37+ 与 Python 3.11+。")


@contextmanager
def image_connection(data=None, *, page_size=None):
    check_engine()
    db = sqlite3.connect(":memory:", isolation_level=None)
    remaining = SQL_STEPS

    def meter():
        nonlocal remaining
        remaining -= 1000
        return int(remaining <= 0)

    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if hasattr(db, "enable_load_extension"):
            db.enable_load_extension(False)
        db.set_progress_handler(meter, 1000)
        if data is not None:
            validate_header(data)
            db.deserialize(data)
            db.execute("PRAGMA query_only=ON")
        else:
            db.execute(f"PRAGMA max_page_count={IMAGE_BYTES // 4096}")
            if page_size is not None:
                db.execute(f"PRAGMA page_size={int(page_size)}")
        yield db
    except sqlite3.DatabaseError as exc:
        text = str(exc)
        code = "sqlite_budget" if remaining <= 0 else "sqlite_image"
        raise DomainError(code, "SQLite 文件或候选无法完成当前操作。", details={"sqlite": text}) from exc
    finally:
        db.close()


def validate_header(data):
    require(100 <= len(data) <= IMAGE_BYTES and data[:16] == b"SQLite format 3\x00",
            "sqlite_header", "需要大小受限的独立 SQLite 数据库文件。")
    require(data[18:20] == b"\x01\x01", "sqlite_journal", "请先导出为独立的回滚日志格式快照。")
    page_size = int.from_bytes(data[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    require(512 <= page_size <= 65536 and page_size & (page_size - 1) == 0 and len(data) % page_size == 0,
            "sqlite_pages", "文件页尺寸与快照大小不匹配。")
