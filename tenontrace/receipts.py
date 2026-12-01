from .errors import require
from .wire import digest, encode


def receipt(plan, evidence, aliases, *, image=None, error=None):
    converged, folded = {}, {}
    for table in evidence:
        for columns, rows in (table.get("converged") or {}).items():
            converged[f"{table['table']}.{columns}"] = rows
        for columns, rows in (table.get("folded") or {}).items():
            folded[f"{table['table']}.{columns}"] = rows
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "aliases": {"generation": aliases["generation"],
                          "entries": [{key: value for key, value in entry.items() if key != "evidence"}
                                      for entry in aliases["entries"]],
                          "converged": converged, "folded": folded},
              "status": "blocked" if error is not None else "passed", "error": error,
              "candidate": None if image is None else digest(image)}
    return result


def compare(left, right):
    require(left["status"] == right["status"] == "passed", "comparison_blocked", "只能比较两个通过的演练。")
    before = {table["table"]: table for table in left["tables"]}
    after = {table["table"]: table for table in right["tables"]}
    changes = []
    for name in sorted(before.keys() | after.keys()):
        a, b = before.get(name), after.get(name)
        if a is None or b is None:
            state = "added" if a is None else "removed"
        elif a == b:
            state = "equal"
        else:
            state = "changed"
        changes.append({"table": name, "state": state, "left": a, "right": b})
    alias_change = {"left": left["aliases"]["generation"], "right": right["aliases"]["generation"]}
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "aliases": alias_change, "tables": changes}
