"""逐单元格构造旧形状行，并标注每个值的找回来源与冲突。"""
from .errors import DomainError
from .reverse import reverse_cast, revive_cell, scalar_tag
from .wire import scalar

# 单元格找回状态。
RECOVERED = "recovered"   # 从留档旧库找回
SUPPLIED = "supplied"     # 后续发布补录的人工值
DERIVED = "derived"       # 由新库值经逆投影规则推回
MISSING = "missing"       # 旧字段已被前向投影舍弃，且没有补录
CONFLICT = "conflict"     # 留档值与新库逆推值不一致


def _manual_index(spec):
    index = {}
    for item in spec["manual"]:
        key = tuple(tuple(tag) for tag in item["new_key"])
        index[(key, item["column"])] = item
    return index


def _column_rule(target, old_column):
    """找到前向计划里产出该旧列信息的目标字段；找不到说明旧列被舍弃。

    返回 (新列名, 规则)。
    """
    for field in target["columns"]:
        rule = field["from"]
        if "column" in rule and rule["column"] == old_column:
            return field["name"], rule
    return None, None


def build_matched_row(item, target, old_table, policy, crosswalk, overrides=None):
    """对照行：留档与新库都在，逐列核对并解决冲突。

    overrides 给出需要按跨表键桥接翻译的列（如引用了改名主键的外键列）。
    """
    values, provenance, conflicts = [], [], []
    new_values = item["new_row"]
    overrides = overrides or {}
    # 改键场景下旧键列的值以桥接得到的留档旧键为准。
    key_restore = {pair["old"]: (value, pair["cast"])
                   for pair, value in zip(crosswalk, item["old_key"])}
    for old_column in [c["name"] for c in old_table["columns"]]:
        if old_column in overrides:
            chosen = overrides[old_column]
            values.append(chosen)
            provenance.append({"column": old_column, "state": DERIVED,
                               "basis": "key_bridge", "scalar": scalar_tag(chosen)})
            continue
        if old_column in key_restore:
            new_value, cast = key_restore[old_column]
            revived, state = reverse_cast(new_value, cast)
            archived = item["old_row"][old_column]
            if revived != archived or state == MISSING:
                conflict = {
                    "column": old_column, "archived": scalar_tag(archived),
                    "reverse": scalar_tag(revived), "reason": "key_drift",
                    "new_key": [scalar(v) for v in item["new_key"]]}
                if policy == "block":
                    raise DomainError("revival_conflict", "改键对照与留档主键冲突，策略要求阻塞。",
                                      details=conflict)
                chosen = archived if policy == "archive" else revived
                conflict.update(resolved=policy, chosen=scalar_tag(chosen))
                conflicts.append(conflict)
                values.append(chosen)
                provenance.append({"column": old_column, "state": CONFLICT,
                                   "resolved": policy, "scalar": scalar_tag(chosen)})
            else:
                values.append(revived)
                provenance.append({"column": old_column,
                                   "state": DERIVED if cast != "keep" else RECOVERED,
                                   "cast": cast, "scalar": scalar_tag(revived)})
            continue
        new_name, rule = _column_rule(target, old_column)
        archived = item["old_row"][old_column]
        if rule is None:
            # 旧列在前向投影中被舍弃：留档里仍有原值，可确定找回。
            values.append(archived)
            provenance.append({"column": old_column, "state": RECOVERED, "scalar": scalar_tag(archived)})
            continue
        cell = revive_cell(rule, new_values, new_name)
        revived = cell["value"]
        if revived != archived or cell["state"] == MISSING:
            conflict = {
                "column": old_column, "archived": scalar_tag(archived),
                "reverse": cell["scalar"], "reason": cell.get("reason", "value_drift"),
                "new_key": [scalar(v) for v in item["new_key"]],
            }
            if policy == "block":
                raise DomainError("revival_conflict", "留档值与新库逆推值冲突，策略要求阻塞。",
                                  details=conflict)
            chosen = archived if policy == "archive" else revived
            conflict["resolved"] = policy
            conflict["chosen"] = scalar_tag(chosen)
            conflicts.append(conflict)
            values.append(chosen)
            provenance.append({"column": old_column, "state": CONFLICT,
                               "resolved": policy, "scalar": scalar_tag(chosen)})
        else:
            values.append(revived)
            state = DERIVED if rule.get("cast") != "keep" else RECOVERED
            provenance.append({"column": old_column, "state": state,
                               "cast": rule.get("cast"), "scalar": scalar_tag(revived)})
    return values, provenance, conflicts


def build_inserted_row(item, target, old_table, manual, required_columns, crosswalk, overrides=None):
    """新插入行：旧主键可能可逆推，但被舍弃的旧列缺证，需要人工给值。"""
    values, provenance, gaps = [], [], []
    new_values = item["new_row"]
    new_key_tag = [scalar(v) for v in item["new_key"]]
    overrides = overrides or {}
    # 键对照先把新键翻译回旧键列；改键场景下旧键列本身不在普通投影列里。
    key_restore = {pair["old"]: (value, pair["cast"])
                   for pair, value in zip(crosswalk, item["new_key"])}
    for old_column in [c["name"] for c in old_table["columns"]]:
        if old_column in overrides:
            values.append(overrides[old_column])
            provenance.append({"column": old_column, "state": DERIVED,
                               "basis": "key_bridge", "scalar": scalar_tag(overrides[old_column])})
            continue
        if old_column in key_restore:
            new_value, cast = key_restore[old_column]
            value, state = reverse_cast(new_value, cast)
            if state == MISSING:
                gaps.append({"column": old_column, "required": old_column in required_columns,
                             "reason": "non_canonical_key", "new_key": new_key_tag})
                values.append(None)
                provenance.append({"column": old_column, "state": MISSING, "scalar": scalar_tag(None)})
            else:
                values.append(value)
                provenance.append({"column": old_column, "state": DERIVED if cast != "keep" else RECOVERED,
                                   "cast": cast, "scalar": scalar_tag(value)})
            continue
        new_name, rule = _column_rule(target, old_column)
        if rule is None:
            supplied = manual.get((tuple(tuple(tag) for tag in new_key_tag), old_column))
            if supplied is not None:
                values.append(supplied["value"])
                provenance.append({"column": old_column, "state": SUPPLIED,
                                   "basis": supplied["basis"], "scalar": scalar_tag(supplied["value"])})
            else:
                gap = {"column": old_column, "required": old_column in required_columns,
                       "new_key": new_key_tag}
                gaps.append(gap)
                values.append(None)
                provenance.append({"column": old_column, "state": MISSING, "scalar": scalar_tag(None)})
            continue
        cell = revive_cell(rule, new_values, new_name)
        if cell["state"] == MISSING:
            supplied = manual.get((tuple(tuple(tag) for tag in new_key_tag), old_column))
            if supplied is None:
                gaps.append({"column": old_column, "required": old_column in required_columns,
                             "reason": cell.get("reason"), "new_key": new_key_tag})
                values.append(None)
                provenance.append({"column": old_column, "state": MISSING, "scalar": scalar_tag(None)})
                continue
            cell = {"state": SUPPLIED, "value": supplied["value"], "basis": supplied["basis"],
                    "scalar": scalar_tag(supplied["value"])}
        values.append(cell["value"])
        state = DERIVED if cell["state"] == RECOVERED and rule.get("cast") != "keep" else cell["state"]
        provenance.append({"column": old_column, "state": state,
                           "scalar": cell["scalar"], **({"cast": rule["cast"]} if state == DERIVED else {})})
    return values, provenance, gaps


def build_deleted_row(item, old_table):
    """老删除行：整行都能从留档旧库确定找回。"""
    values = [item["old_row"][c["name"]] for c in old_table["columns"]]
    provenance = [{"column": c["name"], "state": RECOVERED, "scalar": scalar_tag(item["old_row"][c["name"]])}
                  for c in old_table["columns"]]
    return values, provenance


def required_set(old_table):
    key = set(old_table["primary_key"])
    return key | {c["name"] for c in old_table["columns"] if c["not_null"]}
