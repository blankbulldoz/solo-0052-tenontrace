from .documents import certificate, inspect, supported
from .errors import require
from .records import identifier, wanted
from .wire import encode


def seal(store, rehearsal):
    entry = store.rehearsal(rehearsal)
    receipt = entry["receipt"]
    supported("receipt", receipt)
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
    supported("plan", store.blueprint(entry["blueprint"])["plan"])
    candidate = receipt["candidate"]
    store.image(candidate)
    document = certificate(rehearsal, entry["blueprint"], receipt)
    with store.control.connection(write=True) as db:
        db.execute("INSERT OR IGNORE INTO imprint(rehearsal,checksum,certificate) VALUES (?,?,?)",
                   (rehearsal, candidate, encode(document)))
        return inspect(wanted(db, "SELECT * FROM imprint WHERE rehearsal=?", (rehearsal,)))


def view(store, number):
    with store.control.connection() as db:
        row = wanted(db, "SELECT * FROM imprint WHERE id=?", (identifier(number),))
    return inspect(row)
