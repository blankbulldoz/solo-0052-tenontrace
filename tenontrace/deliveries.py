from .catalog import catalog
from .engine import image_connection
from .errors import DomainError, require
from .integrity import verify_integrity
from .names import label
from .shapes import object_fields
from .wire import digest


def inspect_image(data):
    with image_connection(data) as db:
        facts = catalog(db)
        verify_integrity(db)
    return facts


def note_value(raw):
    note = raw.strip() if isinstance(raw, str) else ""
    require(len(note) <= 200, "delivery_note", "批次备注长度至多 200 字符。")
    return note


def title_value(raw, fallback):
    if not isinstance(raw, str) or not raw.strip():
        return fallback
    try:
        return label(raw)
    except DomainError as exc:
        if exc.code != "label":
            raise
        return fallback


def register(store, title, data, previous=None, note=""):
    """Record one supplier delivery against an image that stays content-addressed."""
    title = label(title)
    note = note_value(note)
    checksum = digest(data)
    if previous is not None:
        prior = store.delivery(previous)
        checksum = prior["digest"]
        require(digest(data) == checksum, "image_identity", "重新登记的字节须与原镜像一致。")
    found = store.maybe_cartridge(checksum)
    if found is None:
        found = store.add_cartridge(checksum, title, data, inspect_image(data))
    delivery = store.add_delivery(found["digest"], title, previous, note)
    return envelope(store, delivery)


def envelope(store, delivery):
    cartridge = store.cartridge(delivery["digest"])
    return {
        "delivery": delivery,
        "digest": cartridge["digest"],
        "title": cartridge["title"],
        "catalog": cartridge["catalog"],
        "shared_count": len(store.deliveries_for_digest(cartridge["digest"])),
        "lineage": lineage(store, delivery["id"]),
    }


def lineage(store, identity):
    chain = store.delivery_chain(identity)
    current_digest = chain[-1]["digest"]
    ordered = []
    for index, entry in enumerate(chain):
        ordered.append({
            "delivery": entry["id"],
            "digest": entry["digest"],
            "title": entry["title"],
            "note": entry["note"],
            "previous": entry["previous"],
            "created": entry["created"],
            "first": index == 0,
            "same_image": entry["digest"] == current_digest,
        })
    return {"current": chain[-1]["id"], "steps": ordered}


def view(store, identity):
    return envelope(store, store.delivery(identity))


def history(store):
    entries = store.deliveries()
    return {"deliveries": entries, "images": image_groups(entries)}


def image_groups(entries):
    groups = {}
    for entry in entries:
        groups.setdefault(entry["digest"], []).append(entry["id"])
    return [{"digest": value, "deliveries": sorted(ids), "shared": len(ids) > 1}
            for value, ids in sorted(groups.items(), key=lambda item: max(item[1]), reverse=True)]


def re_register(store, payload):
    object_fields(payload, ("delivery",), ("title", "note"))
    prior = store.delivery(payload["delivery"])
    data = store.image(prior["digest"])
    title = title_value(payload.get("title"), prior["title"])
    return register(store, title, data, previous=prior["id"], note=note_value(payload.get("note", "")))
