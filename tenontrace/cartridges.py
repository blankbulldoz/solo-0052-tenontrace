from .catalog import catalog
from .engine import image_connection
from .errors import require
from .integrity import verify_integrity
from .names import label
from .rows import sample
from .wire import digest


def inspect_image(data):
    with image_connection(data) as db:
        facts = catalog(db)
        verify_integrity(db)
    return facts


def register(store, title, data):
    title = label(title)
    checksum = digest(data)
    found = store.artifacts.maybe_cartridge(checksum)
    if found is not None:
        return found
    return store.artifacts.add_cartridge(checksum, title, data, inspect_image(data))


def preview(store, checksum, table):
    item = store.artifacts.cartridge(checksum)
    fact = next((entry for entry in item["catalog"]["tables"] if entry["name"] == table), None)
    require(fact is not None, "unknown_table", "来源不存在该表。", table=table)
    with image_connection(store.artifacts.image(checksum)) as db:
        return sample(db, fact)
