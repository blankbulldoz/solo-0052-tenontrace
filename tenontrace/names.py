import re

from .errors import require

IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,39}")


def name(value):
    require(isinstance(value, str) and IDENTIFIER.fullmatch(value) and not value.startswith("sqlite_"),
            "identifier", "名称须为小写 ASCII 标识符，最多 40 字符。")
    return value


def quote(value):
    return '"' + value.replace('"', '""') + '"'


def label(value):
    require(isinstance(value, str) and 0 < len(value.strip()) <= 80,
            "label", "名称不能为空且长度至多 80 字符。")
    value = value.strip()
    require(all(ord(char) >= 32 and ord(char) != 127 for char in value), "label", "名称包含控制字符。")
    return value
