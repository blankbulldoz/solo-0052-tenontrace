from . import blueprints, cartridges, equivalents, imprints, lanes, rehearsal, receipts, sample_data
from .errors import DomainError, require
from .shapes import object_fields
from .wire import pretty


def number(part):
    require(part.isascii() and part.isdecimal() and len(part) <= 19, "record_id", "需要记录编号。")
    return int(part)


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
            aliases = (equivalents.view(store, blueprint["id"])
                       if store.alias_history(blueprint["id"]) else None)
            return {**blueprint, "plan_text": pretty(blueprint["plan"]), "aliases": aliases}
        case ["blueprints", item, "aliases"]:
            return equivalents.view(store, number(item))
        case ["blueprints", item, "aliases", "resolve"]:
            return equivalents.ask(store, {**query, "blueprint": [str(number(item))]})
        case ["aliases", "resolve"]:
            return equivalents.ask(store, query)
        case ["rehearsals", "compare"]:
            left = store.rehearsal(number(query.get("left", [""])[0]))
            right = store.rehearsal(number(query.get("right", [""])[0]))
            return receipts.compare(left["receipt"], right["receipt"])
        case ["rehearsals", item]:
            return store.rehearsal(number(item))
        case ["rehearsals", item, "aliases"]:
            return equivalents.held(store, "rehearsal", number(item))
        case ["imprints", item]:
            return imprints.view(store, number(item))
        case ["imprints", item, "aliases"]:
            return equivalents.held(store, "imprint", number(item))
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
        case ["example", "aliases"]:
            object_fields(body(), ())
            return sample_data.load_alias_example(store)
        case ["cartridges"]:
            data = body(binary=True)
            return cartridges.register(store, headers.get("X-Tenon-Title", "SQLite 快照"), data)
        case ["blueprints"]:
            return blueprints.prepare(store, body())
        case ["blueprints", item, "rehearse"]:
            object_fields(body(), ())
            return rehearsal.execute(store, number(item))
        case ["rehearsals", item, "seal"]:
            object_fields(body(), ())
            return imprints.seal(store, number(item))
        case ["blueprints", item, "aliases", "retire"]:
            return equivalents.retire(store, number(item), body())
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
