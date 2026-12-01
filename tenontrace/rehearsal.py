import sqlite3

from . import forecast
from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .receipts import receipt


def execute(store, blueprint, budget=None):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    evidence = []
    report = None
    stage = "capacity"
    if budget is not None:
        budget = forecast.budget_of({"disk_bytes": budget})
    try:
        if budget is not None:
            report = forecast.estimate(store.image(plan["source"]), plan, cartridge, budget=budget)
            blocked = forecast.block(report, budget)
            if blocked is not None:
                return store.add_rehearsal(blueprint, receipt(plan, evidence, capacity=report, error={
                    "stage": "capacity", **blocked}), None)
        stage = "open"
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
            target.execute("COMMIT")
            data = target.serialize()
        stage = "readback"
        with image_connection(data) as verified:
            for table in plan["targets"]:
                name = table["name"]
                actual = readback(verified, table)
                require(actual == expected[name], "readback", "重读数据与预期投影不符。", table=name)
                evidence.append({"table": name, **actual, "schema_sha256": schema_digest(table)})
    except DomainError as exc:
        return store.add_rehearsal(blueprint, receipt(plan, evidence, capacity=report,
                                                     error={"stage": stage, **exc.payload()}), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, image=data, capacity=report), data)
