from .bounds import RULES
from .errors import require
from .names import name
from .shapes import array, object_fields
from .wire import scalar


def rule_for(raw, available):
    require(isinstance(raw, dict), "drop_rule", "放弃子行的规则须为 JSON 对象。")
    column = name(raw.get("column"))
    require(column in available, "source_column", "放弃规则引用不存在的源列。", column=column)
    if "null" in raw:
        object_fields(raw, ("column", "null"))
        require(type(raw["null"]) is bool, "boolean", "此字段需要布尔值。")
        return {"column": column, "null": raw["null"]}
    object_fields(raw, ("column", "equals"))
    value = raw["equals"]
    require(type(value) in {str, int, float}, "literal", "匹配值仅支持字符串与数值。")
    scalar(value)
    return {"column": column, "equals": value}


def rules_for(raw, available):
    return [rule_for(item, available) for item in array(raw, 0, RULES)]


def matched(rule, values):
    value = values[rule["column"]]
    if "null" in rule:
        return (value is None) is rule["null"]
    return value is not None and value == rule["equals"]
