import math
import re

from .bounds import COLUMNS, MAX_INTEGER, MIN_INTEGER
from .errors import DomainError, require
from .names import name
from .shapes import choice, object_fields, unique_names
from .wire import row_key, scalar

KINDS = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes, "ANY": object}
CASTS = {"keep", "integer_text", "text_integer", "integer_real"}
CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


def mapping_for(value, source_columns):
    require(isinstance(value, dict), "projection", "每个目标列需要一个投影对象。")
    if "literal" in value:
        object_fields(value, ("literal",))
        require(type(value["literal"]) in {type(None), str, int, float}, "literal", "字面值仅支持字符串、数值和空值。")
        scalar(value["literal"])
        return value
    if "surrogate" in value:
        object_fields(value, ("surrogate",), ("columns",))
        rule = {"surrogate": name(value["surrogate"])}
        if "columns" in value:
            columns = unique_names(value["columns"], 1, COLUMNS)
            missing = [column for column in columns if column not in source_columns]
            if missing:
                raise DomainError("source_column", "投影引用不存在的源列。", details={"column": missing[0]})
            rule["columns"] = columns
        return rule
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


def surrogate_value(rule, values, surrogates):
    require(surrogates is not None, "surrogate_registry", "代理键映射未随演练载入。")
    tuple_values = [values[column] for column in rule["columns"]]
    if any(value is None for value in tuple_values):
        return None
    canonical = row_key(tuple_values)
    found = surrogates.get(rule["surrogate"], {}).get(canonical)
    require(found is not None, "surrogate_orphan", "来源行在代理键映射中找不到被引用的编号。",
            namespace=rule["surrogate"])
    return found


def projected(field, values, key=False, surrogates=None):
    rule = field["from"]
    if "literal" in rule:
        value = rule["literal"]
    elif "surrogate" in rule:
        value = surrogate_value(rule, values, surrogates)
    else:
        value = converted(values[rule["column"]], rule["cast"])
    scalar(value)
    if value is None:
        require(not field["required"] and not key, "required", "目标必填列收到空值。")
    else:
        kind = field["kind"]
        require(kind == "ANY" or type(value) is KINDS[kind], "storage_class", "实际值与目标存储类型不匹配。", kind=kind)
    return value
