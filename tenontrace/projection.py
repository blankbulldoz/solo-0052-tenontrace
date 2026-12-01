import math
import re

from .bounds import MAX_INTEGER, MIN_INTEGER
from .errors import require
from .names import name
from .shapes import choice, object_fields
from .wire import scalar

KINDS = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes, "ANY": object}
CASTS = {"keep", "integer_text", "text_integer", "integer_real", "text_milli"}
MODES = {"exact", "round", "block"}
CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")
DECIMAL_TEXT = re.compile(r"-?[0-9]+(\.[0-9]+)?")


def mapping_for(value, source_columns):
    require(isinstance(value, dict), "projection", "每个目标列需要一个投影对象。")
    if "literal" in value:
        object_fields(value, ("literal",))
        require(type(value["literal"]) in {type(None), str, int, float}, "literal", "字面值仅支持字符串、数值和空值。")
        scalar(value["literal"])
        return value
    object_fields(value, ("column",), ("cast", "mode"))
    column = name(value["column"])
    require(column in source_columns, "source_column", "投影引用不存在的源列。", column=column)
    cast = choice(value.get("cast", "keep"), CASTS)
    if cast == "text_milli":
        require("mode" in value, "cast_mode", "千分转换需要明确的 mode：exact、round 或 block。")
        return {"column": column, "cast": cast, "mode": choice(value["mode"], MODES)}
    require("mode" not in value, "cast_mode", "只有千分转换接受 mode 字段。")
    return {"column": column, "cast": cast}


def milli_from_text(value, mode):
    require(type(value) is str and DECIMAL_TEXT.fullmatch(value), "cast_decimal", "文本不是十进制数写法。")
    require(mode != "block", "cast_decimal_blocked", "该列的千分转换被精度合同阻塞。")
    negative = value.startswith("-")
    whole, _, fraction = (value[1:] if negative else value).partition(".")
    milli = int(whole) * 1000
    exact = True
    if len(fraction) <= 3:
        milli += int(fraction.ljust(3, "0"))
    else:
        milli += int(fraction[:3])
        dropped = fraction[3:]
        exact = not dropped.strip("0")
        if not exact and mode == "round" and 2 * int(dropped) >= 10 ** len(dropped):
            milli += 1
    require(exact or mode == "round", "cast_decimal_exact", "十进制文本无法精确存入千分单位。")
    if negative:
        milli = -milli
    require(MIN_INTEGER <= milli <= MAX_INTEGER, "cast_range", "转换结果超出整数范围。")
    return milli


def converted(value, rule):
    cast = rule["cast"]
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
    if cast == "text_milli":
        return milli_from_text(value, rule["mode"])
    require(type(value) is int, "cast_real", "整数转实数需要实际整数。")
    real = float(value)
    require(math.isfinite(real) and int(real) == value, "cast_precision", "整数无法以实数无损表示。")
    return real


def projected(field, values, key=False):
    rule = field["from"]
    value = rule["literal"] if "literal" in rule else converted(values[rule["column"]], rule)
    scalar(value)
    if value is None:
        require(not field["required"] and not key, "required", "目标必填列收到空值。")
    else:
        kind = field["kind"]
        require(kind == "ANY" or type(value) is KINDS[kind], "storage_class", "实际值与目标存储类型不匹配。", kind=kind)
    return value
