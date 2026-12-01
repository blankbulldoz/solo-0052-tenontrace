from .errors import require
from .wire import digest, encode


def receipt(plan, evidence, *, image=None, error=None, status=None):
    if status is None:
        status = "blocked" if error is not None else "passed"
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": status, "error": error,
              "candidate": None if image is None else digest(image)}
    return result


def acknowledge(plan, status):
    return receipt(plan, [], status=status)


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
