from . import blueprints, cartridges, imprints, lanes, rehearsal, receipts, sample_data
from . import split_service
from .errors import DomainError, require
from .shapes import object_fields
from .split_plan import DENSE, SPARSE, split_plan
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
        case ["imprints", item]:
            return imprints.view(store, number(item))
        case ["imprints", item, "image"]:
            return download(store, imprints.view(store, number(item))["checksum"])
        case ["lanes", lane]:
            return lanes.history(store, lane)
        case ["lanes", lane, "image"]:
            return download(store, lanes.history(store, lane)["lane"]["active"])
        case ["split", "rehearsals", item]:
            return split_service.view(store, number(item))
        case ["split", "imprints", item, "image"]:
            view = split_service.view(store, number(item))
            if view["imprint"] is None:
                raise DomainError("not_found", "该拆表凭证尚未封存。", status=404)
            return download(store, view["imprint"]["checksum"])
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
        case ["split", "example"]:
            object_fields(body(), ())
            return split_service.load_split_source(store)
        case ["split", "rehearse"]:
            payload = body()
            object_fields(payload, ("source",), ("mode", "inject"))
            mode = payload.get("mode", DENSE)
            require(mode in (DENSE, SPARSE), "split_mode", "拆表策略须为 dense 或 sparse。")
            inject = payload.get("inject")
            require(inject in (None, "orphan", "multiply"), "split_inject", "未知故障注入。")
            if store.maybe_cartridge(payload["source"]) is None:
                raise DomainError("not_found", "拆表来源未登记。", status=404)
            return split_service.run(store, split_plan(payload["source"], mode=mode), inject=inject)
        case ["split", "compare"]:
            payload = body()
            object_fields(payload, ("source",))
            if store.maybe_cartridge(payload["source"]) is None:
                raise DomainError("not_found", "拆表来源未登记。", status=404)
            return split_service.compare_modes(store, payload["source"])
        case ["split", "rehearsals", item, "seal"]:
            object_fields(body(), ())
            return split_service.seal(store, number(item))
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def download(store, identity):
    return identity, store.image(identity)
