import base64
import hashlib
import json
import math

from .bounds import MAX_INTEGER, MIN_INTEGER, VALUE_BYTES
from .errors import require


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def pretty(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def decode(value):
    return json.loads(value)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def scalar(value):
    if value is None:
        return ["null", None]
    if type(value) is int:
        require(MIN_INTEGER <= value <= MAX_INTEGER, "integer_range", "整数超出 SQLite 范围。")
        return ["integer", str(value)]
    if type(value) is float:
        require(math.isfinite(value), "finite_real", "仅支持有限实数。")
        return ["real", (0.0 if value == 0 else value).hex()]
    if type(value) is str:
        require(len(value.encode()) <= VALUE_BYTES, "value_size", "文本字段超出大小上限。")
        return ["text", value]
    require(type(value) is bytes, "scalar", "不支持该字段值。")
    require(len(value) <= VALUE_BYTES, "value_size", "二进制字段超出大小上限。")
    return ["blob", base64.b64encode(value).decode("ascii")]


def row_key(row):
    return encode([scalar(value) for value in row])


def decode_scalar(item):
    """Rebuild a native value from the portable [kind, value] wire form."""
    require(isinstance(item, list) and len(item) == 2, "scalar", "需要 [类型, 值] 形式的字段。")
    kind, value = item
    if kind == "null":
        require(value is None, "scalar", "空值字段的取值须为空。")
        return None
    if kind == "integer":
        require(type(value) is str, "scalar", "整数字段需要文本编码。")
        return int(value)
    if kind == "real":
        require(type(value) is str, "scalar", "实数字段需要十六进制文本编码。")
        return float.fromhex(value)
    if kind == "text":
        require(type(value) is str, "scalar", "文本字段需要字符串值。")
        return value
    require(kind == "blob", "scalar", "不支持该字段类型。")
    require(type(value) is str, "scalar", "二进制字段需要 base64 文本。")
    return base64.b64decode(value, validate=True)
