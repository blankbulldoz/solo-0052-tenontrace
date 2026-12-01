from . import blueprints, cartridges, imprints, lanes, recovery, rehearsal, receipts, sample_data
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
            return source_download(store, identity)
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
            imprint = imprints.view(store, number(item))
            return imprint["checksum"], recovery.guard(store, imprint, store.raw_image(imprint["checksum"]))
        case ["imprints", item, "repair", "image"]:
            imprint = imprints.view(store, number(item))
            return recovery.repaired_image(store, imprint)
        case ["imprints", item, "repair", "history"]:
            return recovery.repair_history(store, imprints.view(store, number(item)))
        case ["lanes", lane]:
            return lanes.history(store, lane)
        case ["lanes", lane, "image"]:
            return lane_download(store, lanes.history(store, lane))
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
        case ["imprints", item, "repair"]:
            payload = body()
            page_size = validate_page_size(payload)
            return recovery.repair(store, imprints.view(store, number(item)), page_size=page_size)
        case ["lanes"]:
            return lanes.create(store, body())
        case ["lanes", lane, "activate"]:
            return lanes.activate(store, lane, body())
        case ["lanes", lane, "rollback"]:
            return lanes.rollback(store, lane, body())
        case _:
            raise DomainError("endpoint", "此写入入口不存在。", status=404)


def validate_page_size(payload):
    object_fields(payload, (), ("page_size",))
    page_size = payload.get("page_size")
    if page_size is not None:
        require(type(page_size) is int and page_size in (1024, 2048, 4096, 8192, 16384, 32768, 65536),
                "page_size", "页尺寸须为 2 的幂且在受支持范围内。")
    return page_size


def source_download(store, identity):
    item = store.cartridge(identity)
    data = store.raw_image(item["digest"])
    findings, _ = recovery.audits.inspect(data, expected=item["digest"])
    if findings:
        raise DomainError("image_corrupt", "来源镜像与登记摘要不符，已拒绝下载。", status=409,
                          details={"digest": item["digest"], "findings": findings})
    return item["digest"], data


def lane_download(store, history):
    active = history["lane"]["active"]
    data = store.raw_image(active)
    findings, _ = recovery.audits.inspect(data, expected=active)
    if findings:
        raise DomainError("image_corrupt", "通道当前镜像与摘要不符，已拒绝下载。", status=409,
                          details={"lane": history["lane"]["name"], "active": active, "findings": findings})
    return active, data
