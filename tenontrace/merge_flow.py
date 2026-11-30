"""双厂合并工作流门面：冻结计划、演练（含裁决）、封存。

封存门禁与单源演练一致：只有 sealable 的通过演练可以封存，封存绑定候选
字节摘要与两个原库身份；阻塞（跨厂存根缺失、旧引用未裁决）只登记凭证。
"""
from .errors import DomainError, require
from .merge_engine import build_candidate, merge_receipt
from .merge_plans import prepare_merge
from .records import identifier
from .wire import digest, encode


def freeze(store, payload):
    plan = prepare_merge(store, payload)
    return store.add_merge_plan(plan)


def rehearse(store, merge_plan, payload):
    entry = store.merge_plan(merge_plan)
    plan = entry["plan"]
    raw = payload.get("adjudication", {}) if payload else {}
    require(isinstance(raw, dict), "adjudication", "裁决须为 {piece_id: mill} 对象。")
    adjudication = {}
    for key, mill in raw.items():
        require(isinstance(key, str) and key.isascii() and key.isdecimal(),
                "adjudication", "裁决键须为铸件编号字符串。", key=key)
        require(mill in {s["role"] for s in plan["sources"]},
                "adjudication", "裁决厂标记不在来源角色内。", mill=mill)
        adjudication[int(key)] = mill
    try:
        data, report = build_candidate(store, plan, adjudication=adjudication)
    except DomainError as exc:
        receipt = merge_receipt(plan, {"sealable": False}, error={"stage": "build", **exc.payload()})
        return store.add_merge_rehearsal(entry["id"], receipt, None)
    receipt = merge_receipt(plan, report, image=data)
    return store.add_merge_rehearsal(entry["id"], receipt, data)


def seal(store, rehearsal):
    entry = store.merge_rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有可封存的通过合并演练可以封存。")
    candidate = receipt["candidate"]
    store.image(candidate)
    certificate = {
        "format": 1,
        "kind": "dual_mill_merge",
        "rehearsal": rehearsal,
        "merge_plan": entry["merge_plan"],
        "sources": receipt["sources"],
        "source_identities": receipt["source_identities"],
        "candidate": candidate,
        "plan_sha256": receipt["plan_sha256"],
    }
    certificate["certificate_sha256"] = digest(encode(certificate).encode())
    return store.add_merge_imprint(rehearsal, candidate, certificate)


def view_imprint(store, number):
    return store.merge_imprint(identifier(number))


def candidates(store, rehearsal):
    """返回一条演练里每条引用实际绑到哪一行，以及待裁决条目。"""
    entry = store.merge_rehearsal(rehearsal)
    rows = entry["receipt"]["references"]
    return {
        "rehearsal": entry["id"],
        "resolved": [r for r in rows if r["status"] == "resolved"],
        "ambiguous": [r for r in rows if r["status"] == "ambiguous"],
        "missing_stub": [r for r in rows if r["status"] == "missing_stub"],
    }
