"""通道用例编排：解析请求、读取制品事实、把命令交给台账事务。

本层不直接打开控制库连接。制品读取各自独立（Artifacts 方法自含事务，
制品只增不改，读到即有效）；通道命令整体一个写事务（LaneLedger 方法，
读-改-写同生共死）。
"""
from .names import name
from .records import identifier
from .shapes import generation, object_fields


def create(store, payload):
    object_fields(payload, ("name", "source"))
    lane = name(payload["name"])
    origin = store.artifacts.cartridge(payload["source"])["digest"]
    return store.ledger.open_lane(lane, origin)


def activate(store, lane, payload):
    object_fields(payload, ("generation", "imprint"))
    expected = generation(payload["generation"])
    entry = store.artifacts.imprint(identifier(payload["imprint"]))
    candidate = entry["checksum"]
    store.artifacts.image(candidate)
    return store.ledger.activate(name(lane), expected, entry["id"], entry["certificate"]["source"], candidate)


def rollback(store, lane, payload):
    object_fields(payload, ("generation",))
    return store.ledger.rollback(name(lane), generation(payload["generation"]))


def history(store, lane):
    return store.ledger.history(name(lane))
