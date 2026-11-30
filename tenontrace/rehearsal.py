import sqlite3

from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .receipts import receipt


def execute(store, blueprint, source_override=None):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    bound_source = plan["source"]
    rebuilt_from = source_override or bound_source
    # 追平快照必须与计划绑定来源保持同一结构，目录登记时已逐表核验。
    cartridge = store.cartridge(bound_source)
    if rebuilt_from != bound_source:
        store.cartridge(rebuilt_from)
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    evidence = []
    stage = "open"
    try:
        with image_connection(store.image(rebuilt_from)) as source, image_connection() as target:
            target.execute("BEGIN")
            for table in plan["targets"]:
                stage = "schema"
                create_table(target, table)
            expected = {}
            for table in plan["targets"]:
                stage = "copy"
                expected[table["name"]] = copy_table(source, target, table, origins[table["source"]])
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
        return store.add_rehearsal(blueprint, receipt(plan, evidence, rebuilt_from=rebuilt_from,
                                                      error={"stage": stage, **exc.payload()}), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, rebuilt_from=rebuilt_from, image=data), data)
