"""分片交付入口：从封存候选切出按范围拆开的独立库，并核对整批。

发片只读取封存候选，不读通道，因此同一封存再发一次得到同一批字节。核对
既可以对着控制库里保存的原批进行，也可以离线只拿清单和分片文件复核。
"""
import base64
import binascii
import json

from . import imprints, sharding
from .bounds import IMAGE_BYTES
from .errors import DomainError, require
from .records import identifier
from .wire import display


def context(store, imprint_number):
    imprint = imprints.view(store, identifier(imprint_number))
    rehearsal = store.rehearsal(imprint["rehearsal"])
    blueprint = store.blueprint(rehearsal["blueprint"])
    return imprint, blueprint["plan"], {
        "blueprint": blueprint["id"], "rehearsal": rehearsal["id"], "imprint": imprint["id"]}


def dispatch(store, payload):
    """Create (or find again) a shard set for an imprinted candidate."""
    sharding.fields(payload, ("imprint",), ("key", "width"))
    imprint, plan, meta = context(store, payload["imprint"])
    spec = {name: payload[name] for name in ("key", "width") if name in payload}
    if "key" not in spec:
        spec = sharding.default_specification(plan)
    candidate = store.image(imprint["checksum"])
    manifest, _, images = sharding.build(plan, candidate, spec, meta)
    previous = store.find_shard_set(imprint["id"], manifest["manifest_sha256"])
    if previous is not None:
        return view(store, previous)
    identity = store.add_shard_set(imprint["id"], plan, manifest, images)
    return view(store, identity)



def view(store, identity):
    entry = store.shard_set(identity)
    entry["manifest_text"] = display(entry["manifest"])
    return entry


def detail(store, identity):
    entry = store.shard_set(identity)
    files = {member["name"]: store.shard_bytes(entry["id"], member["name"]) for member in entry["members"]}
    candidate = store.image(entry["manifest"]["candidate"])
    report = sharding.verify(entry["manifest"], files, candidate)
    report["set"] = entry["id"]
    report["members"] = [{"name": member["name"], "sha256": member["digest"], "bytes": member["bytes"]}
                         for member in entry["members"]]
    return report


def package(store, identity):
    """Return the manifest plus every shard as base64, ready for offline verification."""
    entry = store.shard_set(identity)
    files = {member["name"]: base64.b64encode(store.shard_bytes(entry["id"], member["name"])).decode("ascii")
             for member in entry["members"]}
    return {"format": sharding.FORMAT, "version": sharding.VERSION, "set": entry["id"],
            "imprint": entry["imprint"], "manifest": entry["manifest"], "files": files}


def shard_image(store, set_number, shard_name):
    entry = store.shard_set(set_number)
    if shard_name not in {member["name"] for member in entry["members"]}:
        raise DomainError("not_found", "该分片不属于此交付批。", status=404,
                          details={"shard": shard_name, "set": entry["id"]})
    return (entry["manifest"]["candidate"], store.shard_bytes(entry["id"], shard_name),
            f"tenon-{entry['id']}-{shard_name}.sqlite")


def offline(payload):
    """Verify a manifest and shard files supplied out of band, without the control store."""
    sharding.fields(payload, ("manifest", "files"), ("candidate",))
    manifest, files, candidate = _decode(payload)
    try:
        return sharding.verify(manifest, files, candidate)
    except DomainError as exc:
        return {"status": "mismatch", "candidate": manifest.get("candidate"),
                "key": manifest.get("key"), "width": manifest.get("width"),
                "missing": [], "unreadable": [], "extra": [],
                "problems": [exc.payload()],
                "gap": {"missing": [], "unreadable": [], "shards": [], "shortfall": {}}}


def _decode(payload):
    manifest = payload["manifest"]
    if isinstance(manifest, str):
        try:
            manifest = json.loads(manifest)
        except ValueError as exc:
            raise DomainError("shard_manifest", "清单不是有效的 JSON。") from exc
    if not isinstance(manifest, dict):
        raise DomainError("shard_manifest", "清单须为 JSON 对象。")
    files = payload["files"]
    require(isinstance(files, dict), "shard_files", "分片文件须以名称到内容的映射提供。")
    decoded = {}
    for name, value in files.items():
        if isinstance(value, str):
            try:
                value = base64.b64decode(value.encode("ascii"), validate=True)
            except (ValueError, binascii.Error) as exc:
                raise DomainError("shard_files", "分片内容须为 base64。",
                                  details={"shard": name}) from exc
        else:
            raise DomainError("shard_files", "分片内容须为 base64 字符串。", details={"shard": name})
        require(len(value) <= IMAGE_BYTES, "shard_files", "单个分片超出大小上限。",
                shard=name, bytes=len(value))
        decoded[name] = value
    require(sum(len(value) for value in decoded.values()) <= 3 * IMAGE_BYTES + 2 ** 20,
            "shard_files", "离线核对包超出总大小上限。")
    candidate = None
    if "candidate" in payload:
        try:
            candidate = base64.b64decode(payload["candidate"].encode("ascii"), validate=True)
        except (ValueError, AttributeError) as exc:
            raise DomainError("shard_candidate", "候选内容须为 base64。") from exc
        require(len(candidate) <= IMAGE_BYTES, "shard_candidate", "候选超出大小上限。")
    return manifest, decoded, candidate
