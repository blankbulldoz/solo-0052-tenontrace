from . import deliveries
from .engine import image_connection
from .errors import require
from .rows import sample


def inspect_image(data):
    return deliveries.inspect_image(data)


def register(store, title, data, previous=None, note=""):
    """Backwards-compatible upload entry: always opens a delivery record."""
    return deliveries.register(store, title, data, previous=previous, note=note)


def preview(store, checksum, table):
    item = store.cartridge(checksum)
    fact = next((entry for entry in item["catalog"]["tables"] if entry["name"] == table), None)
    require(fact is not None, "unknown_table", "来源不存在该表。", table=table)
    with image_connection(store.image(checksum)) as db:
        return sample(db, fact)
