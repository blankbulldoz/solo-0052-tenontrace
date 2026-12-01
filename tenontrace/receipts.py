from .errors import require
from .wire import digest, encode


def receipt(plan, evidence, *, image=None, error=None, reuse=None):
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": "blocked" if error is not None else "passed", "error": error,
              "candidate": None if image is None else digest(image),
              "reuse": reuse}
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
    sides = [(left.get("reuse") or {}).get("tables") or [], (right.get("reuse") or {}).get("tables") or []]
    shared = before.keys() == after.keys()
    reused = sorted({item["table"] for side in sides for item in side if item["action"] == "retained"})
    rechecked = sorted({item["table"] for side in sides for item in side
                        if item["action"] == "retained" and item.get("foreign_recheck") == "rechecked"})
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "same_keys": shared
                         and all(before[name].get("key_sha256") == after[name].get("key_sha256") for name in before),
            "same_fingerprints": shared
                         and all(before[name].get("content_sha256") == after[name].get("content_sha256") for name in before),
            "same_foreign": shared
                         and all(before[name].get("foreign_keys") == after[name].get("foreign_keys") for name in before),
            "reused": reused, "rechecked": rechecked,
            "tables": changes}
