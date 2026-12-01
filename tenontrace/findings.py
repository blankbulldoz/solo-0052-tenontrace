"""Rehearsal findings.

A rehearsal no longer stops at the first blocked row.  Every finding carries
the source table and the original primary key so the report can be traced back
to the frozen source image.  ``fault`` findings are independently confirmable,
``contingent`` findings only appear because another row failed to load and must
not be read as real source data faults.
"""
from .wire import digest, encode

KIND_NAME = {
    "cast": "转换失败",
    "cast_text": "文本不是规范整数",
    "cast_integer": "整数转文本失败",
    "cast_real": "整数转实数失败",
    "cast_range": "整数超出范围",
    "cast_precision": "实数无法无损表示",
    "required": "必填或键空值",
    "storage_class": "存储类型不匹配",
    "target_key": "目标行约束冲突",
    "target_unique": "目标唯一索引碰撞",
    "foreign_key": "外键引用失败",
    "integrity": "候选完整性检查失败",
    "scalar": "字段值不受支持",
    "readback": "重读数据与预期投影不符",
    "source_rows": "来源行数与登记事实不符",
}
SEVERITY_NAME = {"fault": "可独立确认", "contingent": "随父行缺失出现"}


def _key(value):
    return [value] if not isinstance(value, (list, tuple)) else list(value)


class Findings:
    def __init__(self):
        self.items = []

    def add(self, kind, severity, *, table, source, source_key, **details):
        entry = {"kind": kind, "severity": severity, "table": table, "source": source,
                 "source_key": _key(source_key), "details": details}
        self.items.append(entry)
        return entry

    def by_table(self, table):
        return [item for item in self.items if item["table"] == table]

    def result(self):
        items = sorted(self.items, key=lambda item: encode(item))
        return {"counts": {"fault": sum(1 for item in items if item["severity"] == "fault"),
                           "contingent": sum(1 for item in items if item["severity"] == "contingent")},
                "findings_sha256": digest(encode(items).encode()),
                "items": [{"severity": item["severity"], "severity_label": SEVERITY_NAME[item["severity"]],
                           "kind": item["kind"], "kind_label": KIND_NAME.get(item["kind"], item["kind"]),
                           "table": item["table"], "source": item["source"],
                           "source_key": item["source_key"], "details": item["details"]}
                          for item in items]}

    def __bool__(self):
        return bool(self.items)
