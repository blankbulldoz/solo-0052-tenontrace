import sqlite3

from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .equivalents import effects, entry_key
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .receipts import receipt


def execute(store, blueprint):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    targets = {table["name"]: table for table in plan["targets"]}
    history = store.alias_history(entry["id"])
    status = {entry_key(item): item.get("status", "active")
              for row in history[1:] for item in row["entries"]}
    adopted = [{**entry, "status": status.get(entry_key(entry), "active")} for entry in plan["aliases"]]
    aliases = effects(plan["targets"], adopted, history[-1]["generation"] if history else 0)
    evidence = []
    stage = "open"
    try:
        with image_connection(store.image(plan["source"])) as source, image_connection() as target:
            target.execute("BEGIN")
            for table_name, table in targets.items():
                stage = "schema"
                create_table(target, table)
            expected = {}
            for table_name, table in targets.items():
                stage = "copy"
                folded = aliases["collapse"].get(table_name)
                expected[table_name] = copy_table(
                    source, target, table, origins[table["source"]],
                    aliases["rules"].get(table_name, []), folded)
                dropped = sum(expected[table_name]["folded"].values())
                require(expected[table_name]["rows"] + dropped
                        == origins[table["source"]]["row_count"],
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
                require(actual == {"rows": expected[name]["rows"],
                                   "content_sha256": expected[name]["content_sha256"]},
                        "readback", "重读数据与预期投影不符。", table=name)
                evidence.append({"table": name, **actual,
                                 "converged": expected[name]["converged"],
                                 "folded": expected[name]["folded"],
                                 "schema_sha256": schema_digest(table)})
    except DomainError as exc:
        return store.add_rehearsal(blueprint, receipt(plan, evidence, aliases,
                                                      error={"stage": stage, **exc.payload()}), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, aliases, image=data), data)
