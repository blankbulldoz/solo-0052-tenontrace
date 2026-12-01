from .errors import DomainError, require
from .records import identifier, wanted
from .wire import digest, encode


def seal(store, rehearsal):
    entry = store.rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
    budget = store.current_budget()
    stamped = receipt.get("budget")
    if (stamped is None) != (budget is None) or (budget is not None and stamped["digest"] != budget["digest"]):
        raise DomainError("budget_version", "预算版本已变化，请按当前预算重新演练并核对损失。", status=409)
    losses = receipt.get("losses")
    if losses and (losses["totals"]["field_values"] or losses["totals"]["rows"]):
        version = budget["digest"] if budget else ""
        require(store.approved(entry["blueprint"], version, digest(encode(losses).encode())),
                "loss_approval", "损失未获确认，或确认后来源、方案、预算已变化，请重新核对。")
    candidate = receipt["candidate"]
    store.image(candidate)
    certificate = {"format": 1, "rehearsal": rehearsal, "blueprint": entry["blueprint"], **receipt}
    certificate["certificate_sha256"] = digest(encode(certificate).encode())
    with store.control.connection(write=True) as db:
        db.execute("INSERT OR IGNORE INTO imprint(rehearsal,checksum,certificate) VALUES (?,?,?)",
                   (rehearsal, candidate, encode(certificate)))
        return wanted(db, "SELECT * FROM imprint WHERE rehearsal=?", (rehearsal,))


def view(store, number):
    with store.control.connection() as db:
        return wanted(db, "SELECT * FROM imprint WHERE id=?", (identifier(number),))
