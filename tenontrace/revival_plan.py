"""逆向迁移（恢复）计划：绑定前向计划、留档旧库与后续写入的新形状镜像。"""
from .errors import require
from .names import label, name
from .records import identifier
from .shapes import array, choice, object_fields
from .wire import scalar

CONFLICT_POLICIES = {"archive", "current", "block"}


def key_crosswalk(target):
    """从冻结的前向计划推导新主键 -> 旧主键的列对照。

    每个目标键列必然来自某个旧列（字面值不能进主键），因此改键可以被
    确定性地翻译；真正丢失的是被舍弃列的值，而不是键的对应关系。
    """
    fields = {f["name"]: f for f in target["columns"]}
    pairs = []
    for key in target["key"]:
        rule = fields[key]["from"]
        require("column" in rule, "revival_key", "目标键列必须来自旧列才能逆推。", target=target["name"])
        pairs.append({"new": key, "old": rule["column"], "cast": rule["cast"]})
    return pairs


def _manual_entry(raw, old_columns, new_columns, key_arity):
    object_fields(raw, ("new_key", "column"), ("value", "basis"))
    key = array(raw["new_key"], key_arity, key_arity)
    normalized = []
    for tag in key:
        # 接受裸标量，也接受 wire.scalar 产生的 [kind, value] 标签对。
        if isinstance(tag, list) and len(tag) == 2 and tag[0] in {
                "null", "integer", "real", "text", "blob"}:
            normalized.append(tag)
        else:
            require(type(tag) in {type(None), str, int, float, bytes},
                    "revival_manual", "补录键只能是标量值或标量标签。")
            normalized.append(scalar(tag))
    column = name(raw["column"])
    require(column in old_columns, "revival_manual", "补录列不在旧表中。", column=column)
    require(column not in new_columns, "revival_manual",
            "可从新库找回的列不接受补录，冲突请用冲突策略处理。", column=column)
    value = raw.get("value")
    scalar(value)
    basis = raw.get("basis", "manual")
    require(isinstance(basis, str) and 0 < len(basis.strip()) <= 80, "revival_manual",
            "补录依据 basis 不能为空且至多 80 字符。")
    return {"new_key": normalized, "column": column, "value": value,
            "basis": basis.strip()}


def prepare_revival(store, payload):
    object_fields(payload, ("blueprint", "current", "title"), ("policy", "tables"))
    entry = store.blueprint(identifier(payload["blueprint"]))
    plan = entry["plan"]
    archive = store.cartridge(plan["source"])
    current = store.cartridge(payload["current"])
    require(current["digest"] != archive["digest"], "revival_same_image",
            "恢复演练需要一个相对留档旧库继续写入过的新形状镜像。")
    policy = choice(payload.get("policy", "archive"), CONFLICT_POLICIES)

    old_tables = {t["name"]: t for t in archive["catalog"]["tables"]}
    new_tables = {t["name"]: t for t in current["catalog"]["tables"]}
    targets = {t["name"]: t for t in plan["targets"]}
    raw_manuals = {}
    for item in payload.get("tables", []):
        object_fields(item, ("target",), ("manual",))
        raw_manuals[item["target"]] = item
    require(set(raw_manuals) <= set(targets), "revival_table",
            "补录条目只能针对前向计划里的目标表。", tables=sorted(raw_manuals))

    tables = []
    for target in plan["targets"]:
        require(target["name"] in new_tables, "revival_current",
                "新形状镜像缺少前向目标表，无法恢复。", table=target["name"])
        new_table = new_tables[target["name"]]
        new_columns = {c["name"] for c in new_table["columns"]}
        # 新版可能继续下线列。字面值列不携带旧信息、永远不需要；源映射列若也被
        # 下线，对应旧列只能靠留档或补录，恢复阶段按缺证处理，不在这里阻塞。
        needed = set(target["key"])
        for field in target["columns"]:
            if "column" in field["from"] and field["name"] in new_columns:
                needed.add(field["name"])
        require(needed <= new_columns, "revival_current",
                "新镜像缺少逆投影所需的键列。", table=target["name"],
                missing=sorted(needed - new_columns))
        old_table = old_tables[target["source"]]
        old_columns = {c["name"] for c in old_table["columns"]}
        crosswalk = key_crosswalk(target)
        raw = raw_manuals.get(target["name"], {"target": target["name"], "manual": []})
        manuals = [_manual_entry(item, old_columns, new_columns, len(target["key"]))
                   for item in array(raw.get("manual", []), 0, 32)]
        keys = [tuple(tuple(tag) for tag in m["new_key"]) for m in manuals]
        require(len(keys) == len(set(keys)) and len(keys) == len(manuals), "revival_manual",
                "同一新键的补录条目重复。")
        tables.append({"target": target["name"], "source": target["source"],
                       "crosswalk": crosswalk, "manual": manuals})
    # 被前向计划显式舍弃的旧表：新形状里没有对应表，整表只能从留档找回。
    for omitted in plan["omit"]:
        tables.append({"target": None, "source": omitted, "crosswalk": [], "manual": []})
    revival = {"blueprint": entry["id"], "archive": archive["digest"], "current": current["digest"],
               "title": label(payload["title"]),
               "policy": policy, "tables": tables}
    return plan, revival
