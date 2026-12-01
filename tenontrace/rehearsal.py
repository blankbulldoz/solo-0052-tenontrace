import sqlite3

from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .legacy import META_GAPS, META_VIEWS, attach, build_binding
from .legacy_reports import reconcile
from .receipts import receipt
from .wire import encode

META_RECONCILE = "tenon_legacy_reconcile"


def _store_reconcile(db, result):
    db.execute(f"CREATE TABLE {META_RECONCILE} (report_id TEXT PRIMARY KEY, "
               "contract_status TEXT NOT NULL, runnable INTEGER NOT NULL, "
               "old_row_count INTEGER, view_row_count INTEGER, matched_rows INTEGER NOT NULL, "
               "divergence_count INTEGER NOT NULL, detail TEXT NOT NULL)")
    for report in result["reports"]:
        db.execute(
            f"INSERT INTO {META_RECONCILE}(report_id,contract_status,runnable,old_row_count,"
            "view_row_count,matched_rows,divergence_count,detail) VALUES (?,?,?,?,?,?,?,?)",
            (report["id"], result["contract_status"], int(report["runnable"]),
             report.get("old_row_count"), report.get("view_row_count"),
             report["matched_rows"], len(report["divergences"]), encode(report)))


def execute(store, blueprint):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    evidence = []
    stage = "open"
    try:
        with image_connection(store.image(plan["source"])) as source, image_connection() as target:
            target.execute("BEGIN")
            for table in plan["targets"]:
                stage = "schema"
                create_table(target, table)
            expected = {}
            for table in plan["targets"]:
                stage = "copy"
                expected[table["name"]] = copy_table(source, target, table, origins[table["source"]])
                require(expected[table["name"]]["rows"] == origins[table["source"]]["row_count"],
                        "source_rows", "来源行数与登记事实不符。")
            for table in plan["targets"]:
                stage = "index"
                try:
                    create_indexes(target, table)
                except sqlite3.IntegrityError as exc:
                    raise DomainError("target_unique", "目标唯一索引冲突。", details={"table": table["name"], "sqlite": str(exc)}) from exc
            stage = "integrity"
            verify_integrity(target)
            stage = "legacy_views"
            binding = attach(target, build_binding(plan, cartridge["catalog"]["tables"]))
            audit = reconcile(source, target)
            _store_reconcile(target, audit)
            data = target.serialize()
        stage = "readback"
        with image_connection(data) as verified:
            for table in plan["targets"]:
                name = table["name"]
                actual = readback(verified, table)
                require(actual == expected[name], "readback", "重读数据与预期投影不符。", table=name)
                evidence.append({"table": name, **actual, "schema_sha256": schema_digest(table)})
            meta = {row[0] for row in verified.execute(
                "SELECT name FROM sqlite_schema WHERE name IN (?,?,?)",
                (META_VIEWS, META_GAPS, META_RECONCILE))}
            require(meta == {META_VIEWS, META_GAPS, META_RECONCILE},
                    "legacy_views", "兼容视图台账未随候选持久化。", missing=sorted({META_VIEWS, META_GAPS, META_RECONCILE} - meta))
    except DomainError as exc:
        return store.add_rehearsal(blueprint, receipt(plan, evidence, error={"stage": stage, **exc.payload()}), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, image=data), data)
