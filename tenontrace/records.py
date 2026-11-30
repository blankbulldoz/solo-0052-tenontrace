import re

from .errors import DomainError, require
from .wire import decode

JSON_COLUMNS = {"catalog", "plan", "impact", "receipt", "certificate", "split_receipt", "split_certificate"}


def identifier(value):
    require(type(value) is int and 0 < value < 1 << 63, "record_id", "编号须为有效的正整数。")
    return value


def checksum(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "checksum", "需要 SHA-256 摘要。")
    return value


def record(row):
    return {key: decode(row[key]) if key in JSON_COLUMNS else row[key] for key in row.keys()}


def wanted(db, query, values):
    row = db.execute(query, values).fetchone()
    if row is None:
        raise DomainError("not_found", "记录不存在。", status=404)
    return record(row)
