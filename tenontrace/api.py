from . import binding, blueprints, cartridges, imprints, lanes, rehearsal, receipts, sample_data
from .errors import DomainError, require
from .shapes import object_fields
from .wire import pretty


def number(part):
    require(part.isascii() and part.isdecimal() and len(part) <= 19, "record_id", "需要记录编号。")
    return int(part)


def declared_source(payload):
    require(isinstance(payload, dict), "object", "字段必须为 JSON 对象。")
    return payload.get("source")


def get(store, parts, query):
    match parts:
        case ["workspace"]:
            return store.overview()
        case ["cartridges", identity]:
            return store.cartridge(identity)
        case ["cartridges", identity, "rows", table]:
            return cartridges.preview(store, identity, table)
        case ["cartridges", identity, "image"]:
            return download(store, store.cartridge(identity)["digest"])
        case ["blueprints", item]:
            blueprint = store.blueprint(number(item))
            return {**blueprint, "plan_text": pretty(blueprint["plan"]),
                    "rehearsals": store.rehearsals_for(blueprint["id"])}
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
        case ["example", "mirror"]:
            object_fields(body(), ())
            return sample_data.load_mirror(store)
        case ["cartridges"]:
            data = body(binary=True)
            return cartridges.register(store, headers.get("X-Tenon-Title", "SQLite 快照"), data)
        case ["blueprints"]:
            payload = body()
            source = store.cartridge(declared_source(payload))
            binding.confirm(headers, source["digest"])
            return blueprints.prepare(store, payload)
        case ["blueprints", item, "rehearse"]:
            object_fields(body(), ())
            entry = store.blueprint(number(item))
            binding.confirm(headers, entry["source"])
            return rehearsal.execute(store, entry["id"])
        case ["rehearsals", item, "seal"]:
            object_fields(body(), ())
            entry = store.rehearsal(number(item))
            binding.confirm(headers, entry["source"])
            return imprints.seal(store, entry["id"])
        case ["lanes"]:
            payload = body()
            source = store.cartridge(declared_source(payload))
            binding.confirm(headers, source["digest"])
            return lanes.create(store, payload)
        case ["lanes", lane, "activate"]:
            payload = body()
            return lanes.activate(store, lane, payload)
        case ["lanes", lane, "rollback"]:
            payload = body()
            return lanes.rollback(store, lane, payload)
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def download(store, identity):
    return identity, store.image(identity)
