import math
import re

from .bounds import MAX_INTEGER, MIN_INTEGER
from .ddl import parse_generated
from .errors import require
from .names import name
from .shapes import boolean, choice, object_fields
from .wire import scalar

KINDS = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes, "ANY": object}
CASTS = {"keep", "integer_text", "text_integer", "integer_real"}
CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


def mapping_for(value, source_columns):
    """目标列取值规则：``column``（可带 cast）、``literal`` 或 ``generated``。

    ``generated`` 不来自来源，由 SQLite 在建好的目标表里求值，用于表达只在
    某个运行时语义下成立的派生列；这类列不参与 INSERT。
    """
    require(isinstance(value, dict), "projection", "每个目标列需要一个投影对象。")
    if "generated" in value:
        object_fields(value, ("generated",), ("stored",))
        stored = boolean(value.get("stored", True))
        return {"generated": parse_generated(value["generated"]), "stored": stored}
    if "literal" in value:
        object_fields(value, ("literal",))
        require(type(value["literal"]) in {type(None), str, int, float}, "literal", "字面值仅支持字符串、数值和空值。")
        scalar(value["literal"])
        return value
    object_fields(value, ("column",), ("cast",))
    column = name(value["column"])
    require(column in source_columns, "source_column", "投影引用不存在的源列。", column=column)
    return {"column": column, "cast": choice(value.get("cast", "keep"), CASTS)}


def converted(value, cast):
    if value is None or cast == "keep":
        return value
    if cast == "integer_text":
        require(type(value) is int, "cast_integer", "整数转文本需要实际整数。")
        return str(value)
    if cast == "text_integer":
        require(type(value) is str and CANONICAL_INTEGER.fullmatch(value), "cast_text", "文本不是规范十进制整数。")
        number = int(value)
        require(MIN_INTEGER <= number <= MAX_INTEGER, "cast_range", "转换结果超出整数范围。")
        return number
    require(type(value) is int, "cast_real", "整数转实数需要实际整数。")
    real = float(value)
    require(math.isfinite(real) and int(real) == value, "cast_precision", "整数无法以实数无损表示。")
    return real


def generated(field):
    return "generated" in field["from"]


def projected(field, values, key=False):
    rule = field["from"]
    require("generated" not in rule, "target_generated", "生成列由 SQLite 求值，不参与逐行投影。",
            column=field["name"])
    value = rule["literal"] if "literal" in rule else converted(values[rule["column"]], rule["cast"])
    scalar(value)
    if value is None:
        require(not field["required"] and not key, "required", "目标必填列收到空值。")
    else:
        kind = field["kind"]
        require(kind == "ANY" or type(value) is KINDS[kind], "storage_class", "实际值与目标存储类型不匹配。", kind=kind)
    return value
