import math
import re

from .bounds import COLUMNS, EVIDENCE_KEYS, MARKERS, MAX_INTEGER, MIN_INTEGER, REFERENCE_ENTRIES, TABLES, VALUE_BYTES
from .errors import DomainError, require
from .names import name
from .shapes import array, choice, object_fields, unique_names
from .wire import row_key, scalar

KINDS = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes, "ANY": object}
CASTS = {"keep", "integer_text", "text_integer", "integer_real"}
WHEN = {"null", "null_or_marker"}
UNRESOLVED = {"block", "blank"}
REFERENCE_RESERVED = ("value", "markers")
CANONICAL_INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


def references_for(value):
    require(isinstance(value, dict), "references", "回填参考值须为按名称索引的对象。")
    require(len(value) <= TABLES, "reference_count", "回填参考值组数超出上限。")
    result = {}
    for label, definition in value.items():
        reference = name(label)
        object_fields(definition, ("key", "entries"))
        keys = unique_names(definition["key"], 1, COLUMNS)
        require(not set(keys) & set(REFERENCE_RESERVED), "reference_field",
                "参考值键不能使用保留字段名。", reserved=sorted(set(keys) & set(REFERENCE_RESERVED)))
        entries = []
        seen = set()
        for raw in array(definition["entries"], 1, REFERENCE_ENTRIES):
            object_fields(raw, tuple(keys) + ("value",), ("markers",))
            key = [raw[column] for column in keys]
            for item in key:
                require(type(item) in {str, int, float}, "reference_key_value",
                        "参考值键需要非空字符串、整数或实数。")
                scalar(item)
            replacement = raw["value"]
            require(type(replacement) in {str, int, float}, "reference_value",
                    "补值需要非空字符串、整数或实数。")
            scalar(replacement)
            markers = []
            for marker in array(raw.get("markers", []), 0, MARKERS):
                require(type(marker) is str, "reference_marker", "空读数标记需要文本。")
                require(len(marker.encode()) <= VALUE_BYTES, "value_size", "空读数标记超出大小上限。")
                markers.append(marker)
            require(len(set(markers)) == len(markers), "reference_marker", "同一炉格的空读数标记不能重复。")
            identity = row_key(key)
            require(identity not in seen, "reference_duplicate", "同一参考值组内的键不能重复。",
                    reference=reference, key=[scalar(item) for item in key])
            seen.add(identity)
            entry = {column: raw[column] for column in keys}
            entry["value"] = replacement
            entry["markers"] = markers
            entries.append(entry)
        result[reference] = {"key": keys, "entries": entries}
    return result


def fill_for(value, source_columns, references):
    object_fields(value, ("reference", "unresolved"), ("when",))
    reference = name(value["reference"])
    require(reference in references, "reference", "回填引用不存在的参考值组。", reference=reference)
    when = choice(value.get("when", "null_or_marker"), WHEN)
    unresolved = choice(value["unresolved"], UNRESOLVED)
    keys = references[reference]["key"]
    missing = sorted(set(keys) - set(source_columns))
    require(not missing, "reference_key", "参考值键列不在来源表中。", columns=missing)
    return {"reference": reference, "when": when, "unresolved": unresolved}


def mapping_for(value, source_columns, references):
    require(isinstance(value, dict), "projection", "每个目标列需要一个投影对象。")
    if "literal" in value:
        object_fields(value, ("literal",))
        require(type(value["literal"]) in {type(None), str, int, float}, "literal", "字面值仅支持字符串、数值和空值。")
        scalar(value["literal"])
        return value
    object_fields(value, ("column",), ("cast", "fill"))
    column = name(value["column"])
    require(column in source_columns, "source_column", "投影引用不存在的源列。", column=column)
    rule = {"column": column, "cast": choice(value.get("cast", "keep"), CASTS)}
    if "fill" in value:
        rule["fill"] = fill_for(value["fill"], source_columns, references)
    return rule


def converted(value, cast):
    if value is None or cast == "keep":
        return value
    if cast == "integer_text":
        require(type(value) is int, "cast_integer", "整数转文本需要实际整数。")
        return str(value)
    if cast == "text_integer":
        require(type(value) is str and CANONICAL_INTEGER.fullmatch(value), "cast_text", "文本不是规范十进制整数。")
        number = int(value)
        require(MIN_INTEGER <= number <= MAX_INTEGER, "cast_range", "转换结果超出整数范围。")
        return number
    require(type(value) is int, "cast_real", "整数转实数需要实际整数。")
    real = float(value)
    require(math.isfinite(real) and int(real) == value, "cast_precision", "整数无法以实数无损表示。")
    return real


def check_fill_types(field, references):
    spec = field["from"].get("fill")
    if spec is None:
        return
    kind = field["kind"]
    for entry in references[spec["reference"]]["entries"]:
        require(kind == "ANY" or type(entry["value"]) is KINDS[kind], "reference_type",
                "补值的存储类型与目标列不匹配。", kind=kind, value=scalar(entry["value"]))


class Fill:
    """One target column's per-key backfill rule and the provenance it gathers."""

    def __init__(self, field, references):
        spec = field["from"]["fill"]
        reference = references[spec["reference"]]
        self.name = spec["reference"]
        self.when = spec["when"]
        self.unresolved = spec["unresolved"]
        self.column = field["from"]["column"]
        self.key = reference["key"]
        self.entries = {}
        for entry in reference["entries"]:
            identity = row_key([entry[column] for column in self.key])
            self.entries[identity] = {
                "key": [entry[column] for column in self.key],
                "value": entry["value"],
                "markers": frozenset(entry["markers"]),
            }
        self.kept = 0
        self.filled = 0
        self.blank = 0
        self.basis = {}
        self.accepted_blank = {}

    def project(self, raw, values, cast):
        key_values = [values[column] for column in self.key]
        identity = row_key(key_values)
        entry = self.entries.get(identity)
        marker = (type(raw) is str and entry is not None
                  and self.when == "null_or_marker" and raw in entry["markers"])
        if raw is None or marker:
            return self._supply(identity, key_values, entry, marker)
        self.kept += 1
        return converted(raw, cast)

    def _supply(self, identity, key_values, entry, marker):
        if entry is None:
            if self.unresolved == "blank":
                self.blank += 1
                counted = self.accepted_blank.setdefault(
                    identity, {"key": [scalar(item) for item in key_values], "rows": 0})
                counted["rows"] += 1
                return None
            raise DomainError("fill_missing", "缺少按炉格的补值依据，且计划要求阻塞。",
                              details={"reference": self.name, "key": [scalar(item) for item in key_values]})
        self.filled += 1
        counted = self.basis.setdefault(identity, {
            "key": [scalar(item) for item in key_values],
            "value": scalar(entry["value"]),
            "rows": 0,
            "marker_rows": 0,
        })
        counted["rows"] += 1
        if marker:
            counted["marker_rows"] += 1
        return entry["value"]

    @staticmethod
    def _bounded(counts):
        identities = sorted(counts)
        return [counts[identity] for identity in identities[:EVIDENCE_KEYS]], len(identities) > EVIDENCE_KEYS

    def evidence(self, table, field):
        basis, basis_more = self._bounded(self.basis)
        blanks, blank_more = self._bounded(self.accepted_blank)
        result = {"table": table, "column": field, "from": self.column, "reference": self.name,
                  "when": self.when, "unresolved": self.unresolved,
                  "kept": self.kept, "filled": self.filled, "blank": self.blank, "basis": basis}
        if blanks:
            result["accepted_blank"] = blanks
        if basis_more or blank_more:
            result["truncated"] = True
        return result


def projected(field, values, key=False, fill=None):
    rule = field["from"]
    if "literal" in rule:
        value = rule["literal"]
    elif fill is not None:
        value = fill.project(values[rule["column"]], values, rule["cast"])
    else:
        value = converted(values[rule["column"]], rule["cast"])
    scalar(value)
    if value is None:
        require(not field["required"] and not key, "required", "目标必填列收到空值。")
    else:
        kind = field["kind"]
        require(kind == "ANY" or type(value) is KINDS[kind], "storage_class", "实际值与目标存储类型不匹配。", kind=kind)
    return value
