"""兼容窗口两侧写法的类型边界与重量对译。

旧程序按文本重量（源列语义）书写，新程序按整数重量（目标列语义）书写。
双方在窗口内归一到目标 STRICT 表的整数列；无法对译的文本在这里被识别，
交由调用方送入隔离归宿而不是静默改写。
"""
from .bounds import MAX_INTEGER, MIN_INTEGER
from .errors import require
from .projection import CANONICAL_INTEGER, KINDS
from .shapes import object_fields
from .wire import encode, scalar

UPSERT = "upsert"
DELETE = "delete"
SIDES = ("legacy", "new")


def mass_pair(plan):
    """从已批准计划推导 (旧文本列, 新整数列) 及其目标表；没有对译列时返回 None。"""
    for table in plan["targets"]:
        for field in table["columns"]:
            rule = field["from"]
            if rule.get("cast") == "text_integer":
                return {"table": table["name"], "legacy": rule["column"], "canonical": field["name"]}
    return None


def table_spec(plan, target_table):
    spec = next((table for table in plan["targets"] if table["name"] == target_table), None)
    require(spec is not None, "window_table", "窗口只接受投影合同中的目标表。", table=target_table)
    return spec


def check_payload(payload):
    object_fields(payload, ("action", "table", "key", "fields"), ("expected_generation",))
    require(payload["action"] in (UPSERT, DELETE), "window_action", "窗口写入只支持 upsert 或 delete。")
    require(isinstance(payload["key"], dict) and payload["key"], "window_key", "需要非空的主键对象。")
    require(isinstance(payload["fields"], dict), "window_fields", "字段值需要 JSON 对象。")


def check_storage(field, value):
    if value is None:
        require(not field["required"], "required", "目标必填列收到空值。", column=field["name"])
        return None
    kind = field["kind"]
    require(kind == "ANY" or type(value) is KINDS[kind], "storage_class",
            "实际值与目标存储类型不匹配。", column=field["name"], kind=kind)
    scalar(value)
    return value


def key_values(spec, payload):
    columns = {field["name"]: field for field in spec["columns"]}
    missing = [key for key in spec["key"] if key not in payload["key"]]
    require(not missing, "window_key", "缺少主键列。", missing=missing)
    extra = set(payload["key"]) - set(spec["key"])
    require(not extra, "window_key", "主键对象包含非键列。", unknown=sorted(extra))
    values = []
    for key in spec["key"]:
        values.append(check_storage(columns[key], payload["key"][key]))
    return values


def translate_mass(side, pair, fields):
    """把一侧的重量写法归一为整数列值，并返回可解释的对译事实。"""
    legacy_name, canonical_name = pair["legacy"], pair["canonical"]
    explanation = {"canonical": canonical_name, "legacy": legacy_name}
    if side == "new":
        require(canonical_name in fields, "window_mass", "新程序写接口需要整数重量列。", column=canonical_name)
        number = fields[canonical_name]
        require(type(number) is int, "storage_class", "新程序重量必须是整数。", column=canonical_name)
        require(MIN_INTEGER <= number <= MAX_INTEGER, "cast_range", "重量超出整数范围。")
        explanation.update(written=scalar(number), paired_text=str(number), direction="integer_to_text")
        fields.setdefault(legacy_name, str(number))
        return number, explanation
    require(legacy_name in fields, "window_mass", "旧程序写接口需要文本重量列。", column=legacy_name)
    text = fields[legacy_name]
    require(type(text) is str, "storage_class", "旧程序重量必须是文本。", column=legacy_name)
    require(CANONICAL_INTEGER.fullmatch(text), "untranslatable_mass",
            "文本重量不是规范十进制整数，无法对译，已转入隔离归宿。", value=text)
    number = int(text)
    require(MIN_INTEGER <= number <= MAX_INTEGER, "cast_range", "对译后的重量超出整数范围。")
    explanation.update(written=scalar(text), paired_integer=number, direction="text_to_integer")
    fields[canonical_name] = number
    return number, explanation


def normalize_fields(spec, side, payload, pair):
    """校验字段并按侧别完成重量对译，返回 (行值清单, 对译说明或 None)。"""
    columns = {field["name"]: field for field in spec["columns"]}
    fields = dict(payload["fields"])
    # 旧侧用源列名（mass_text）书写，对译前先把它从“未知列”中豁免
    translated = {pair["legacy"]} if pair is not None and spec["name"] == pair["table"] and side == "legacy" else set()
    unknown = set(fields) - set(columns) - translated
    require(not unknown, "window_column", "出现目标表不存在的列。", unknown=sorted(unknown))
    explanation = None
    if pair is not None and spec["name"] == pair["table"] and payload["action"] == UPSERT:
        _, explanation = translate_mass(side, pair, fields)
    if payload["action"] == UPSERT:
        for key in spec["key"]:
            fields.setdefault(key, payload["key"][key])
        absent_required = [name for name, field in columns.items() if field["required"] and name not in fields]
        require(not absent_required, "required", "upsert 缺少必填列。", missing=absent_required)
    values = [check_storage(field, fields.get(field["name"])) if payload["action"] == UPSERT else None
              for field in spec["columns"]]
    return values, explanation


def row_key_text(spec, key_values_):
    return encode([scalar(value) for value in key_values_])
