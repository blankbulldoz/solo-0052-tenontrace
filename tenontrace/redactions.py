"""Hidden-value comparison exports for external on-call reviewers.

An export grant holds a random secret that never leaves the control database.
Redacted columns are replaced inside an export by keyed HMAC tags scoped to
that single grant, so two candidates produced under the same grant can be
checked for equality or change without ever exposing the original values.
Tags from different grants are unlinkable, which also defeats reverse lookup
of low-cardinality enumeration constants.
"""
import hmac
import secrets

from .bounds import TABLES
from .engine import image_connection
from .errors import require
from .names import name
from .rows import read_rows
from .shapes import array, boolean, object_fields
from .wire import encode, scalar

GRANT_BYTES = 32
TAG_BYTES = 16
TAG_PREFIX = "hmac16"
NULL_TAG = "null"
EQUAL = "equal"
CHANGED = "changed"
UNDECIDED = "undecided"


def new_secret():
    return secrets.token_bytes(GRANT_BYTES)


def normalize_scope(raw):
    object_fields(raw, ("redactions",))
    redactions = []
    for entry in array(raw["redactions"], 1, TABLES):
        object_fields(entry, ("table", "columns"), ("allow_missing",))
        columns = [name(column) for column in array(entry["columns"], 1, TABLES)]
        require(len(set(columns)) == len(columns), "redaction_duplicate", "同一表的隐藏列不能重复。",
                table=entry["table"])
        redactions.append({"table": name(entry["table"]), "columns": columns,
                           "allow_missing": boolean(entry.get("allow_missing", False))})
    tables = [entry["table"] for entry in redactions]
    require(len(set(tables)) == len(tables), "redaction_duplicate", "隐藏表条目不能重复。")
    return {"format": 1, "redactions": redactions}


def grant_view(grant):
    """Return the stored grant without its secret, suitable for API responses."""
    return {"id": grant["id"], "scope": grant["scope"], "created": grant["created"]}


def _plan_index(store, rehearsal_entry):
    return store.blueprint(rehearsal_entry["blueprint"])["plan"]["targets"]


def _redaction_index(scope):
    return {entry["table"]: entry for entry in scope["redactions"]}


def _validate_scope(scope, left_targets, right_targets):
    plans = {side: {table["name"]: table for table in targets}
             for side, targets in (("left", left_targets), ("right", right_targets))}
    for entry in scope["redactions"]:
        for side, targets in plans.items():
            table = targets.get(entry["table"])
            if table is None:
                require(entry["allow_missing"], "redaction_scope", "隐藏范围引用了候选中不存在的表。",
                        side=side, table=entry["table"])
                continue
            available = {column["name"] for column in table["columns"]}
            for column in entry["columns"]:
                require(column in available, "redaction_scope", "隐藏范围引用了候选中不存在的列。",
                        side=side, table=entry["table"], column=column)


def value_tag(secret, table, column, value):
    """Keyed tag for one scalar. NULL is a fixed marker, never an HMAC input."""
    if value is None:
        return NULL_TAG
    context = encode(["redact-v1", table, column, scalar(value)])
    return TAG_PREFIX + hmac.new(secret, context.encode(), "sha256").digest()[:TAG_BYTES].hex()


def _read_candidate(store, checksum, plan_targets):
    """Read every target table into ordered rows keyed by the declared key."""
    data = store.image(checksum)
    result = {}
    with image_connection(data) as db:
        for table in plan_targets:
            names = [column["name"] for column in table["columns"]]
            rows = {}
            for row in read_rows(db, table["name"], names, table["key"]):
                values = dict(zip(names, row))
                key = tuple(row[names.index(key)] for key in table["key"])
                rows[key] = values
            result[table["name"]] = {"key": list(table["key"]), "columns": names, "rows": rows}
    return result


def _cell_verdict(left_tag, right_tag):
    if left_tag is None or right_tag is None:
        return UNDECIDED
    if left_tag == NULL_TAG and right_tag == NULL_TAG:
        return EQUAL
    return EQUAL if hmac.compare_digest(left_tag, right_tag) else CHANGED


def _row_verdict(verdicts):
    if not verdicts or any(value == UNDECIDED for value in verdicts):
        return UNDECIDED
    return CHANGED if any(value == CHANGED for value in verdicts) else EQUAL


def _export_rows(secret, table_name, hidden_columns, left_table, right_table):
    keys = sorted(set(left_table["rows"]) | set(right_table["rows"]))
    rows = []
    for key in keys:
        left_row = left_table["rows"].get(key)
        right_row = right_table["rows"].get(key)
        cells = []
        for column in hidden_columns:
            left_tag = None if left_row is None else value_tag(
                secret, table_name, column, left_row.get(column))
            right_tag = None if right_row is None else value_tag(
                secret, table_name, column, right_row.get(column))
            cells.append({"column": column, "left": left_tag, "right": right_tag,
                          "verdict": _cell_verdict(left_tag, right_tag)})
        rows.append({"key": list(key), "present": {"left": left_row is not None, "right": right_row is not None},
                     "cells": cells, "verdict": _row_verdict([cell["verdict"] for cell in cells])})
    return rows


def build_export(store, grant, left_entry, right_entry):
    left_receipt, right_receipt = left_entry["receipt"], right_entry["receipt"]
    require(left_receipt["status"] == right_receipt["status"] == "passed", "comparison_blocked",
            "只能导出两个通过的演练。")
    scope = grant["scope"]
    left_targets, right_targets = _plan_index(store, left_entry), _plan_index(store, right_entry)
    _validate_scope(scope, left_targets, right_targets)
    hidden = _redaction_index(scope)
    left_data = _read_candidate(store, left_receipt["candidate"], left_targets)
    right_data = _read_candidate(store, right_receipt["candidate"], right_targets)

    tables = []
    for table_name in sorted(hidden):
        entry = hidden[table_name]
        left_table = left_data.get(table_name)
        right_table = right_data.get(table_name)
        if left_table is None or right_table is None:
            require(entry["allow_missing"], "redaction_scope", "隐藏范围引用了候选中不存在的表。",
                    table=table_name)
            tables.append({"table": table_name, "state": UNDECIDED,
                           "hidden_columns": entry["columns"], "rows": []})
            continue
        columns = [column for column in entry["columns"]
                   if column in left_table["columns"] and column in right_table["columns"]]
        rows = _export_rows(grant["secret"], table_name, columns, left_table, right_table)
        state = _row_verdict([row["verdict"] for row in rows]) if rows else EQUAL
        tables.append({"table": table_name, "state": state,
                       "hidden_columns": entry["columns"], "rows": rows})

    return {
        "format": 1,
        "kind": "redacted_compare",
        "grant": grant_view(grant),
        "left": {"rehearsal": left_entry["id"], "candidate": left_receipt["candidate"],
                 "plan_sha256": left_receipt["plan_sha256"]},
        "right": {"rehearsal": right_entry["id"], "candidate": right_receipt["candidate"],
                  "plan_sha256": right_receipt["plan_sha256"]},
        "same_source": left_receipt["source"] == right_receipt["source"],
        "redaction": {"null_marker": NULL_TAG, "tag": TAG_PREFIX, "tag_bytes": TAG_BYTES,
                      "note": "标签由授权内随机密钥生成，仅可在同一授权内核对；空值使用固定标记。"},
        "tables": tables,
    }


def issue(store, grant_id, left_id, right_id):
    grant = store.export_grant(grant_id)
    left = store.rehearsal(left_id)
    right = store.rehearsal(right_id)
    require(left_id != right_id, "export_same_rehearsal", "脱敏对照需要两份不同的演练凭证。")
    document = build_export(store, grant, left, right)
    saved = store.add_export_issue(grant, left, right, document)
    return {"issue": saved["id"], **document}


def issue_document(store, issue_id):
    saved = store.export_issue(issue_id)
    return saved["document"]
