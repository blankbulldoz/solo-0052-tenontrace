from . import blueprints, capacity, cartridges, forecast, imprints, lanes, rehearsal, receipts, sample_data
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
            return {**blueprint, "plan_text": pretty(blueprint["plan"])}
        case ["rehearsals", "compare"]:
            left = store.rehearsal(number(query.get("left", [""])[0]))
            right = store.rehearsal(number(query.get("right", [""])[0]))
            return receipts.compare(left["receipt"], right["receipt"])
        case ["rehearsals", item]:
            return store.rehearsal(number(item))
        case ["capacity"]:
            return {"fixtures": [{"kind": kind, "name": spec["name"]}
                                 for kind, spec in capacity.FIXTURES.items()]}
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
            return cartridges.register(store, headers.get("X-Tenon-Title", "SQLite 快照"), data)
        case ["blueprints"]:
            return blueprints.prepare(store, body())
        case ["blueprints", item, "rehearse"]:
            return rehearsal.execute(store, number(item), forecast.budget_of(body()))
        case ["blueprints", item, "preflight"]:
            return forecast.check(store, number(item), body())
        case ["capacity", "load"]:
            return load_fixture(store, body())
        case ["capacity", "calibrate"]:
            payload = body()
            object_fields(payload, (), ("fixtures",))
            kinds = payload.get("fixtures") or list(capacity.FIXTURES)
            require(isinstance(kinds, list) and kinds and all(kind in capacity.FIXTURES for kind in kinds),
                    "capacity_fixture", "校准只接受已定义的源库种类。", kinds=list(capacity.FIXTURES))
            return capacity.calibrate(tuple(kinds))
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


def load_fixture(store, payload):
    object_fields(payload, ("kind",))
    kind = payload["kind"]
    require(kind in capacity.FIXTURES, "capacity_fixture", "未知的校准源库。", kinds=list(capacity.FIXTURES))
    data, plan, facts = capacity.fixture(kind)
    title = capacity.FIXTURES[kind]["name"]
    cartridge = cartridges.register(store, title, data)
    source = cartridge["digest"]
    plan = {**plan, "source": source}
    entry = blueprints.prepare(store, plan)
    return {"fixture": kind, "cartridge": cartridge, "blueprint": entry}


def download(store, identity):
    return identity, store.image(identity)
