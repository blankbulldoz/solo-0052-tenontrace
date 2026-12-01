"""生成式差分校验：独立推出目标行的存储类型与值，再与真实候选逐格对照。

期望值只由三样东西推出：来源快照里每格的 SQLite ``typeof``、计划中的转换规则和
STRICT 表的存储规则。这里刻意不调用 ``tenontrace.projection``，所以它能看见现有
演练看不见的静默变化——行数和外键都通过，但候选里某一格的存储类型或值已经和来源
不再对应。
"""
import hashlib
import math
import random
import re

from .engine import image_connection
from .names import quote
from .wire import row_key, scalar

# 与投影器里同名的规则各自实现，避免校验器借用被检查对象的判断。
INTEGER_TEXT = re.compile(r"0|-?[1-9][0-9]{0,18}")
STORAGE = {type(None): "null", int: "integer", float: "real", str: "text", bytes: "blob"}
MIN_INTEGER, MAX_INTEGER = -(1 << 63), (1 << 63) - 1
INTEGER_EXTREMES = (MIN_INTEGER, MAX_INTEGER)
KINDS = {"INTEGER": (int,), "REAL": (float,), "TEXT": (str,), "BLOB": (bytes,), "ANY": ()}


def storage_of(value):
    return STORAGE[type(value)]


def convert(value, cast):
    """按 SQLite 类型边界折算一个来源值，返回 (值, 阻塞码)。"""
    if value is None or cast == "keep":
        return value, None
    if cast == "integer_text":
        return (str(value), None) if type(value) is int else (None, "cast_integer")
    if cast == "text_integer":
        if type(value) is not str or not INTEGER_TEXT.fullmatch(value):
            return None, "cast_text"
        number = int(value)
        return (number, None) if MIN_INTEGER <= number <= MAX_INTEGER else (None, "cast_range")
    if cast == "integer_real":
        if type(value) is not int:
            return None, "cast_real"
        real = float(value)
        return (real, None) if math.isfinite(real) and int(real) == value else (None, "cast_precision")
    raise AssertionError(cast)


def settle(kind, value, *, required=False, key=False):
    """目标 STRICT 列接受的存储类型；计划要求逐格类型精确匹配。"""
    if value is None:
        return (None, None) if not (required or key) else (None, "required")
    if kind == "ANY":
        return value, None
    if KINDS[kind][0] is type(value):
        return value, None
    return None, "storage_class"


def expected_cell(field, raw, key):
    """独立算出一格应有的存储类型与值。"""
    rule = field["from"]
    if "literal" in rule:
        value, code = rule["literal"], None
    else:
        value, code = convert(raw, rule.get("cast", "keep"))
    if code is None:
        value, code = settle(field["kind"], value, required=field.get("required", False), key=key)
    return {"value": value, "storage": storage_of(value), "error": code}


def source_facts(image, tables):
    """按来源主键顺序读出每格真实的 SQLite 存储类型和值。"""
    result = {}
    with image_connection(image) as db:
        for table in tables:
            selected = ", ".join("typeof(%s), %s" % (quote(c), quote(c)) for c in table["columns"])
            ordering = ", ".join(quote(k) + " COLLATE BINARY" for k in table["key"])
            rows = []
            for record in db.execute("SELECT %s FROM %s ORDER BY %s" % (
                    selected, quote(table["name"]), ordering)):
                rows.append({column: {"storage": record[2 * i], "value": record[2 * i + 1]}
                             for i, column in enumerate(table["columns"])})
            result[table["name"]] = rows
    return result


def _row_evidence(values):
    return hashlib.sha256(row_key(values).encode()).digest()


def _combine(entries):
    combined = hashlib.sha256()
    for entry in sorted(entries):
        combined.update(entry)
    if not entries:
        combined.update(b"")
    return combined.hexdigest()


def fingerprint_rows(rows, columns):
    """按凭证同款规则复算内容指纹，但输入由调用方给出。"""
    return {"rows": len(rows),
            "content_sha256": _combine([_row_evidence([row["cells"][name]["value"] for name in columns])
                                        for row in rows])}


def oracle(plan, facts):
    """逐目标逐行推出期望值、存储类型、行键与内容指纹。"""
    tables = []
    for target in plan["targets"]:
        key_names = set(target["key"])
        rows = []
        for source_row in facts[target["source"]]:
            cells = {}
            for field in target["columns"]:
                rule = field["from"]
                raw = source_row[rule["column"]]["value"] if "column" in rule else None
                cells[field["name"]] = expected_cell(field, raw, field["name"] in key_names)
            key_values = [cells[name]["value"] for name in target["key"]]
            rows.append({"key": row_key(key_values), "key_scalars": [scalar(v) for v in key_values],
                         "source_row": source_row, "cells": cells})
        tables.append({"table": target["name"], "source": target["source"],
                       "columns": [c["name"] for c in target["columns"]], "target": target, "rows": rows})

    evidence = []
    for item in tables:
        if any(cell["error"] is not None for row in item["rows"] for cell in row["cells"].values()):
            evidence.append({"table": item["table"], "rows": len(item["rows"]), "content_sha256": None})
        else:
            evidence.append({"table": item["table"],
                             **fingerprint_rows(item["rows"], item["columns"])})
    return {"tables": tables, "evidence": evidence}


def candidate_fingerprint(candidate, plan):
    """复算候选自己的内容指纹，模拟演练重读会写进凭证的那一份。"""
    by_name = {table["table"]: table["rows"] for table in candidate["tables"]}
    return [{"table": target["name"],
             **fingerprint_rows(by_name[target["name"]], [c["name"] for c in target["columns"]])}
            for target in plan["targets"]]


def read_candidate(image, plan):
    """从候选文件读回每格存储类型，并收集实际外键违反。"""
    tables = []
    with image_connection(image) as db:
        violations = [list(row) for row in db.execute("PRAGMA foreign_key_check").fetchmany(10)]
        for target in plan["targets"]:
            columns = [c["name"] for c in target["columns"]]
            selected = ", ".join("typeof(%s), %s" % (quote(c), quote(c)) for c in columns)
            ordering = ", ".join(quote(k) + " COLLATE BINARY" for k in target["key"])
            rows = []
            for record in db.execute("SELECT %s FROM %s ORDER BY %s" % (
                    selected, quote(target["name"]), ordering)):
                cells = {column: {"storage": record[2 * i], "value": record[2 * i + 1]}
                         for i, column in enumerate(columns)}
                key_values = [cells[name]["value"] for name in target["key"]]
                rows.append({"key": row_key(key_values), "cells": cells})
            tables.append({"table": target["name"], "rows": rows})
    return {"tables": tables, "foreign_key_violations": violations}


def row_counts(image, plan):
    with image_connection(image) as db:
        return {target["name"]: db.execute(
            "SELECT count(*) FROM %s" % quote(target["name"])).fetchone()[0] for target in plan["targets"]}


def integrity_ok(image):
    with image_connection(image) as db:
        return [row[0] for row in db.execute("PRAGMA integrity_check(10)")] == ["ok"]


def sql_literal(value):
    """把一格来源值写成最小可重放的 SQLite 字面量。"""
    if value is None:
        return "NULL"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        return repr(value) if math.isfinite(value) else "NULL"
    if type(value) is str:
        return "'" + value.replace("'", "''") + "'"
    if type(value) is bytes:
        return "x'" + value.hex() + "'"
    raise AssertionError(type(value))


def source_insert(table, columns, source_row):
    values = ", ".join(sql_literal(source_row[column]["value"]) for column in columns)
    return "INSERT INTO %s (%s) VALUES (%s);" % (
        quote(table), ", ".join(map(quote, columns)), values)


def render(scalar_value):
    kind, body = scalar_value
    if kind == "null":
        return "NULL"
    if kind == "blob":
        return "x'" + body + "'"
    return "%s(%s)" % (kind, body)


def _rule_text(rule):
    return "字面值" if "literal" in rule else "%s 按 %s" % (rule["column"], rule.get("cast", "keep"))


def drift_finding(item, column, row, expected, actual, source_columns):
    name = column["name"]
    source_column = column["from"].get("column")
    source_value = (sql_literal(row["source_row"][source_column]["value"])
                    if source_column else sql_literal(column["from"]["literal"]))
    finding = {
        "variation": "storage" if expected[0] != actual[0] else "value",
        "table": item["table"], "column": name, "target_kind": column["kind"],
        "source_table": item["source"], "source_column": source_column,
        "source_key": row["key_scalars"], "source_row": row["source_row"],
        "projection": column["from"], "expected": expected, "actual": actual,
        "source_insert": source_insert(item["source"], source_columns, row["source_row"]),
    }
    finding["trigger"] = (
        "来源 %s.%s 该行取值 %s，按规则「%s」写入目标 %s.%s（声明 %s）；独立期望存为 %s，"
        "候选实际存为 %s。最小来源输入：%s" % (
            item["source"], source_column or "-", source_value, _rule_text(column["from"]),
            item["table"], name, column["kind"], render(expected), render(actual),
            finding["source_insert"]))
    return finding


def diff(plan, facts, expected, candidate):
    """逐格对照，返回静默类型或值漂移。"""
    actual_tables = {table["table"]: table for table in candidate["tables"]}
    source_columns = {name: list(rows[0].keys()) if rows else [] for name, rows in facts.items()}
    findings = []
    for item in expected["tables"]:
        actual = {row["key"]: row for row in actual_tables[item["table"]]["rows"]}
        columns = source_columns[item["source"]]
        for row in item["rows"]:
            got = actual.get(row["key"])
            if got is None:
                findings.append({"variation": "missing_row", "table": item["table"], "column": None,
                                 "source_table": item["source"], "source_key": row["key_scalars"],
                                 "expected": "row", "actual": "absent",
                                 "source_insert": source_insert(item["source"], columns, row["source_row"]),
                                 "trigger": "候选按投影后的主键找不到该来源行。"})
                continue
            for column in item["target"]["columns"]:
                name = column["name"]
                wanted = row["cells"][name]
                got_cell = got["cells"][name]
                if wanted["error"] is not None:
                    findings.append({"variation": "unexpected_row", "table": item["table"], "column": name,
                                     "source_table": item["source"], "source_key": row["key_scalars"],
                                     "source_row": row["source_row"],
                                     "projection": column["from"], "target_kind": column["kind"],
                                     "expected": ["error", wanted["error"]],
                                     "actual": [got_cell["storage"], scalar(got_cell["value"])],
                                     "source_insert": source_insert(item["source"], columns, row["source_row"]),
                                     "trigger": "独立规则判定该格应被类型或空值约束拒绝。"})
                    continue
                expected_scalar = scalar(wanted["value"])
                actual_scalar = scalar(got_cell["value"])
                if expected_scalar == actual_scalar and wanted["storage"] == got_cell["storage"]:
                    continue
                if expected_scalar != actual_scalar:
                    actual_scalar = [got_cell["storage"], actual_scalar[1]]
                findings.append(drift_finding(item, column, row, expected_scalar, actual_scalar, columns))
        for key, row in actual.items():
            if all(entry["key"] != key for entry in item["rows"]):
                findings.append({"variation": "extra_row", "table": item["table"], "column": None,
                                 "source_table": item["source"], "source_key": key,
                                 "expected": "absent", "actual": "row",
                                 "trigger": "候选出现投影无法推出的主键行。"})
    return findings


def projector_agreement(plan, facts):
    """审计：独立期望与现有投影器逐格比对，用来暴露策略分歧。

    这不是计算期望的途径；它只在报告里给出“两套规则是否一致”。
    """
    from .errors import DomainError
    from .projection import projected

    differences = []
    for target in plan["targets"]:
        key_names = set(target["key"])
        for source_row in facts[target["source"]]:
            values = {column: cell["value"] for column, cell in source_row.items()}
            for field in target["columns"]:
                rule = field["from"]
                raw = source_row[rule["column"]]["value"] if "column" in rule else None
                ours = expected_cell(field, raw, field["name"] in key_names)
                try:
                    theirs = projected(field, values, key=field["name"] in key_names)
                except DomainError as exc:
                    if ours["error"] is not None:
                        continue
                    differences.append({"table": target["name"], "column": field["name"],
                                        "independent": scalar(ours["value"]),
                                        "projection_error": exc.code})
                    continue
                if ours["error"] is not None:
                    differences.append({"table": target["name"], "column": field["name"],
                                        "independent_error": ours["error"],
                                        "projection": scalar(theirs)})
                    continue
                if scalar(ours["value"]) != scalar(theirs) or ours["storage"] != storage_of(theirs):
                    differences.append({"table": target["name"], "column": field["name"],
                                        "independent": scalar(ours["value"]),
                                        "projection": scalar(theirs)})
    return differences


def check_receipt(expected, receipt):
    """核对“行数和外键都过”的前提，并独立复算内容指纹。"""
    issues = []
    if receipt.get("status") != "passed" or receipt.get("candidate") is None:
        return [{"issue": "not_passed", "status": receipt.get("status"), "error": receipt.get("error")}]
    evidence = {table["table"]: table for table in receipt["tables"]}
    for table in expected["tables"]:
        entry = evidence.get(table["table"])
        if entry is None:
            issues.append({"issue": "table_missing", "table": table["table"]})
        elif entry["rows"] != len(table["rows"]):
            issues.append({"issue": "row_count", "table": table["table"],
                           "receipt": entry["rows"], "independent": len(table["rows"])})
    for table in expected["evidence"]:
        entry = evidence.get(table["table"])
        if entry is not None and entry["content_sha256"] != table["content_sha256"]:
            issues.append({"issue": "content_sha256", "table": table["table"],
                           "receipt": entry["content_sha256"], "independent": table["content_sha256"]})
    return issues


def _source_tables(seed):
    """由种子驱动，但按位置轮换边界值，保证四类边界每个种子都命中。"""
    rng = random.Random(seed)
    nodes = [
        ("a", rng.randrange(1, 4), ["plain", "42", None, "", "007-ünï"][seed % 5],
         [b"\x00\xf3", None, b"", b"\x11\x22"][seed % 4]),
        ("b", rng.randrange(1, 4), ["42", None, "", "plain", "007-ünï"][seed % 5],
         [b"\x00", b"\x00\xf3", b"\x11", None][seed % 4]),
        ("c", rng.randrange(1, 4), ["", "plain", "42", None, "007-ünï"][seed % 5],
         [None, b"\x11", b"\x00\xf3", b""][seed % 4]),
        ("d", 1, "42", b"\x11"),
    ]
    node_keys = [(row[0], row[1]) for row in nodes]
    # 保证前两组复合键的第二个分量互不相近，方便对照挑出标志行。
    while node_keys[1][1] == node_keys[0][1]:
        nodes[1] = ("b", nodes[1][1] + 1, nodes[1][2], nodes[1][3])
        node_keys = [(row[0], row[1]) for row in nodes]
    mass_text = ["1250", "0", None, "-7", "99"]
    count_int = [rng.randint(-10 ** 6, 10 ** 6), 17, -3, 99]
    ratio = [1.5, -2.5, 0.25, 1e-3, 3.0]
    labels = ["0017", "12abc", "", "x-ünï", "42"]
    payloads = [b"\x00\xf3", b"", None, b"\x00"]
    any_values = [7, "42", 2.5, b"\x00\xf3", None, -19]
    numeric = ["00042", "1e2", "3.0", "12abc", " 3", "+3"]
    measure = []
    for index in range(8):
        measure.append((
            index + 1,
            mass_text[index % len(mass_text)],
            rng.randint(-(2 ** 53), 2 ** 53),
            INTEGER_EXTREMES[index % 2],
            count_int[index % len(count_int)],
            ratio[index % len(ratio)],
            labels[index % len(labels)],
            payloads[index % len(payloads)],
            any_values[index % len(any_values)],
            numeric[index % len(numeric)],
        ))
    probe = [
        (1, "r", node_keys[0][0], node_keys[0][1], "child", 5),
        (2, "r", None, None, None, None),
        (3, "r", node_keys[2][0], None, None, 0),
        (4, "s", None, node_keys[2][1], None, -8),
        (10, "n0", None, None, "orphan", 3),
        (11, "n1", None, None, None, None),
        (12, "n2", node_keys[1][0], None, "partial", -8),
    ]
    return [
        {"name": "node", "columns": ["scope", "n", "label", "payload"], "key": ["scope", "n"],
         "create": 'CREATE TABLE node (scope TEXT, n INTEGER, label TEXT, payload BLOB, '
                   'PRIMARY KEY (scope, n)) WITHOUT ROWID',
         "rows": nodes},
        {"name": "measure", "columns": ["id", "mass_text", "mass_int", "big_int", "count_int",
                                        "ratio", "label", "blob_col", "any_col", "num_col"],
         "key": ["id"],
         "create": 'CREATE TABLE measure (id INTEGER PRIMARY KEY, mass_text TEXT, mass_int INTEGER, '
                   'big_int INTEGER, count_int INTEGER, ratio REAL, label TEXT, blob_col BLOB, '
                   'any_col, num_col NUMERIC)',
         "rows": measure},
        {"name": "probe", "columns": ["pid", "tag", "scope", "n", "note", "qty"], "key": ["pid", "tag"],
         "create": 'CREATE TABLE probe (pid INTEGER, tag TEXT, scope TEXT, n INTEGER, note TEXT, qty INTEGER, '
                   'PRIMARY KEY (pid, tag), FOREIGN KEY (scope, n) REFERENCES node(scope, n)) WITHOUT ROWID',
         "rows": probe},
    ]


def _image(tables):
    with image_connection() as db:
        db.execute("PRAGMA foreign_keys=ON")
        for table in tables:
            db.execute(table["create"])
        for table in tables:
            columns = ", ".join(map(quote, table["columns"]))
            placeholders = ", ".join("?" for _ in table["columns"])
            db.executemany("INSERT INTO %s (%s) VALUES (%s)" % (
                quote(table["name"]), columns, placeholders), table["rows"])
        return db.serialize()


def plan_draft():
    """与 sample() 配套的计划草稿；冻结时会补全缺省字段。"""
    def field(name, kind, column, cast="keep", required=False):
        return {"name": name, "kind": kind, "required": required,
                "from": {"column": column, "cast": cast}}

    literal = {"name": "unit", "kind": "TEXT", "required": False, "from": {"literal": "mg"}}
    return {"source": None, "title": "静默漂移校验样本", "omit": [], "targets": [
        {"name": "node_v2", "source": "node", "key": ["scope", "n"], "indexes": [], "foreign": [],
         "columns": [field("scope", "TEXT", "scope"), field("n", "INTEGER", "n"),
                     field("label", "TEXT", "label"), field("payload", "BLOB", "payload")]},
        {"name": "measure_v2", "source": "measure", "key": ["id"], "indexes": [], "foreign": [],
         "columns": [field("id", "INTEGER", "id"),
                     field("mass_mg", "INTEGER", "mass_text", "text_integer"),
                     field("mass_label", "TEXT", "count_int", "integer_text"),
                     field("mass_real", "REAL", "mass_int", "integer_real"),
                     field("count_value", "INTEGER", "count_int"),
                     field("big", "INTEGER", "big_int"),
                     field("ratio", "REAL", "ratio"),
                     field("label", "TEXT", "label"),
                     field("blob_col", "BLOB", "blob_col"),
                     field("any_col", "ANY", "any_col"),
                     field("num_col", "ANY", "num_col"),
                     literal]},
        {"name": "probe_v2", "source": "probe", "key": ["pid", "tag"], "indexes": [],
         "foreign": [{"columns": ["scope", "n"], "table": "node_v2", "references": ["scope", "n"]}],
         "columns": [field("pid", "INTEGER", "pid"), field("tag", "TEXT", "tag"),
                     field("scope", "TEXT", "scope"), field("n", "INTEGER", "n"),
                     field("note", "TEXT", "note"), field("qty", "INTEGER", "qty")]},
    ]}


def sample(seed=1):
    """生成覆盖亲和性、BLOB、复合主键和含 NULL 外键的源与计划草稿。"""
    tables = _source_tables(seed)
    return {"seed": seed, "tables": tables, "image": _image(tables), "plan": plan_draft()}


# 对照：候选行数与外键都通过，但某类存储类型或值被悄悄改掉。
CONTROLS = {
    "affinity_integer_to_text": {
        "columns": {"measure_v2": {"mass_mg": "TEXT"}},
        "expect": [("measure_v2", "mass_mg", "storage")],
        "why": "计划声明 INTEGER，候选却按 TEXT 亲和性把整数存成文本。"},
    "affinity_text_to_integer": {
        "columns": {"measure_v2": {"mass_label": "INTEGER"}},
        "expect": [("measure_v2", "mass_label", "storage")],
        "why": "计划声明 TEXT，候选的 INTEGER 亲和性把数字文本收成整数。"},
    "blob_as_text": {
        "columns": {"node_v2": {"payload": "TEXT"}},
        "expect": [("node_v2", "payload", "storage")],
        "why": "BLOB 被按文本写入，二进制存储类型消失。"},
    "value_shift": {
        "columns": {},
        "vary_qty": 1,
        "expect": [("probe_v2", "qty", "value")],
        "why": "复合主键和外键完好，但数量列的值被挪了 1。"},
    "null_as_empty": {
        "columns": {},
        "empty_note": True,
        "expect": [("probe_v2", "note", "storage")],
        "why": "含空引用行的 NULL 被换成空文本，空与空串不再可辨。"},
    "any_keeps_text": {
        "columns": {"measure_v2": {"count_value": "ANY"}},
        "expect": [("measure_v2", "count_value", "storage")],
        "why": "目标声明 INTEGER，候选的 ANY 列却把整数按文本存下。"},
}


def _declaration(column, kind, key):
    declaration = "%s %s" % (quote(column["name"]), kind)
    if column.get("required") or column["name"] in key:
        declaration += " NOT NULL"
    return declaration


def _control_value(control, target, column, value):
    """只对被对照盯住的列做可见的存储类型改动，行数与外键不变。"""
    if control.get("vary_qty") and target == "probe_v2" and column == "qty" and type(value) is int:
        return value + control["vary_qty"]
    if control.get("empty_note") and target == "probe_v2" and column == "note" and value is None:
        return ""
    if (control["columns"].get(target, {}).get(column) == "ANY" and target == "measure_v2"
            and column == "count_value" and type(value) is int):
        return str(value)
    if control["columns"].get(target, {}).get(column) == "TEXT" and type(value) is bytes:
        return value.decode("latin-1")
    return value


def _create_table(target, declarations):
    body = declarations + ["PRIMARY KEY (%s)" % ", ".join(map(quote, target["key"]))]
    for ref in target["foreign"]:
        body.append("FOREIGN KEY (%s) REFERENCES %s (%s)" % (
            ", ".join(map(quote, ref["columns"])), quote(ref["table"]),
            ", ".join(map(quote, ref["references"]))))
    return "CREATE TABLE %s (%s) STRICT, WITHOUT ROWID" % (quote(target["name"]), ", ".join(body))


def control_candidate(plan, baseline_image, name):
    """以真实通过候选为底稿，只按对照改声明或改值，行数与外键保持不变。"""
    control = CONTROLS[name]
    baseline = read_candidate(baseline_image, plan)
    tables = {table["table"]: table["rows"] for table in baseline["tables"]}
    statements = []
    for target in plan["targets"]:
        overrides = control["columns"].get(target["name"], {})
        key = set(target["key"])
        declarations = [_declaration(column, overrides.get(column["name"], column["kind"]), key)
                        for column in target["columns"]]
        statements.append(_create_table(target, declarations))
    with image_connection() as db:
        for statement in statements:
            db.execute(statement)
        db.execute("BEGIN")
        for target in plan["targets"]:
            columns = [c["name"] for c in target["columns"]]
            rows = [[_control_value(control, target["name"], column, row["cells"][column]["value"])
                     for column in columns] for row in tables[target["name"]]]
            placeholders = ", ".join("?" for _ in columns)
            db.executemany("INSERT INTO %s (%s) VALUES (%s)" % (
                quote(target["name"]), ", ".join(map(quote, columns)), placeholders), rows)
        db.execute("COMMIT")
        return db.serialize()


def minimal_repro(finding, item, column_name=None):
    """把触发压缩成一条来源最小行，再给出该行独立推出的期望。"""
    source_row = finding["source_row"]
    if source_row is None:
        return {"source_table": finding["source_table"], "target_table": finding["table"],
                "source_key": finding.get("source_key"), "projection": finding.get("projection"),
                "insert_statements": [], "row": None,
                "note": "该漂移来自候选自身，不在来源行上。"}
    columns = list(source_row.keys())
    expected = []
    for column in item["target"]["columns"]:
        rule = column["from"]
        if "column" in rule:
            cell = expected_cell(column, source_row[rule["column"]]["value"], column["name"] in item["target"]["key"])
            expected.append({"target": column["name"], "target_kind": column["kind"],
                             "source_column": rule["column"],
                             "source_storage": source_row[rule["column"]]["storage"],
                             "source_value": scalar(source_row[rule["column"]]["value"]),
                             "expected": scalar(cell["value"]), "expected_storage": cell["storage"]})
        else:
            cell = expected_cell(column, None, False)
            expected.append({"target": column["name"], "target_kind": column["kind"],
                             "literal": column["from"]["literal"], "expected": scalar(cell["value"]),
                             "expected_storage": cell["storage"]})
    focused = [cell for cell in expected if cell["target"] == column_name] if column_name else expected
    return {"source_table": finding["source_table"], "target_table": finding["table"],
            "source_key": finding["source_key"], "projection": finding.get("projection"),
            "insert_statements": [source_insert(finding["source_table"], columns, source_row)],
            "row": focused, "expected": finding.get("expected"), "actual": finding.get("actual")}


def baseline_image(plan, expected):
    """只按稳健投影写出的“通过”基线，用于生成对照候选。"""
    with image_connection() as db:
        for item in expected["tables"]:
            target = item["target"]
            key = set(target["key"])
            db.execute(_create_table(target, [_declaration(c, c["kind"], key) for c in target["columns"]]))
        db.execute("BEGIN")
        for item in expected["tables"]:
            rows = [[row["cells"][c["name"]]["value"] for c in item["target"]["columns"]]
                    for row in item["rows"]]
            placeholders = ", ".join("?" for _ in item["columns"])
            db.executemany("INSERT INTO %s (%s) VALUES (%s)" % (
                quote(item["table"]), ", ".join(map(quote, item["columns"])), placeholders), rows)
        db.execute("COMMIT")
        return db.serialize()


def coverage(facts, tables):
    """确认样本确实覆盖亲和性、BLOB、复合主键和含 NULL 的外键。"""
    kinds = set()
    composite = [table["name"] for table in tables if len(table["key"]) > 1]
    foreign = [table["name"] for table in tables if "FOREIGN KEY" in table["create"]]
    nullable_reference = False
    if "probe" in facts:
        nullable_reference = any(row["scope"]["value"] is None or row["n"]["value"] is None
                                 for row in facts["probe"])
    varied = {"integer": set(), "real": set(), "text": set(), "blob": set()}
    for rows in facts.values():
        for row in rows:
            for column, cell in row.items():
                kinds.add(cell["storage"])
                if cell["storage"] in varied:
                    varied[cell["storage"]].add(column)
    return {"storage_types": sorted(kinds), "composite_keys": composite,
            "foreign_keys": foreign, "nullable_reference_rows": nullable_reference,
            "blob_present": "blob" in kinds, "columns_by_storage": {k: sorted(v) for k, v in varied.items()},
            "all": kinds >= set(STORAGE.values()) and bool(composite) and bool(foreign) and nullable_reference}


def _minimal_for(findings, expected, table, column):
    for finding in findings:
        if finding["table"] != table or finding["column"] != column:
            continue
        for item in expected["tables"]:
            if item["table"] == table:
                row = next(r for r in item["rows"] if r["key_scalars"] == finding["source_key"])
                return minimal_repro({**finding, "source_row": row["source_row"]}, item, column)
    return None


def register_existing(store, sample_data):
    """登记样本来源；重复登记返回同一个目录，不产生第二份制品。"""
    from . import cartridges
    return cartridges.register(store, "静默漂移校验 %d" % sample_data["seed"], sample_data["image"])


def run(store, sample_data, read_image, *, controls_enabled=True):
    """跑一遍完整演练，再用独立期望逐格对照并解释静默变化。"""
    from . import blueprints, rehearsal  # 延迟导入，避免与 api 循环。

    cartridge = register_existing(store, sample_data)
    plan = blueprints.prepare(store, {**sample_data["plan"], "source": cartridge["digest"]})
    entry = rehearsal.execute(store, plan["id"])
    receipt = entry["receipt"]
    result = {"seed": sample_data["seed"], "source": cartridge["digest"],
              "blueprint": plan["id"], "rehearsal": entry["id"],
              "status": receipt["status"], "rows": {}, "foreign_keys": [], "integrity": None,
              "issues": [], "findings": [], "minimal": [], "coverage": {}, "controls": []}
    if receipt["status"] != "passed":
        result["issues"] = check_receipt({"tables": [], "evidence": []}, receipt)
        result["error"] = receipt.get("error")
        return result
    image = read_image(receipt["candidate"])
    facts = source_facts(sample_data["image"], sample_data["tables"])
    expected = oracle(plan["plan"], facts)
    candidate = read_candidate(image, plan["plan"])
    result.update({
        "rows": row_counts(image, plan["plan"]),
        "foreign_keys": candidate["foreign_key_violations"],
        "integrity": integrity_ok(image),
        "issues": check_receipt(expected, receipt),
        "findings": diff(plan["plan"], facts, expected, candidate),
        "coverage": coverage(facts, sample_data["tables"]),
        "candidate": receipt["candidate"],
        "projection_agreement": projector_agreement(plan["plan"], facts),
    })
    for finding in result["findings"]:
        for item in expected["tables"]:
            if item["table"] == finding["table"]:
                row = next(r for r in item["rows"] if r["key_scalars"] == finding["source_key"])
                result["minimal"].append({**minimal_repro({**finding, "source_row": row["source_row"]}, item),
                                          "variation": finding["variation"]})
                break
        if len(result["minimal"]) >= 5:
            break
    if controls_enabled:
        result["controls"] = controls_for(plan["plan"], facts, expected,
                                          baseline_image(plan["plan"], expected), cartridge["digest"])
    return result


def controls_for(plan, facts, expected, baseline, source, names=None):
    """按给定计划与基线，逐条生成对照候选并收集证据。"""
    result = []
    baseline_rows = row_counts(baseline, plan)
    baseline_fingerprint = candidate_fingerprint(read_candidate(baseline, plan), plan)
    for name in names or CONTROLS:
        spec = CONTROLS[name]
        image = control_candidate(plan, baseline, name)
        candidate = read_candidate(image, plan)
        findings = diff(plan, facts, expected, candidate)
        table, column, variation = next(tuple(item) for item in spec["expect"])
        minimal = _minimal_for(findings, expected, table, column)
        rows = row_counts(image, plan)
        result.append({
            "control": name, "why": spec["why"], "source": source,
            "rows": rows, "same_rows": rows == baseline_rows,
            "foreign_key_violations": len(candidate["foreign_key_violations"]),
            "integrity": integrity_ok(image),
            "fingerprint_matches_baseline": candidate_fingerprint(candidate, plan) == baseline_fingerprint,
            "caught": len(findings),
            "variations": sorted({(f["table"], f["column"], f["variation"]) for f in findings}),
            "expected_variation": [table, column, variation],
            "detected": minimal is not None,
            "minimal": minimal})
    return result


def summary(result):
    """一份适合写入验证输出和 README 的短结论文本。"""
    lines = ["seed %d: 候选 %s；行数 %s；外键违反 %d；完整性 %s；独立指纹差异 %d" % (
        result["seed"], result["status"], result["rows"], len(result["foreign_keys"]),
        result["integrity"], len(result["issues"]))]
    lines.append("覆盖: %s" % ("全部" if result["coverage"].get("all") else "不足"))
    lines.append("独立期望与现有投影器分歧: %d 格" % len(result.get("projection_agreement", [])))
    lines.append("真实候选静默漂移: %d 处" % len(result["findings"]))
    for control in result["controls"]:
        lines.append("- %s: 行数不变=%s 外键=0 完整性=%s 指纹跳变=%s 抓到=%d %s" % (
            control["control"], control["same_rows"], control["integrity"],
            not control["fingerprint_matches_baseline"], control["caught"],
            "已抓到" if control["detected"] else "漏掉"))
    return "\n".join(lines)


def verify(store, seed, read_image):
    """执行一次带对照的校验，并给出可判定的通过结果。"""
    result = run(store, sample(seed), read_image)
    controls_ok = all(control["detected"] and control["same_rows"]
                      and control["foreign_key_violations"] == 0 and control["integrity"]
                      for control in result["controls"])
    result["ok"] = bool(result["status"] == "passed" and result["coverage"].get("all")
                        and not result["issues"] and not result["findings"]
                        and not result["projection_agreement"] and controls_ok
                        and len(result["controls"]) == len(CONTROLS))
    return result


def main(argv=None):
    import argparse
    import json
    import tempfile
    from pathlib import Path as _Path

    from .control import Control
    from .store import Store

    parser = argparse.ArgumentParser(description="生成式静默漂移校验")
    parser.add_argument("seeds", nargs="*", type=int, default=[1], help="随机种子，可给多个")
    parser.add_argument("--json", action="store_true", help="输出完整报告")
    parser.add_argument("--control", choices=sorted(CONTROLS), help="只看一条对照候选的漂移证据")
    args = parser.parse_args(argv)
    seeds = args.seeds or [1]
    reports = []
    with tempfile.TemporaryDirectory(prefix="tenon-drift-") as tmp:
        store = Store(Control(_Path(tmp) / "control.sqlite"))
        for seed in seeds:
            reports.append(verify(store, seed, store.image))
    if args.control:
        match = next((control for report in reports for control in report["controls"]
                      if control["control"] == args.control), None)
        if match is None:
            print(json.dumps({"error": "该对照未生成"}, ensure_ascii=False))
            return 1
        print(json.dumps(match, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if match["detected"] else 1
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for report in reports:
            print(summary(report))
            print("结论: %s\n" % ("通过" if report["ok"] else "失败"))
    return 0 if all(report["ok"] for report in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
