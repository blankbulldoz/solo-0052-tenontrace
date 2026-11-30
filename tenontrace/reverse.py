"""逆投影规则：把前向投影的转换规则反向解释回旧形状。"""
from .errors import DomainError, require
from .projection import CANONICAL_INTEGER
from .wire import scalar

# 前向 cast -> 逆向恢复规则。
REVERSE_CASTS = {"keep", "text_integer", "integer_text", "integer_real"}


def reverse_cast(value, cast):
    """返回 (旧值, 状态)；状态为 recovered 或 missing。"""
    if value is None:
        return None, "recovered"
    if cast == "keep":
        return value, "recovered"
    if cast == "text_integer":
        # 前向把规范十进制文本转成整数；逆向只能保证规范十进制写法。
        require(type(value) is int, "reverse_cast", "逆向 text_integer 需要实际整数。")
        return str(value), "recovered"
    if cast == "integer_text":
        # 前向把整数转文本，文本可能带前导零等非规范写法，逆向无法确定原值。
        require(type(value) is str, "reverse_cast", "逆向 integer_text 需要文本。")
        if CANONICAL_INTEGER.fullmatch(value):
            return int(value), "recovered"
        return None, "missing"
    # integer_real：前向要求整数值可被实数精确表示，逆向还原该整数。
    require(type(value) is float and value.is_integer(), "reverse_cast",
            "逆向 integer_real 需要整数值实数。")
    return int(value), "recovered"


def scalar_tag(value):
    kind, tagged = scalar(value)
    return {"kind": kind, "value": tagged}


def revive_cell(rule, new_values, new_column=None):
    """按单列前向规则恢复一个旧形状单元格。

    字面值列在前向投影中没有携带任何旧列信息，逆向必然缺证。
    new_column 给出该规则在新形状里实际对应的列名（字段改名场景）。
    返回 dict：value/scalar、state(recovered|missing)、basis。
    """
    if "literal" in rule:
        return {"state": "missing", "reason": "literal_column",
                "forward_literal": rule["literal"], "value": None, "scalar": scalar_tag(None)}
    column, cast = rule["column"], rule["cast"]
    new_column = new_column or column
    if new_column not in new_values:
        # 新版继续下线了该投影列，新形状镜像里已无对应字段。
        return {"state": "missing", "reason": "column_dropped", "column": column,
                "cast": cast, "value": None, "scalar": scalar_tag(None)}
    try:
        value, state = reverse_cast(new_values.get(new_column), cast)
    except DomainError as exc:
        return {"state": "missing", "reason": exc.code, "column": column, "cast": cast,
                "value": None, "scalar": scalar_tag(None)}
    cell = {"state": state, "column": column, "cast": cast, "value": value,
            "scalar": scalar_tag(value)}
    if state == "missing":
        cell["reason"] = "non_canonical_text"
    return cell
