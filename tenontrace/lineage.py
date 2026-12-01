"""按冻结的来源身份对照两份演练候选的逐行变化。"""

import hashlib

from .wire import encode

# 身份延续结论：
#   identical       同一来源身份，目标键与共有非键内容均未变
#   key_changed     同一来源身份、共有非键内容一致，仅目标主键改变（含一对一换键）
#   content_changed 同一来源身份、目标键一致，共有非键内容改变
#   replaced        同一来源身份仍存在，但目标键与共有非键内容都无法对上原值
#   merged          多个来源身份在右侧汇入同一目标行
# 无法配对：
#   unpaired_left   来源身份只出现在左侧
#   unpaired_right  目标行在左侧没有可追溯的来源身份
CONTINUATION = {"identical", "key_changed", "content_changed", "replaced", "merged"}


def _index_origin(table_evidence):
    """来源身份 -> 该身份指向的目标行（合并表中一个身份只属一个合并组）。"""
    result = {}
    for item in table_evidence["lineage"]:
        for origin in item["origins"]:
            token = (origin["source_table"], encode(origin["source_key"]))
            result.setdefault(token, []).append(item)
    return result


def _key_token(item):
    return encode(item["target_key"])


def _named_values(table, item):
    """按目标列名取该行冻结的实际值。"""
    return dict(zip(table["columns"], item["values"]))


def _shared_body_hash(left_table, right_table, lrow, rrow):
    """对两侧共有且非主键的列按名重算内容指纹，避免结构差异污染行级判断。"""
    left_keys, right_keys = set(left_table["key"]), set(right_table["key"])
    left_values = _named_values(left_table, lrow)
    right_values = _named_values(right_table, rrow)
    shared = sorted((set(left_values) - left_keys) & (set(right_values) - right_keys))
    left_hash = hashlib.sha256(encode([left_values[name] for name in shared]).encode()).hexdigest()
    right_hash = hashlib.sha256(encode([right_values[name] for name in shared]).encode()).hexdigest()
    return left_hash, right_hash, shared


def compare_tables(left, right):
    left_origin = _index_origin(left)
    right_origin = _index_origin(right)
    merged_keys = {_key_token(item) for item in right["lineage"] if len(item["origins"]) > 1}
    matched_right = set()
    identities = []
    for token in sorted(left_origin.keys() | right_origin.keys()):
        lrows = left_origin.get(token)
        rrows = right_origin.get(token)
        if lrows is None or rrows is None:
            continue
        lrow, rrow = lrows[0], rrows[0]
        matched_right.add(_key_token(rrow))
        same_key = _key_token(lrow) == _key_token(rrow)
        left_body, right_body, shared = _shared_body_hash(left, right, lrow, rrow)
        same_body = bool(shared) and left_body == right_body
        is_merge = _key_token(rrow) in merged_keys
        if same_key and same_body:
            state = "identical"
        elif not same_key and same_body and not is_merge:
            state = "key_changed"
        elif same_key and not same_body:
            state = "content_changed"
        elif is_merge:
            state = "merged"
        else:
            state = "replaced"
        identities.append({
            "state": state,
            "source_table": token[0], "source_key": _thaw(token[1]),
            "left_key": lrow["target_key"], "right_key": rrow["target_key"],
            "left_content": lrow["content_sha256"], "right_content": rrow["content_sha256"],
            "shared_columns": shared, "body_equal": same_body,
            "merged_into": rrow["target_key"] if state == "merged" else None,
            "origins_right": rrow["origins"] if state == "merged" else None,
        })
    unpaired_left = []
    for token, rows in sorted(left_origin.items()):
        if token not in right_origin:
            row = rows[0]
            unpaired_left.append({"source_table": token[0], "source_key": _thaw(token[1]),
                                  "target_key": row["target_key"], "content_sha256": row["content_sha256"]})
    unpaired_right = []
    for item in right["lineage"]:
        token = _key_token(item)
        if token in matched_right or token in merged_keys:
            continue
        unpaired_right.append({"target_key": item["target_key"], "content_sha256": item["content_sha256"],
                               "origins": item["origins"]})
    merge_groups = []
    for item in right["lineage"]:
        if len(item["origins"]) > 1:
            merge_groups.append({"target_key": item["target_key"], "content_sha256": item["content_sha256"],
                                 "origins": item["origins"]})
    counts = {state: sum(1 for item in identities if item["state"] == state) for state in
              ("identical", "key_changed", "content_changed", "replaced", "merged")}
    return {"identities": identities, "merge_groups": merge_groups,
            "unpaired_left": unpaired_left, "unpaired_right": unpaired_right, "counts": {
                **counts, "unpaired_left": len(unpaired_left), "unpaired_right": len(unpaired_right)}}


def _thaw(frozen):
    from .wire import decode
    return decode(frozen)
