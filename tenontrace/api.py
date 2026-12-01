from . import blueprints, cartridges, imprints, lanes, rehearsal, receipts, sample_data, silentdrift
from .errors import DomainError, require
from .shapes import object_fields, array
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
        case _:
            raise DomainError("endpoint", "此读取入口不存在。", status=404)


def post(store, parts, body, headers):
    match parts:
        case ["example"]:
            object_fields(body(), ())
            return sample_data.load_example(store)
        case ["verify", "types"]:
            return verify_report(store, body())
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
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def verify_report(store, payload):
    """运行生成式类型校验；选择对照时只返回该条证据。"""
    object_fields(payload, (), ("seed", "controls"))
    seed = payload.get("seed", 1)
    require(type(seed) is int and 0 <= seed < 100000, "seed", "种子须为非负整数。")
    controls = array(payload.get("controls", []), 0, len(silentdrift.CONTROLS))
    for item in controls:
        require(item in silentdrift.CONTROLS, "control", "未知对照。", control=item)
    if not controls:
        return silentdrift.verify(store, seed, store.image)
    sample_data = silentdrift.sample(seed)
    cartridge = silentdrift.register_existing(store, sample_data)
    plan = blueprints.prepare(store, {**sample_data["plan"], "source": cartridge["digest"]})["plan"]
    facts = silentdrift.source_facts(sample_data["image"], sample_data["tables"])
    expected = silentdrift.oracle(plan, facts)
    baseline = silentdrift.baseline_image(plan, expected)
    result = silentdrift.run(store, sample_data, store.image, controls_enabled=False)
    result["controls"] = silentdrift.controls_for(plan, facts, expected, baseline, cartridge["digest"],
                                                  names=controls)
    return result


def download(store, identity):
    return identity, store.image(identity)
