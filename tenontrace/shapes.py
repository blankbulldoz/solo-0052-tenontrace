from .errors import require
from .names import name


def object_fields(obj, required, optional=()):
    require(isinstance(obj, dict), "object", "字段必须为 JSON 对象。")
    missing = set(required) - obj.keys()
    unknown = obj.keys() - set(required) - set(optional)
    require(not missing and not unknown, "fields", "字段缺失或未识别。", missing=sorted(missing), unknown=sorted(unknown))
    return obj


def array(value, low, high):
    require(isinstance(value, list) and low <= len(value) <= high, "array", "清单长度超出允许范围。",
            minimum=low, maximum=high)
    return value


def unique_names(values, low, high):
    normalized = [name(value) for value in array(values, low, high)]
    require(len(set(normalized)) == len(normalized), "duplicate", "名称不能重复。")
    return normalized


def choice(value, options):
    require(isinstance(value, str) and value in options, "choice", "该值超出支持范围。", choices=sorted(options))
    return value


def boolean(value):
    require(type(value) is bool, "boolean", "此字段需要布尔值。")
    return value


def note(value, code="note", limit=240):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit,
            code, "说明不能为空且长度超出允许范围。", maximum=limit)
    value = value.strip()
    require(all(ord(char) >= 32 and ord(char) != 127 for char in value), code, "说明包含控制字符。")
    return value


def generation(value):
    require(type(value) is int and 0 <= value < (1 << 63) - 1, "generation", "代数须为有效的非负整数。")
    return value
