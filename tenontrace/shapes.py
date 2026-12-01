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


def generation(value):
    require(type(value) is int and 0 <= value < (1 << 63) - 1, "generation", "代数须为有效的非负整数。")
    return value


def window_depth(value):
    require(type(value) is int and 1 <= value <= 100, "window_depth", "跨代恢复窗口须为 1 到 100 之间的整数。")
    return value


def target_generation(value):
    require(type(value) is int and 0 < value < (1 << 63) - 1, "target_generation", "目标代数须为有效的正整数。")
    return value
