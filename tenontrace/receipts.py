from .errors import require
from .wire import digest, encode, scalar


def receipt(plan, evidence, *, image=None, error=None, companion=None):
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": "blocked" if error is not None else "passed", "error": error,
              "candidate": None if image is None else digest(image),
              "companion": companion or []}
    return result


def restore(companion, table, column, key, integer):
    wanted = [scalar(value) for value in key]
    for entry in companion:
        if entry["table"] == table and entry["column"] == column and entry["key"] == wanted:
            return entry["text"]
    return str(integer)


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
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "tables": changes}
