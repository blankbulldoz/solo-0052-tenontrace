"""Decide which target tables a repeat rehearsal may carry over from an earlier pass.

A rehearsal bound to the same source may reuse a target table only when every
input that can change its actual rows is identical: the target declaration and
column projection, and the source catalog facts.  Reuse never trusts that fact
blindly -- the retained rows are still read back and compared to the earlier
pass, and a retained child is explicitly re-checked when a parent key moved.

The decision and description helpers are pure; only ``check_recheck`` touches a
candidate database.
"""
from .errors import DomainError, require
from .names import quote
from .wire import digest, encode

SCOPE_PARTS = ("source", "columns", "key", "indexes", "foreign")


def table_scope(table):
    return {part: table[part] for part in SCOPE_PARTS}


def scope_digest(table):
    return digest(encode(table_scope(table)).encode())


def key_scope(table):
    """The part of a target that foreign keys can point at.

    A change here can alter a parent's referenced key values even when the
    child declaration is untouched, which is what forces child revalidation.
    """
    keyed = set(table["key"])
    for index in table["indexes"]:
        if index["unique"]:
            keyed.update(index["columns"])
    return {"source": table["source"], "key": table["key"],
            "columns": [field for field in table["columns"] if field["name"] in keyed]}


def key_scope_digest(table):
    return digest(encode(key_scope(table)).encode())


def source_fact(origin):
    """Digest every source fact that can change a projected row's values.

    Indexes and foreign-key declarations do not alter the source rows a target
    projection reads, so they are deliberately left out; including them would
    rebuild a table whose data cannot have moved.
    """
    kept = {key: origin[key] for key in ("name", "columns", "primary_key", "row_count",
                                         "strict", "without_rowid")}
    return digest(encode(kept).encode())


def evidence(mode, base, decisions, plan, origins):
    """Describe the decision for the receipt so a repeat run can be reviewed later."""
    tables = []
    for name, decision in sorted(decisions["decisions"].items()):
        item = {"table": name, "action": decision["action"]}
        if decision["action"] == "rebuilt":
            item["cause"] = decision["cause"]
        else:
            item["foreign_recheck"] = "required" if decision["foreign_recheck"]["required"] else "not_required"
        tables.append(item)
    prior = {} if base is None else {entry["table"]: entry for entry in base["receipt"]["tables"]}
    source_of = {table["name"]: table["source"] for table in plan["targets"]}
    reused_rows = sum(prior[name]["rows"] for name in decisions["retained"])
    rebuilt_rows = sum(origins[source_of[name]]["row_count"] for name in decisions["rebuilt"])
    return {"mode": mode, "base": None if base is None else base["id"], "candidate_reused": False,
            "retained": decisions["retained"], "rebuilt": decisions["rebuilt"],
            "removed": decisions["removed"], "tables": tables,
            "rows_reused": reused_rows, "rows_rebuilt": rebuilt_rows}


def mark_rechecked(reuse_evidence, decisions):
    """Record that a retained child's declared foreign keys were re-run successfully."""
    for item in reuse_evidence["tables"]:
        decision = decisions["decisions"][item["table"]]
        if item["action"] == "retained" and decision["foreign_recheck"]["required"]:
            item["foreign_recheck"] = "rechecked"
            item["parents"] = decision["foreign_recheck"]["parents"]
    reuse_evidence["rechecked"] = [item["table"] for item in reuse_evidence["tables"]
                                   if item.get("foreign_recheck") == "rechecked"]
    return reuse_evidence


def base_from_request(store, plan, requested):
    """Resolve an explicit base rehearsal id, rejecting one that cannot be reused."""
    entry = store.rehearsal(requested)
    check_usable(entry, plan, requested)
    return entry


def newest_base(store, plan):
    for entry in store.passed_rehearsals(plan["source"]):
        if check_usable(entry, plan, entry["id"], raising=False):
            return entry
    return None


def check_usable(entry, plan, requested, *, raising=True):
    receipt = entry["receipt"]
    why = None
    if receipt.get("status") != "passed":
        why = "base_blocked"
    elif receipt.get("candidate") is None:
        why = "base_no_candidate"
    elif receipt.get("source") != plan["source"]:
        why = "base_source"
    elif not receipt.get("tables"):
        why = "base_evidence"
    elif any("scope_sha256" not in table for table in receipt["tables"]):
        why = "base_evidence"
    if why is None:
        return True
    if raising:
        raise DomainError(why, "不能以该演练作为复用基线。", details={"base": requested})
    return False


def decide(plan, origins, base):
    """Classify every target as retained or rebuilt relative to a base rehearsal.

    A table is retained only when its declaration, projection and source catalog
    facts all match the base.  A retained child that depends on a parent whose
    referenced key values are *not* proven identical is flagged for a foreign-key
    recheck; that recheck is what lets an untouched child stay trustworthy when a
    parent key projection changed underneath it.
    """
    targets = {table["name"]: table for table in plan["targets"]}
    prior = {} if base is None else {entry["table"]: entry for entry in base["receipt"]["tables"]}
    decisions = {}
    for table in plan["targets"]:
        name = table["name"]
        origin = origins[table["source"]]
        before = prior.get(name)
        if base is None:
            decisions[name] = _rebuild("no_base")
        elif before is None:
            decisions[name] = _rebuild("added")
        elif before["scope_sha256"] != scope_digest(table):
            decisions[name] = _rebuild("definition_changed")
        elif before["source_fact_sha256"] != source_fact(origin):
            decisions[name] = _rebuild("source_changed")
        else:
            decisions[name] = {"action": "retained", "base": base["id"]}
    for table in plan["targets"]:
        decision = decisions[table["name"]]
        if decision["action"] == "retained":
            decision["foreign_recheck"] = _recheck(table, targets, prior, decisions)
    removed = sorted(set(prior) - set(targets))
    retained = [name for name, value in decisions.items() if value["action"] == "retained"]
    rebuilt = [name for name, value in decisions.items() if value["action"] == "rebuilt"]
    return {"decisions": decisions, "retained": retained, "rebuilt": rebuilt, "removed": removed}


def _rebuild(cause):
    return {"action": "rebuilt", "cause": cause}


def _recheck(table, targets, prior, decisions):
    """List parents whose referenced key values are not proven identical to the base.

    A retained parent keeps exactly the base's rows, so its keys cannot move.  A
    rebuilt parent can move keys when its source facts changed (rebuild cause
    ``source_changed``) or when its referenced key projection differs from the
    base.  Either way the untouched child must re-validate its declared
    foreign keys against the freshly built parent.
    """
    if not table["foreign"]:
        return {"required": False, "reason": "no_references", "parents": []}
    parents, reasons = [], set()
    for ref in table["foreign"]:
        name = ref["table"]
        before = prior.get(name)
        parent = decisions.get(name)
        if before is None or parent is None:
            parents.append(name)
            reasons.add("parent_absent_from_base")
            continue
        if parent["action"] == "rebuilt":
            if before["key_scope_sha256"] != key_scope_digest(targets[name]):
                parents.append(name)
                reasons.add("parent_key_projection")
            elif parent["cause"] == "source_changed":
                parents.append(name)
                reasons.add("parent_source_changed")
    if not parents:
        return {"required": False, "reason": "parents_unchanged", "parents": []}
    return {"required": True, "reason": "+".join(sorted(reasons)), "parents": parents}


def requires_recheck(decision):
    return decision["action"] == "retained" and decision["foreign_recheck"]["required"]


def check_recheck(target, decision, name):
    """Re-run the declared foreign keys of a retained child; raise like a rebuild would."""
    findings = [{"table": row[0], "rowid": row[1], "parent": row[2], "reference": row[3]}
                for row in target.execute(f"PRAGMA foreign_key_check({quote(name)})").fetchmany(11)]
    require(not findings, "foreign_key", "留用子表在新的父键投影下出现悬空引用。",
            details={"table": name, "parents": decision["foreign_recheck"]["parents"],
                     "findings": findings})
