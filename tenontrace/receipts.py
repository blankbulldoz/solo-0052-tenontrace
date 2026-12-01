from .errors import require
from .wire import digest, encode


def receipt(plan, evidence, *, image=None, error=None):
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": "blocked" if error is not None else "passed", "error": error,
              "candidate": None if image is None else digest(image)}
    return result


def fill_summary(receipt):
    return [{"table": table["table"], **fill} for table in receipt.get("tables", []) for fill in table.get("fills", [])]


CONTENT = ("rows", "content_sha256", "schema_sha256")


def content(table):
    return None if table is None else {key: table.get(key) for key in CONTENT}


def provenance(left, right):
    if left is None or right is None:
        return "unavailable"
    return "equal" if left.get("fills") == right.get("fills") else "different"


def compare(left, right):
    require(left["status"] == right["status"] == "passed", "comparison_blocked", "只能比较两个通过的演练。")
    before = {table["table"]: table for table in left["tables"]}
    after = {table["table"]: table for table in right["tables"]}
    changes = []
    for name in sorted(before.keys() | after.keys()):
        a, b = before.get(name), after.get(name)
        if a is None or b is None:
            state = "added" if a is None else "removed"
        elif content(a) != content(b):
            state = "changed"
        else:
            state = "equal"
        changes.append({"table": name, "state": state, "left": a, "right": b,
                        "provenance": provenance(a, b)})
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "tables": changes}
