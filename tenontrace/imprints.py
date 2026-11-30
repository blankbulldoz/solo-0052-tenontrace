from .errors import require
from .records import identifier, wanted
from .wire import digest, encode


def open_waivers(receipt):
    guarantees = receipt.get("guarantees") or {}
    return [entry for table in guarantees.get("tables", []) for entry in table.get("waived", [])]


def seal(store, rehearsal):
    entry = store.rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
    waivers = open_waivers(receipt)
    require(not waivers, "seal_waived_guarantee",
            "候选仍带放弃的旧结构保证，发布前须先在计划中消除或改走外部承接。",
            details={"waivers": waivers})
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
