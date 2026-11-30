"""Row-level change evidence between two source snapshots of the same schema.

The live source keeps taking write transactions. Each captured snapshot is diffed
against the previous one so every追平 batch carries auditable evidence of what the
source transaction changed, including composite-key swaps and the referencing rows
that move with them.
"""
from .errors import DomainError, require
from .rows import read_rows
from .wire import row_key, scalar


def _catalog_facts(catalog):
    return {table["name"]: table for table in catalog["tables"]}


def ensure_same_shape(before_catalog, after_catalog):
    before = _catalog_facts(before_catalog)
    after = _catalog_facts(after_catalog)
    require(set(before) == set(after), "live_schema",
            "来源表集合发生变化，冻结计划无法继续追平，请重新登记并冻结新计划。",
            tables=sorted(set(before) ^ set(after)))
    for name, old in before.items():
        new = after[name]
        old_shape = [(c["name"], c["declared"], c["pk_position"]) for c in old["columns"]]
        new_shape = [(c["name"], c["declared"], c["pk_position"]) for c in new["columns"]]
        require(old_shape == new_shape and old["primary_key"] == new["primary_key"],
                "live_schema", "来源列或主键定义发生变化，需要新的冻结计划。", table=name)
    return before, after


def _row_map(db, fact):
    columns = [c["name"] for c in fact["columns"]]
    rows = {}
    order = []
    for row in read_rows(db, fact["name"], columns, fact["primary_key"]):
        key = row_key(list(row[i] for i in range(len(fact["primary_key"]))))
        rows[key] = [scalar(value) for value in row]
        order.append(key)
    return rows, order, columns


def diff_table(before_db, after_db, fact, *, row_limit):
    old_rows, old_order, columns = _row_map(before_db, fact)
    new_rows, new_order, _ = _row_map(after_db, fact)
    inserted = [new_rows[key] for key in new_order if key not in old_rows]
    deleted = [old_rows[key] for key in old_order if key not in new_rows]
    updated = [{"key": old_rows[key][:len(fact["primary_key"])],
                "before": old_rows[key], "after": new_rows[key]}
               for key in new_order if key in old_rows and old_rows[key] != new_rows[key]]
    changed = len(inserted) + len(deleted) + len(updated)
    require(changed <= row_limit, "live_delta_budget", "单批源变更行数超出追平上限。",
            table=fact["name"], changed=changed, limit=row_limit)
    key_width = len(fact["primary_key"])
    # 主键值消失又出现等量新主键，判定为（复合）键更换；子表外键列变化归为更新。
    key_swaps = bool(inserted and deleted and len(inserted) == len(deleted))
    return {
        "table": fact["name"], "columns": columns, "primary_key": fact["primary_key"],
        "inserted": inserted, "updated": updated, "deleted": deleted,
        "changed_rows": changed,
        "key_swap": key_swaps,
        "composite_key_swap": key_swaps and key_width > 1,
    }


def diff_snapshots(before_db, after_db, before_catalog, after_catalog, *, row_limit):
    before, after = ensure_same_shape(before_catalog, after_catalog)
    tables = [diff_table(before_db, after_db, after[name], row_limit=row_limit)
              for name in sorted(after)]
    total = sum(item["changed_rows"] for item in tables)
    return {"tables": tables, "total_changes": total,
            "key_swap_tables": [item["table"] for item in tables if item["key_swap"]]}


def assert_tail_matches(session, tail_digest, latest_digest):
    if tail_digest != latest_digest:
        raise DomainError("live_tail",
                          "封口快照与已追平的尾部快照不一致，源库在窗口外又有写入，请先追平新批次。",
                          details={"expected": latest_digest, "seen": tail_digest})
