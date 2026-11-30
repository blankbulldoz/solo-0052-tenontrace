"""垂直拆表演练的服务层：登记来源、运行演练、封存门禁。

封存规则与普通演练一致：只有状态为 ``passed``、拼回逐键逐值等价且
没有孤立扩展行/连接倍增的候选才能封存；阻塞凭证的 candidate 为空，
任何封存尝试都会被拒绝。
"""
from .cartridges import register
from .errors import DomainError, require
from .records import identifier
from .split_cartridge import SPLIT_SOURCE_TITLE, split_example
from .split_rehearsal import build_candidate
from .wire import digest, encode


def load_split_source(store):
    """登记（或复用）拆表样例来源，返回 cartridge 记录。"""
    data, _ = split_example()
    return register(store, SPLIT_SOURCE_TITLE, data)


def _receipt(plan, summary, *, error=None):
    status = "blocked" if error is not None else "passed"
    return {
        "kind": "vertical_split",
        "source": plan["source"],
        "mode": plan["mode"],
        "plan_sha256": digest(encode(plan).encode()),
        "status": status,
        "error": error,
        "candidate": None if error is not None else summary["candidate_sha256"],
        "summary": None if error is not None else summary,
    }


def run(store, plan, *, inject=None):
    """运行一次拆表演练；失败也持久化阻塞凭证，但不保存候选。"""
    cartridge = store.cartridge(plan["source"])
    source_bytes = store.image(plan["source"])
    try:
        data, summary = build_candidate(source_bytes, plan, cartridge["catalog"], inject=inject)
    except DomainError as exc:
        receipt = _receipt(plan, None, error=exc.payload())
        return store.add_split_rehearsal(plan["source"], plan["mode"], receipt, None)
    receipt = _receipt(plan, summary)
    return store.add_split_rehearsal(plan["source"], plan["mode"], receipt, data)


def seal(store, rehearsal_id):
    """封存通过的拆表候选；阻塞或含孤立/倍增的凭证一律拒绝。"""
    entry = store.split_rehearsal(identifier(rehearsal_id))
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "split_seal_blocked", "拆表演练未通过或存在孤立/倍增，禁止封存。")
    summary = receipt["summary"]
    require(summary is not None and summary["reconciliation"]["identical"]
            and not summary["checks"]["orphans"] and not summary["checks"]["multiplication"],
            "split_seal_blocked", "拼回不等价或连接检查未通过，禁止封存。")
    checksum = receipt["candidate"]
    store.image(checksum)
    certificate = {
        "format": 1, "kind": "vertical_split", "split_rehearsal": entry["id"],
        "source": entry["source"], "mode": entry["mode"], **receipt,
    }
    certificate["certificate_sha256"] = digest(encode(certificate).encode())
    return store.add_split_imprint(entry["id"], checksum, certificate)


def view(store, rehearsal_id):
    entry = store.split_rehearsal(identifier(rehearsal_id))
    imprint = store.split_imprint_for(entry["id"])
    return {"rehearsal": entry, "imprint": imprint}


def compare_modes(store, source_digest):
    """同一来源上比较保留全部扩展行与稀疏落表的结果。"""
    from .split_plan import DENSE, SPARSE, split_plan
    dense = run(store, split_plan(source_digest, mode=DENSE))
    sparse = run(store, split_plan(source_digest, mode=SPARSE))
    d, s = dense["receipt"], sparse["receipt"]
    return {
        "dense_rehearsal": dense["id"],
        "sparse_rehearsal": sparse["id"],
        "dense": _mode_view(d),
        "sparse": _mode_view(s),
        "extension_rows_saved": d["summary"]["extension_rows"] - s["summary"]["extension_rows"],
        "reconciliation_equivalent": (
            d["summary"]["reconciliation"]["identical"]
            and s["summary"]["reconciliation"]["identical"]
            and d["summary"]["reconciliation"]["matched_keys"]
            == s["summary"]["reconciliation"]["matched_keys"]),
    }


def _mode_view(receipt):
    summary = receipt["summary"]
    return {
        "status": receipt["status"],
        "main_rows": summary["main_rows"],
        "extension_rows": summary["extension_rows"],
        "intake_rows": summary["intake_rows"],
        "omittable_keys": summary["sparsity"]["omittable_keys"],
        "required_keys": summary["sparsity"]["required_keys"],
        "candidate": receipt["candidate"],
    }
