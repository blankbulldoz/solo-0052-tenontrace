"""逆向迁移执行：产出可打开的旧形状 SQLite 库与逐行恢复凭证。"""
import sqlite3

from .engine import image_connection
from .errors import DomainError
from .fingerprints import RowEvidence
from .integrity import verify_integrity
from .key_map import build_key_bridge, classify
from .rows import read_rows
from .revival_ddl import create_old_indexes, create_old_table, old_insert_sql
from .revival_rows import (_manual_index, build_deleted_row, build_inserted_row,
                           build_matched_row, required_set)
from .wire import digest, encode, scalar


def _table_fingerprint(name, rows):
    evidence = RowEvidence()
    for row in rows:
        evidence.add(row)
    return {"table": name, **evidence.result()}


def _topological(tables):
    """按外键依赖排序建表，保证父表先于子表创建与写入。"""
    remaining = {t["name"]: t for t in tables}
    ordered, settled = [], set()
    while remaining:
        progressed = False
        for name in sorted(remaining):
            parents = {fk["parent"] for fk in remaining[name]["foreign_keys"]}
            if not (parents & set(remaining)):
                ordered.append(remaining.pop(name))
                settled.add(name)
                progressed = True
        if not progressed:
            ordered.extend(remaining.values())  # 外键成环时交给完整性检查兜底。
            break
    return ordered


def _key_tag(key):
    return [scalar(value) for value in key] if key is not None else None


def _fk_overrides(item, old_table, target, bridges):
    """把引用改名父键的外键列，按父表的新旧键桥接翻译回旧值。"""
    overrides = {}
    reverse_map = {field["from"]["column"]: field["name"]
                   for field in target["columns"] if "column" in field["from"]}
    for fk in old_table["foreign_keys"]:
        parent_bridge = bridges.get(fk["parent"])
        if not parent_bridge:
            continue
        new_locals = [reverse_map.get(local) for local in fk["columns"]]
        if any(name is None for name in new_locals):
            continue
        new_value = tuple(item["new_row"].get(name) for name in new_locals)
        if any(value is None for value in new_value):
            continue
        old_parent_key = parent_bridge.get(new_value)
        if old_parent_key is None:
            continue
        for local, old_value in zip(fk["columns"], old_parent_key):
            overrides[local] = old_value
    return overrides


def execute_revival(store, revival_id):
    spec = store.revival(revival_id)
    plan_spec = spec["plan"]
    archive_catalog = store.cartridge(plan_spec["archive"])["catalog"]
    archive_tables = {t["name"]: t for t in archive_catalog["tables"]}
    current_tables = {t["name"]: t for t in store.cartridge(plan_spec["current"])["catalog"]["tables"]}
    forward = store.blueprint(plan_spec["blueprint"])["plan"]
    targets = {t["name"]: t for t in forward["targets"]}
    policy = plan_spec["policy"]
    tables_report, all_rows, conflicts, blocking = [], {}, [], []
    bridges = {}  # 旧父表名 -> 新键元组到旧键元组的桥接表

    with image_connection(store.image(plan_spec["archive"])) as old_db, \
            image_connection(store.image(plan_spec["current"])) as new_db, \
            image_connection() as output:
        output.execute("PRAGMA foreign_keys=ON")
        output.execute("BEGIN")
        build_order = _topological(list(archive_tables.values()))
        for old_table in build_order:
            create_old_table(output, old_table)
        for table_spec in plan_spec["tables"]:
            source_name = table_spec["source"]
            old_table = archive_tables[source_name]
            report = {"table": source_name, "target": table_spec["target"],
                      "matched": 0, "inserted": 0, "deleted": 0, "rows": []}
            rows_out = []
            if table_spec["target"] is None:
                # 被前向计划舍弃的旧表：新形状里没有对应物，整表从留档找回。
                columns = [c["name"] for c in old_table["columns"]]
                positions = [columns.index(k) for k in old_table["primary_key"]]
                for raw in read_rows(old_db, source_name, columns, old_table["primary_key"]):
                    item = {"old_key": tuple(raw[i] for i in positions),
                            "old_row": dict(zip(columns, raw))}
                    values, provenance = build_deleted_row(item, old_table)
                    rows_out.append(values)
                    report["deleted"] += 1
                    report["rows"].append({"class": "deleted", "old_key": _key_tag(item["old_key"]),
                                           "provenance": provenance})
            else:
                target = targets[table_spec["target"]]
                new_table = current_tables[table_spec["target"]]
                bridge = build_key_bridge(
                    old_db, new_db, target, old_table, table_spec["crosswalk"], bridges)
                bridges[source_name] = bridge
                matched, inserted, deleted = classify(
                    old_db, new_db, table_spec, old_table, target, new_table, bridge)
                manuals = _manual_index(table_spec)
                required = required_set(old_table)
                for item in matched:
                    overrides = _fk_overrides(item, old_table, target, bridges)
                    values, provenance, row_conflicts = build_matched_row(
                        item, target, old_table, policy, table_spec["crosswalk"], overrides)
                    conflicts.extend(row_conflicts)
                    rows_out.append(values)
                    report["matched"] += 1
                    report["rows"].append({"class": "matched",
                                           "old_key": _key_tag(item["old_key"]),
                                           "new_key": _key_tag(item["new_key"]),
                                           "provenance": provenance})
                for item in inserted:
                    overrides = _fk_overrides(item, old_table, target, bridges)
                    values, provenance, gaps = build_inserted_row(
                        item, target, old_table, manuals, required,
                        table_spec["crosswalk"], overrides)
                    hard_gaps = [g for g in gaps if g["required"]]
                    blocking.extend([{"table": source_name, **gap} for gap in hard_gaps])
                    rows_out.append(values)
                    report["inserted"] += 1
                    report["rows"].append({"class": "inserted",
                                           "old_key": _key_tag(item["old_key"]),
                                           "new_key": _key_tag(item["new_key"]),
                                           "provenance": provenance, "missing": gaps})
                for item in deleted:
                    values, provenance = build_deleted_row(item, old_table)
                    rows_out.append(values)
                    report["deleted"] += 1
                    report["rows"].append({"class": "deleted", "old_key": _key_tag(item["old_key"]),
                                           "provenance": provenance})
            all_rows[source_name] = rows_out
            tables_report.append(report)
        if blocking:
            raise DomainError("revival_missing", "存在缺少旧字段且未补录的必填单元格，恢复被阻塞。",
                              details={"gaps": blocking[:20]})
        for old_table in build_order:
            if old_table["name"] not in all_rows:
                continue
            sql = old_insert_sql(old_table)
            for row in all_rows[old_table["name"]]:
                try:
                    output.execute(sql, row)
                except sqlite3.IntegrityError as exc:
                    raise DomainError("revival_integrity", "恢复行违反旧形状约束。",
                                      details={"table": old_table["name"], "sqlite": str(exc)}) from exc
        for old_table in build_order:
            create_old_indexes(output, old_table)
        verify_integrity(output)
        output.commit()
        data = output.serialize()

    evidence = []
    with image_connection(data) as verified:
        for old_table in build_order:
            columns = [c["name"] for c in old_table["columns"]]
            evidence.append(_table_fingerprint(
                old_table["name"],
                list(read_rows(verified, old_table["name"], columns, old_table["primary_key"]))))
    receipt = _receipt(plan_spec, evidence, tables_report, conflicts, data)
    return store.finish_revival(revival_id, receipt, data)


def _receipt(plan_spec, evidence, tables_report, conflicts, data):
    counts = {"matched": 0, "inserted": 0, "deleted": 0}
    missing = []
    for report in tables_report:
        for label in counts:
            counts[label] += report[label]
        for row in report["rows"]:
            missing.extend({"table": report["table"], **gap} for gap in row.get("missing", []))
    return {
        "status": "passed",
        "archive": plan_spec["archive"],
        "current": plan_spec["current"],
        "blueprint": plan_spec["blueprint"],
        "policy": plan_spec["policy"],
        "plan_sha256": digest(encode(plan_spec).encode()),
        "image": digest(data),
        "row_classes": counts,
        "tables": evidence,
        "details": tables_report,
        "conflicts": conflicts,
        "missing": missing,
    }
