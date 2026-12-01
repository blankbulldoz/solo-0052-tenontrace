from .errors import require
from .lineage import compare_tables
from .wire import digest, encode


def receipt(plan, evidence, *, image=None, error=None):
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": "blocked" if error is not None else "passed", "error": error,
              "candidate": None if image is None else digest(image)}
    return result


def compare(left, right, pairs=None):
    require(left["status"] == right["status"] == "passed", "comparison_blocked", "只能比较两个通过的演练。")
    before = {table["table"]: table for table in left["tables"]}
    after = {table["table"]: table for table in right["tables"]}
    matched, used_right = _table_pairs(before, after, pairs or [])
    changes = []
    for name in sorted(before):
        a, b = matched.get(name, (before[name], None))
        changes.append({"table": name, "state": _state(a, b), "left": _summary(a), "right": _summary(b),
                        "rows": _rows(a, b)})
    for name in sorted(set(after) - used_right):
        changes.append({"table": name, "state": "added", "left": None, "right": _summary(after[name]),
                        "rows": None})
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "tables": changes}


def _state(a, b):
    if b is None:
        return "removed"
    if a == b:
        return "equal"
    return "changed"


def _rows(a, b):
    if b is None or a is None or a == b:
        return None
    return compare_tables(a, b)


def _table_pairs(before, after, explicit):
    """确定左右目标表的配对：显式配对优先，其次同名，再次按冻结的来源表名。"""
    pairs = {}
    used_left, used_right = set(), set()
    for left_name, right_name in explicit:
        require(left_name in before and right_name in after, "compare_pair", "对照表配对引用了不存在的目标表。",
                left=left_name, right=right_name)
        require(left_name not in used_left and right_name not in used_right,
                "compare_pair", "对照表配对重复。", left=left_name, right=right_name)
        pairs[left_name] = (before[left_name], after[right_name])
        used_left.add(left_name)
        used_right.add(right_name)
    for name in before.keys() & after.keys():
        if name not in used_left:
            pairs[name] = (before[name], after[name])
            used_left.add(name)
            used_right.add(name)
    left_origin = {name: _origin(table) for name, table in before.items() if name not in used_left}
    right_origin = {name: _origin(table) for name, table in after.items() if name not in used_right}
    for left_name, origin in left_origin.items():
        candidates = [name for name, other in right_origin.items()
                      if name not in used_right and other == origin]
        if len(candidates) == 1:
            right_name = candidates[0]
            pairs[left_name] = (before[left_name], after[right_name])
            used_left.add(left_name)
            used_right.add(right_name)
    return pairs, used_right


def _origin(table):
    origins = {origin["source_table"] for item in table["lineage"] for origin in item["origins"]}
    return next(iter(origins)) if len(origins) == 1 else None


def _summary(table):
    if table is None:
        return None
    return {key: table[key] for key in ("table", "rows", "content_sha256", "schema_sha256") if key in table}
