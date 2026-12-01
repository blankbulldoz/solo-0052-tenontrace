from .errors import require
from .wire import digest, encode

# Ordered stages reported on blocked rehearsals; the first stage with findings wins.
STAGE_ORDER = ("copy", "index", "integrity")
COPY_KINDS = {"cast", "cast_text", "cast_integer", "cast_real", "cast_range", "cast_precision",
              "required", "storage_class", "target_key", "scalar", "source_rows"}
STAGE_KINDS = {"copy": COPY_KINDS, "index": {"target_unique"},
               "integrity": {"foreign_key", "integrity"}}


def _stage(findings):
    for stage in STAGE_ORDER:
        if any(item["kind"] in STAGE_KINDS[stage] for item in findings["items"]):
            return stage
    return "copy"


def _summary_error(findings):
    if not findings["items"]:
        return None
    stage = _stage(findings)
    staged = [item for item in findings["items"] if item["kind"] in STAGE_KINDS[stage]]
    first = staged[0] if staged else findings["items"][0]
    return {"stage": stage, "code": first["kind"],
            "message": f'演练在 {stage} 阶段发现 {findings["counts"]["fault"]} 项可独立确认问题、'
                       f'{findings["counts"]["contingent"]} 项随父行缺失出现的疑似孤立。',
            "details": {"finding": {"table": first["table"], "source": first["source"],
                                    "source_key": first["source_key"], "kind": first["kind"]},
                        "findings_sha256": findings["findings_sha256"]}}


def receipt(plan, evidence, *, image=None, findings=None):
    blocked = bool(findings and findings["items"])
    result = {"source": plan["source"], "plan_sha256": digest(encode(plan).encode()), "tables": evidence,
              "status": "blocked" if blocked else "passed",
              "error": _summary_error(findings) if blocked else None,
              "findings": findings,
              "candidate": None if blocked else digest(image)}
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
    return {"same_source": left["source"] == right["source"], "same_bytes": left["candidate"] == right["candidate"],
            "tables": changes}
