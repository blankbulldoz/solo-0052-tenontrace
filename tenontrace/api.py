from . import blueprints, cartridges, deliveries, imprints, lanes, rehearsal, receipts, sample_data
from .errors import DomainError, require
from .shapes import object_fields
from .wire import pretty


def number(part):
    require(part.isascii() and part.isdecimal() and len(part) <= 19, "record_id", "需要记录编号。")
    return int(part)


def header_text(headers, name, fallback):
    if name not in headers:
        return fallback
    value = headers.get(name)
    require(value.isascii(), "header_text", "请求头仅接受 ASCII 文本，中文备注请改用重新登记接口。", header=name)
    return value


def get(store, parts, query):
    match parts:
        case ["workspace"]:
            return store.overview()
        case ["deliveries"]:
            return deliveries.history(store)
        case ["deliveries", item]:
            return deliveries.view(store, number(item))
        case ["cartridges", identity]:
            cartridge = store.cartridge(identity)
            entries = store.deliveries_for_digest(identity)
            require(entries, "not_found", "记录不存在。", status=404)
            return {**cartridge,
                    "deliveries": entries,
                    "lineage": deliveries.lineage(store, entries[0]["id"])}
        case ["cartridges", identity, "rows", table]:
            return cartridges.preview(store, identity, table)
        case ["cartridges", identity, "image"]:
            return download(store, store.cartridge(identity)["digest"])
        case ["blueprints", item]:
            blueprint = store.blueprint(number(item))
            entries = store.deliveries_for_digest(blueprint["source"])
            return {**blueprint, "plan_text": pretty(blueprint["plan"]),
                    "lineage": deliveries.lineage(store, max(entry["id"] for entry in entries))}
        case ["rehearsals", "compare"]:
            left = store.rehearsal(number(query.get("left", [""])[0]))
            right = store.rehearsal(number(query.get("right", [""])[0]))
            return receipts.compare(left["receipt"], right["receipt"])
        case ["rehearsals", item]:
            return store.rehearsal(number(item))
        case ["imprints", item]:
            return imprints.view(store, number(item))
        case ["imprints", item, "image"]:
            return download(store, imprints.view(store, number(item))["checksum"])
        case ["lanes", lane]:
            return lanes.history(store, lane)
        case ["lanes", lane, "image"]:
            return download(store, lanes.history(store, lane)["lane"]["active"])
        case _:
            raise DomainError("endpoint", "此读取入口不存在。", status=404)


def post(store, parts, body, headers):
    match parts:
        case ["example"]:
            object_fields(body(), ())
            return sample_data.load_example(store)
        case ["cartridges"]:
            data = body(binary=True)
            title = header_text(headers, "X-Tenon-Title", "SQLite 快照")
            note = header_text(headers, "X-Tenon-Note", "")
            return cartridges.register(store, title, data, note=note)
        case ["deliveries"]:
            return deliveries.re_register(store, body())
        case ["blueprints"]:
            return blueprints.prepare(store, body())
        case ["blueprints", item, "rehearse"]:
            object_fields(body(), ())
            return rehearsal.execute(store, number(item))
        case ["rehearsals", item, "seal"]:
            object_fields(body(), ())
            return imprints.seal(store, number(item))
        case ["lanes"]:
            return lanes.create(store, body())
        case ["lanes", lane, "activate"]:
            return lanes.activate(store, lane, body())
        case ["lanes", lane, "rollback"]:
            return lanes.rollback(store, lane, body())
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def download(store, identity):
    return identity, store.image(identity)
