import sqlite3

from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .findings import Findings
from .fingerprints import RowEvidence, readback, schema_digest
from .integrity import integrity_check
from .receipts import receipt
from .verification import check_foreign, check_unique


def execute(store, blueprint):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    findings = Findings()
    evidence = []
    copied = {}
    stage = "open"
    try:
        with image_connection(store.image(plan["source"])) as source, image_connection() as target:
            target.execute("BEGIN")
            for table in plan["targets"]:
                stage = "schema"
                create_table(target, table)
            for table in plan["targets"]:
                stage = "copy"
                result = copy_table(source, target, table, origins[table["source"]], findings)
                require(result["scanned_rows"] == origins[table["source"]]["row_count"],
                        "source_rows", "来源行数与登记事实不符。")
                copied[table["name"]] = result
            stage = "index"
            for table in plan["targets"]:
                check_unique(target, table, copied[table["name"]], findings)
                collided = {item["details"].get("index")
                            for item in findings.by_table(table["name"]) if item["kind"] == "target_unique"}
                for index in table["indexes"]:
                    if index["name"] in collided:
                        continue  # Already reported; creating it would abort the remaining checks.
                    try:
                        create_indexes(target, table, only=index["name"])
                    except sqlite3.IntegrityError as exc:
                        findings.add("target_unique", "fault", table=table["name"],
                                     source=table["source"], source_key=[], index=index["name"],
                                     sqlite=str(exc))
            stage = "integrity"
            check_foreign(target, source, plan, copied, origins, findings)
            integrity_check(target)
            blocked = bool(findings)
            if not blocked:
                target.execute("COMMIT")
                data = target.serialize()
            else:
                target.execute("ROLLBACK")
                data = None
        if not blocked:
            stage = "readback"
            with image_connection(data) as verified:
                for table in plan["targets"]:
                    name = table["name"]
                    expected = RowEvidence.from_rows(copied[name]["evidence"]).result()
                    actual = readback(verified, table)
                    require(actual == expected, "readback", "重读数据与预期投影不符。", table=name)
                    evidence.append({"table": name, **actual, "schema_sha256": schema_digest(table)})
    except DomainError as exc:
        if not findings:
            findings.add(exc.code, "fault", table="", source="", source_key=[], stage=stage, **exc.details)
        return store.add_rehearsal(blueprint, receipt(plan, evidence, findings=findings.result()), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, image=data, findings=findings.result()), data)
