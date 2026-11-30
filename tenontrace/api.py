from . import blueprints, cartridges, imprints, lanes, merge_flow, merge_sources, rehearsal, receipts, sample_data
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
        case ["imprints", item]:
            return imprints.view(store, number(item))
        case ["imprints", item, "image"]:
            return download(store, imprints.view(store, number(item))["checksum"])
        case ["lanes", lane]:
            return lanes.history(store, lane)
        case ["lanes", lane, "image"]:
            return download(store, lanes.history(store, lane)["lane"]["active"])
        case ["merge", "rehearsals", item]:
            return store.merge_rehearsal(number(item))
        case ["merge", "rehearsals", item, "candidates"]:
            return merge_flow.candidates(store, number(item))
        case ["merge", "imprints", item]:
            return merge_flow.view_imprint(store, number(item))
        case ["merge", "imprints", item, "image"]:
            return download(store, merge_flow.view_imprint(store, number(item))["checksum"])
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
        case ["merge", "example"]:
            object_fields(body(), ())
            return load_merge_example(store)
        case ["merge", "plans"]:
            return merge_flow.freeze(store, body())
        case ["merge", "plans", item, "rehearse"]:
            return merge_flow.rehearse(store, number(item), body())
        case ["merge", "rehearsals", item, "seal"]:
            object_fields(body(), ())
            return merge_flow.seal(store, number(item))
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def load_merge_example(store):
    from .cartridges import register
    alpha = register(store, "甲厂快照", merge_sources.alpha_image())
    beta = register(store, "乙厂快照", merge_sources.beta_image())
    return {"cartridges": {"alpha": alpha["digest"], "beta": beta["digest"]},
            "blueprint": merge_blueprint(alpha["digest"], beta["digest"])}


def merge_blueprint(alpha_digest, beta_digest):
    heat_sources = [
        {"cartridge": alpha_digest, "table": "furnace"},
        {"cartridge": beta_digest, "table": "furnace"},
    ]
    piece_sources = [
        {"cartridge": alpha_digest, "table": "cast_piece"},
        {"cartridge": beta_digest, "table": "cast_piece"},
    ]
    return {
        "title": "双厂炉格与铸件合并",
        "sources": [
            {"cartridge": alpha_digest, "role": "alpha"},
            {"cartridge": beta_digest, "role": "beta"},
        ],
        "targets": [
            {"name": "heat_cell", "key": ["mill", "cell", "slot"], "sources": heat_sources, "columns": [
                {"name": "mill", "kind": "TEXT", "from": {"column": "mill"}},
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "slot", "kind": "INTEGER", "from": {"column": "slot"}},
                {"name": "label", "kind": "TEXT", "from": {"column": "label"}}]},
            {"name": "cast_piece", "key": ["piece_id", "mill"], "sources": piece_sources, "columns": [
                {"name": "piece_id", "kind": "INTEGER", "from": {"column": "piece_id"}},
                {"name": "mill", "kind": "TEXT", "from": {"column": "mill"}},
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "slot", "kind": "INTEGER", "from": {"column": "slot"}},
                {"name": "ref_mill", "kind": "TEXT", "from": {"column": "ref_mill"}},
                {"name": "mark", "kind": "TEXT", "from": {"column": "mark"}}],
             "foreign": [{"columns": ["mill", "cell", "slot"], "table": "heat_cell",
                          "references": ["mill", "cell", "slot"]}]},
        ],
        "references": [
            {"table": "cast_piece", "columns": ["ref_mill", "cell", "slot"], "target": "heat_cell",
             "references": ["mill", "cell", "slot"],
             "legacy": {"when": "null_mill", "then": "adjudicate"}},
        ],
    }


def download(store, identity):
    return identity, store.image(identity)
