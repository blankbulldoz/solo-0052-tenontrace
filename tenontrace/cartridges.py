from .bounds import MAX_SAMPLE_ROWS, SAMPLE_ROWS
from .catalog import catalog
from .engine import image_connection
from .errors import require
from .integrity import verify_integrity
from .names import label
from .rows import page
from .shapes import page_size
from .wire import digest


def inspect_image(data):
    with image_connection(data) as db:
        facts = catalog(db)
        verify_integrity(db)
    return facts


def register(store, title, data):
    title = label(title)
    checksum = digest(data)
    found = store.maybe_cartridge(checksum)
    if found is not None:
        return found
    return store.add_cartridge(checksum, title, data, inspect_image(data))


def table_of(item, table):
    fact = next((entry for entry in item["catalog"]["tables"] if entry["name"] == table), None)
    require(fact is not None, "unknown_table", "来源不存在该表。", table=table)
    return fact


def preview(store, checksum, table, *, size=None, cursor=None):
    item = store.cartridge(checksum)
    fact = table_of(item, table)
    limit = page_size(size, SAMPLE_ROWS, MAX_SAMPLE_ROWS)
    with image_connection(store.image(checksum)) as db:
        result = page(db, fact, checksum, size=limit, cursor=cursor)
    result["availability"] = locations(store, checksum, table)
    return result


def locations(store, checksum, table):
    """把来源与表写进可直接分享的链接；打开链接时不依赖页面当前的选中项。"""
    return {
        "source": checksum,
        "table": table,
        "endpoint": f"/api/cartridges/{checksum}/rows/{table}",
        "page": f"/#cartridge={checksum}&table={table}",
        "image": f"/api/cartridges/{checksum}/image",
    }
