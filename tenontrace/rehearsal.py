import sqlite3

from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .legacy_capabilities import probe
from .legacy_guarantees import guarantee_review, unresolved, unused_acceptances
from .receipts import receipt


def execute(store, blueprint, *, overrides=None):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    capabilities = probe(overrides)
    reviews = []
    for table in plan["targets"]:
        reviews.append(guarantee_review(table, origins[table["source"]], capabilities,
                                        plan.get("accept_waivings", [])))
    blocked = [item for review in reviews for item in unresolved(review)]
    surplus = unused_acceptances(plan, reviews)
    guarantee_evidence = summarize(plan, reviews, capabilities)
    if blocked or surplus:
        error = {"stage": "guarantee", "code": "legacy_guarantee",
                 "message": "旧结构保证未能由目标 DDL 承接，或计划接受了不存在的放弃编码。",
                 "details": {"blocked": blocked, "unused_acceptances": surplus}}
        return store.add_rehearsal(blueprint, receipt(plan, [], error=error,
                                                       guarantees=guarantee_evidence), None)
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
        return store.add_rehearsal(blueprint, receipt(plan, evidence, error={"stage": stage, **exc.payload()},
                                                       guarantees=guarantee_evidence), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, image=data,
                                                   guarantees=guarantee_evidence), data)


def summarize(plan, reviews, capabilities):
    touched_indexes = any(review["indexes"] for review in reviews)
    touched_generated = any(review["columns"] for review in reviews)
    return {
        "engine": {"partial_indexes": capabilities.supports("partial_indexes") if touched_indexes else None,
                   "generated_columns": capabilities.supports("generated_columns") if touched_generated else None},
        "tables": [{"target": table["name"], **review} for table, review in zip(plan["targets"], reviews)],
        "accepted_waivings": plan.get("accept_waivings", []),
    }
