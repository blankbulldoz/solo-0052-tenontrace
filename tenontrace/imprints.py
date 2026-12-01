from .errors import require
from .records import identifier, wanted
from .wire import digest, encode


def seal(store, rehearsal):
    entry = store.rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
    candidate = receipt["candidate"]
    store.image(candidate)
    plan = store.blueprint(entry["blueprint"])["plan"]
    certificate = {"format": 2, "rehearsal": rehearsal, "blueprint": entry["blueprint"],
                   "plan": plan, **receipt}
    certificate["certificate_sha256"] = digest(encode(certificate).encode())
    with store.control.connection(write=True) as db:
        db.execute("INSERT OR IGNORE INTO imprint(rehearsal,checksum,certificate) VALUES (?,?,?)",
                   (rehearsal, candidate, encode(certificate)))
        return wanted(db, "SELECT * FROM imprint WHERE rehearsal=?", (rehearsal,))


def view(store, number):
    with store.control.connection() as db:
        return wanted(db, "SELECT * FROM imprint WHERE id=?", (identifier(number),))
