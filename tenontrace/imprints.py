from .errors import DomainError, require
from .records import identifier, wanted
from .wire import digest, encode


def seal(store, rehearsal):
    entry = store.rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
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


def verify(store, number):
    entry = view(store, number)
    certificate = entry["certificate"]
    proof = {key: value for key, value in certificate.items() if key != "certificate_sha256"}
    if digest(encode(proof).encode()) != certificate.get("certificate_sha256"):
        raise DomainError("certificate_integrity", "封存证书的内容与登记摘要不匹配。", status=409,
                          details={"imprint": entry["id"]})
    bound = store.rehearsal(entry["rehearsal"])
    if (certificate.get("rehearsal") != entry["rehearsal"] or certificate.get("blueprint") != bound["blueprint"]
            or certificate.get("candidate") != entry["checksum"] or bound["candidate"] != entry["checksum"]
            or any(certificate.get(key) != value for key, value in bound["receipt"].items())):
        raise DomainError("certificate_binding", "封存证书与演练登记不一致。", status=409,
                          details={"imprint": entry["id"], "rehearsal": entry["rehearsal"]})
    store.image(entry["checksum"])
    return entry
