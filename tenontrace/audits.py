import sqlite3

from . import ddl
from .bounds import IMAGE_BYTES
from .copy_rows import copy_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .wire import digest

DIAGNOSIS = {
    "byte_mismatch": "已登记摘要与存储字节不同，镜像在控制库中被改写或替换。",
    "image_truncated": "文件长度不是完整页的整数倍，镜像被截短。",
    "image_extent": "文件头声明的页数与实际字节数不一致。",
    "image_malformed": "SQLite 无法解析页结构或完整性检查失败。",
    "shape_mismatch": "可打开的表结构与封存凭证声明的目标结构不同。",
    "readback_mismatch": "重读行或内容指纹与封存凭证不符，内容被替换。",
}


def page_size_of(data):
    size = int.from_bytes(data[16:18], "big")
    return 65536 if size == 1 else size


def byte_findings(data, expected):
    """Return (findings, can_open). can_open is False when no SQLite header is present."""
    found = []
    if len(data) > IMAGE_BYTES:
        return [{"code": "byte_mismatch", "detail": "文件超出镜像大小上限。"}], False
    if expected is not None and digest(data) != expected:
        found.append({"code": "byte_mismatch", "detail": "实际摘要与登记摘要不同。"})
    if len(data) < 100 or data[:16] != b"SQLite format 3\x00":
        found.append({"code": "image_malformed", "detail": "缺少有效 SQLite 文件头。"})
        return found, False
    if data[18:20] != b"\x01\x01":
        found.append({"code": "image_malformed", "detail": "快照不是独立回滚日志格式。"})
    size = page_size_of(data)
    if not (512 <= size <= 65536 and size & (size - 1) == 0):
        found.append({"code": "image_malformed", "detail": "页尺寸字段无效。"})
        return found, False
    pages = int.from_bytes(data[28:32], "big")
    if len(data) % size:
        found.append({"code": "image_truncated", "detail": f"长度 {len(data)} 字节不是 {size} 字节整页的整数倍。"})
    elif pages * size != len(data):
        found.append({"code": "image_extent", "detail": f"文件头声明 {pages} 页，实际 {len(data) // size} 页。"})
    return found, True


def declared_shape(table):
    return {"name": table["name"],
            "columns": [{"name": c["name"], "kind": c["kind"],
                         "required": bool(c["required"]) or c["name"] in table["key"]} for c in table["columns"]],
            "key": table["key"],
            "indexes": sorted(({"name": i["name"], "columns": i["columns"], "unique": i["unique"]}
                               for i in table["indexes"]), key=lambda item: item["name"]),
            "foreign": [{"columns": r["columns"], "table": r["table"], "references": r["references"]}
                        for r in table["foreign"]]}


def actual_shape(db, name):
    info = list(db.execute("SELECT * FROM pragma_table_xinfo(?)", (name,)))
    columns = [{"name": row[1], "kind": row[2], "required": bool(row[3])} for row in info if not row[6]]
    key = [row[1] for row in sorted((row for row in info if row[5]), key=lambda row: row[5])]
    indexes = []
    for index in db.execute("SELECT * FROM pragma_index_list(?)", (name,)):
        seq, index_name, unique, origin, partial = index[0], index[1], index[2], index[3], index[4]
        if origin != "c":
            continue
        positions = sorted((row for row in db.execute("SELECT * FROM pragma_index_xinfo(?)", (index_name,)) if row[5]),
                           key=lambda row: row[0])
        indexes.append({"name": index_name, "unique": bool(unique), "columns": [row[2] for row in positions]})
    groups = {}
    for row in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,)):
        groups.setdefault(row[0], []).append(row)
    foreign = []
    for ref in sorted(groups):
        slots = sorted(groups[ref], key=lambda row: row[1])
        foreign.append({"columns": [row[3] for row in slots], "table": slots[0][2],
                        "references": [row[4] for row in slots]})
    return {"name": name, "columns": columns, "key": key,
            "indexes": sorted(indexes, key=lambda item: item["name"]), "foreign": foreign}


def shape_findings(db, plan):
    found = []
    names = {row[0] for row in db.execute(
        "SELECT name FROM pragma_table_list WHERE schema='main' AND name NOT LIKE 'sqlite_%'")}
    for table in plan["targets"]:
        name = table["name"]
        if name not in names:
            found.append({"code": "shape_mismatch", "table": name, "detail": "目标表缺失。"})
            continue
        try:
            actual = actual_shape(db, name)
        except sqlite3.DatabaseError as exc:
            found.append({"code": "shape_mismatch", "table": name, "detail": f"无法读取结构：{exc}"})
            continue
        if actual != declared_shape(table):
            found.append({"code": "shape_mismatch", "table": name, "detail": "列、键、索引或外键与计划不同。"})
    extra = sorted(names - {table["name"] for table in plan["targets"]})
    if extra:
        found.append({"code": "shape_mismatch", "detail": "出现计划之外的表。", "tables": extra[:12]})
    return found


def readback_findings(db, plan, receipt):
    found = []
    declared = {table["table"]: table for table in receipt.get("tables", [])}
    for table in plan["targets"]:
        name = table["name"]
        expected = declared.get(name)
        if expected is None:
            found.append({"code": "readback_mismatch", "table": name, "detail": "凭证未声明该表。"})
            continue
        actual = {"rows": None, "content_sha256": None}
        actual.update(readback(db, table))
        if actual["content_sha256"] != expected.get("content_sha256") or actual["rows"] != expected.get("rows"):
            found.append({"code": "readback_mismatch", "table": name, "detail": "行数或内容指纹与凭证不同。",
                          "expected": {"rows": expected.get("rows"), "content_sha256": expected.get("content_sha256")},
                          "actual": actual})
    return found


def inspect(data, *, expected=None, plan=None, receipt=None):
    """Return (findings, readable). Findings are ordered evidence, not exceptions.

    Deep checks run whenever the file can plausibly be opened, so a byte mismatch
    coexists with structural and content evidence instead of masking it.
    """
    found, can_open = byte_findings(data, expected)
    if not can_open:
        return found, False
    readable = True
    try:
        with image_connection(data) as db:
            verify_integrity(db)
            shape = shape_findings(db, plan) if plan is not None else []
            found.extend(shape)
            if plan is not None and receipt is not None and not shape:
                found.extend(readback_findings(db, plan, receipt))
    except DomainError as exc:
        readable = False
        mapped = {"foreign_key": "readback_mismatch", "integrity": "image_malformed"}.get(
            exc.code, "image_malformed")
        found.append({"code": mapped, "detail": exc.details.get("sqlite") or str(exc), "stage": "open"})
    except sqlite3.DatabaseError as exc:
        readable = False
        found.append({"code": "image_malformed", "detail": str(exc), "stage": "open"})
    return found, readable


class RebuildFailure(Exception):
    def __init__(self, stage, error):
        super().__init__(str(error))
        self.stage = stage
        self.error = error


def rebuild(source_bytes, plan, page_size):
    """Recreate a candidate only from its frozen plan and the registered source image."""
    stage = "open"
    origins = plan["origins"]
    try:
        with image_connection(source_bytes) as source, image_connection(page_size=page_size) as target:
            stage = "schema"
            target.execute("BEGIN")
            for table in plan["targets"]:
                ddl.create_table(target, table)
            expected = {}
            for table in plan["targets"]:
                stage = "copy"
                expected[table["name"]] = copy_table(source, target, table, origins[table["source"]])
                require(expected[table["name"]]["rows"] == origins[table["source"]]["row_count"],
                        "source_rows", "来源行数与登记事实不符。")
            for table in plan["targets"]:
                stage = "index"
                ddl.create_indexes(target, table)
            stage = "integrity"
            verify_integrity(target)
            target.execute("COMMIT")
            data = target.serialize()
        stage = "readback"
        evidence = []
        with image_connection(data) as verified:
            for table in plan["targets"]:
                actual = readback(verified, table)
                require(actual == expected[table["name"]], "readback", "重读数据与预期投影不符。", table=table["name"])
                evidence.append({"table": table["name"], **actual, "schema_sha256": schema_digest(table)})
    except DomainError as exc:
        raise RebuildFailure(stage, exc) from exc
    except sqlite3.DatabaseError as exc:
        raise RebuildFailure(stage, DomainError("sqlite_image", "重建无法完成当前操作。",
                                                details={"sqlite": str(exc)})) from exc
    return data, evidence
