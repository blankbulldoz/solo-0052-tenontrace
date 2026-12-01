import sqlite3
from contextlib import nullcontext

from . import reuse
from .copy_rows import load_rows
from .ddl import create_indexes, create_table, insert_sql
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import RowEvidence, key_digest, readback, schema_digest
from .integrity import verify_integrity
from .names import quote
from .receipts import receipt
from .rows import read_rows


def execute(store, blueprint, *, base=None, auto_reuse=False):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    prior = _pick_base(store, plan, base) if (base is not None or auto_reuse) else None
    decisions = reuse.decide(plan, origins, prior)
    reuse_evidence = reuse.evidence("reuse" if prior is not None else "rebuild", prior, decisions, plan, origins)
    state = {"stage": "open"}
    evidence = []
    try:
        if prior is not None and not decisions["rebuilt"] and not decisions["removed"]:
            return _carry_candidate(store, blueprint, plan, prior, decisions, reuse_evidence)
        with image_connection(store.image(plan["source"])) as source:
            base_table = store.image(prior["candidate"]) if prior is not None else None
            with (image_connection(base_table) if base_table is not None else nullcontext(None)) as base_db:
                data, evidence = _build(source, base_db, plan, origins, prior, decisions, state, reuse_evidence)
            reuse.mark_rechecked(reuse_evidence, decisions)
    except DomainError as exc:
        return store.add_rehearsal(blueprint, receipt(plan, evidence, error={"stage": state["stage"], **exc.payload()},
                                                      reuse=reuse_evidence), None)
    return store.add_rehearsal(blueprint, receipt(plan, evidence, image=data, reuse=reuse_evidence), data)


def _pick_base(store, plan, requested):
    if requested is not None:
        return reuse.base_from_request(store, plan, requested)
    return reuse.newest_base(store, plan)


def _build(source, base_db, plan, origins, prior, decisions, state, reuse_evidence):
    evidence = []
    with image_connection() as target:
        target.execute("BEGIN")
        state["stage"] = "schema"
        for table in _ordered(plan["targets"]):
            create_table(target, table)
        expected = {}
        state["stage"] = "copy"
        for table in _ordered(plan["targets"]):
            name = table["name"]
            decision = decisions["decisions"][name]
            if decision["action"] == "retained":
                expected[name] = _retain_rows(target, table, base_db, prior)
            else:
                expected[name] = _rebuild_rows(source, target, table, origins[table["source"]])
                require(expected[name]["rows"] == origins[table["source"]]["row_count"],
                        "source_rows", "来源行数与登记事实不符。")
        state["stage"] = "index"
        for table in plan["targets"]:
            try:
                create_indexes(target, table)
            except sqlite3.IntegrityError as exc:
                raise DomainError("target_unique", "目标唯一索引冲突。",
                                  details={"table": table["name"], "sqlite": str(exc)}) from exc
        state["stage"] = "integrity"
        for table in plan["targets"]:
            decision = decisions["decisions"][table["name"]]
            if reuse.requires_recheck(decision):
                reuse.check_recheck(target, decision, table["name"])
        verify_integrity(target)
        target.execute("COMMIT")
        data = target.serialize()
    state["stage"] = "readback"
    with image_connection(data) as verified:
        for table in plan["targets"]:
            name = table["name"]
            actual = readback(verified, table)
            require(actual == expected[name], "readback", "重读数据与预期投影不符。", table=name)
            evidence.append({
                "table": name, **actual,
                "key_sha256": key_digest(verified, table),
                "foreign_keys": {"violations": _violations(verified, name)},
                "scope_sha256": reuse.scope_digest(table),
                "key_scope_sha256": reuse.key_scope_digest(table),
                "source_fact_sha256": reuse.source_fact(origins[table["source"]]),
                "schema_sha256": schema_digest(table),
            })
    return data, evidence


def _violations(verified, name):
    return [{"parent": row[2], "rowid": row[1], "reference": row[3]}
            for row in verified.execute(f"PRAGMA foreign_key_check({quote(name)})").fetchmany(11)]


def _retain_rows(target, table, base_db, prior):
    """Copy rows straight from the base candidate, trusting only after matching its fingerprint."""
    columns = [field["name"] for field in table["columns"]]
    keys = table["key"]
    sql = insert_sql(table)
    before = next(item for item in prior["receipt"]["tables"] if item["table"] == table["name"])
    seen = RowEvidence()
    row_count = 0
    for row in read_rows(base_db, table["name"], columns, keys):
        values = list(row)
        target.execute(sql, values)
        seen.add(values)
        row_count += 1
    result = seen.result()
    require(row_count == before["rows"] and result["content_sha256"] == before["content_sha256"],
            "base_evidence", "留用表与基线凭证记录的内容不一致。", table=table["name"])
    return result


def _rebuild_rows(source, target, table, origin):
    columns = [field["name"] for field in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    rows = read_rows(source, table["source"], columns, keys)
    return load_rows(target, table, origin, rows, columns, keys, key_positions)


def _carry_candidate(store, blueprint, plan, prior, decisions, reuse_evidence):
    """Every target is carried over unchanged: reuse the passing candidate byte-for-byte."""
    recorded = prior["receipt"]
    data = store.image(recorded["candidate"])
    with image_connection(data) as verified:
        for table in plan["targets"]:
            decision = decisions["decisions"][table["name"]]
            if reuse.requires_recheck(decision):
                reuse.check_recheck(verified, decision, table["name"])
    reuse.mark_rechecked(reuse_evidence, decisions)
    reuse_evidence = {**reuse_evidence, "candidate_reused": True}
    tables = [{**item, "foreign_keys": {"violations": item["foreign_keys"]["violations"]}}
              for item in recorded["tables"]]
    result = receipt(plan, tables, image=data, reuse=reuse_evidence)
    return store.add_rehearsal(blueprint, result, None, candidate=recorded["candidate"])


def _ordered(targets):
    """Insert parents before children so declared foreign keys can stay enforced while copying."""
    by_name = {table["name"]: table for table in targets}
    order, seen = [], {}

    def visit(name):
        if seen.get(name):
            return
        seen[name] = True
        for ref in by_name[name]["foreign"]:
            if ref["table"] in by_name:
                visit(ref["table"])
        order.append(by_name[name])

    for table in targets:
        visit(table["name"])
    return order
