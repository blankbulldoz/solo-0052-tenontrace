"""Explicit document versions for plans, receipts and certificates.

Version 1 is the historic shape: no ``format`` marker, a flat per-table
evidence entry, and a certificate that spreads receipt fields.  Version 2 adds
an explicit ``format`` marker and a per-table ``evidence`` descriptor so later
releases can record what kind of evidence each table carries.

Stored document bytes are never rewritten.  A missing marker means version 1,
so a control database written by the previous release stays readable and keeps
the exact plan digests, candidate checksums and image bindings it already
carried.  A marker outside the supported set still allows reading the record
and downloading its bound image; the actions that would need to interpret the
document are refused with the list of what is unavailable.
"""

from .errors import DomainError, require
from .wire import digest, encode

LEGACY_FORMAT = 1
CURRENT_FORMAT = 2
CERTIFICATE_FORMAT = CURRENT_FORMAT
SUPPORTED_FORMATS = (LEGACY_FORMAT, CURRENT_FORMAT)
EVIDENCE_TYPE = "content"

KINDS = {
    "plan": {"label": "迁移计划", "blocked": "演练",
             "blocked_actions": ["rehearse"], "available_actions": ["read"]},
    "receipt": {"label": "演练凭证", "blocked": "对照与封存",
                "blocked_actions": ["compare", "seal"], "available_actions": ["read"]},
    "certificate": {"label": "封存证书", "blocked": "切换",
                    "blocked_actions": ["activate"], "available_actions": ["read", "download"]},
}


def version(document):
    """Return the explicit format marker, treating an absent marker as version 1."""
    require(isinstance(document, dict), "document", "记录须为 JSON 对象。")
    if "format" not in document:
        return LEGACY_FORMAT
    value = document["format"]
    require(type(value) is int, "document_format", "文档版本须为整数。", format=value)
    return value


def peek(document):
    """The declared marker, or ``None`` when it is not a readable integer."""
    if not isinstance(document, dict):
        return None
    value = document.get("format", LEGACY_FORMAT)
    return value if type(value) is int else None


def refusal(kind, fmt):
    """The explicit answer for a document version this release cannot interpret."""
    meta = KINDS[kind]
    return DomainError(
        "unsupported_format",
        f"{meta['label']}使用版本 {fmt}；当前版本只认识版本 {LEGACY_FORMAT} 与 {CURRENT_FORMAT}。"
        f"该记录及其绑定镜像仍可读取与下载，但无法{meta['blocked']}。",
        status=400,
        details={"kind": kind, "format": fmt, "supported": list(SUPPORTED_FORMATS),
                 "blocked_actions": list(meta["blocked_actions"]),
                 "available_actions": list(meta["available_actions"])},
    )


def supported(kind, document):
    """Validate a stored document before acting on it and return its version."""
    fmt = version(document)
    if fmt not in SUPPORTED_FORMATS:
        raise refusal(kind, fmt)
    return fmt


def annotate(kind, row, document):
    """Describe a stored row with its effective format without rewriting it."""
    result = dict(row)
    raw = peek(document)
    result["format"] = raw
    result["format_supported"] = raw is not None and raw in SUPPORTED_FORMATS
    if not result["format_supported"]:
        result["blocked_actions"] = list(KINDS[kind]["blocked_actions"])
        result["available_actions"] = list(KINDS[kind]["available_actions"])
    return result


def marker(value):
    """A stand-in document for list queries that only extract the format marker."""
    return {} if value is None else {"format": value}


def freeze_format(draft):
    """A newly frozen plan is always stored as the current version."""
    if "format" not in draft:
        return CURRENT_FORMAT
    fmt = version(draft)
    if fmt != CURRENT_FORMAT:
        raise DomainError(
            "unsupported_format",
            f"迁移计划草稿标为版本 {fmt}；新冻结计划只接受版本 {CURRENT_FORMAT}。"
            "既有旧版计划仍可读取和演练；要按新版冻结请移除 format 字段后重新提交。",
            status=400,
            details={"kind": "plan", "format": fmt, "supported": list(SUPPORTED_FORMATS),
                     "blocked_actions": ["freeze"], "available_actions": ["read", "rehearse"]},
        )
    return fmt


def table_evidence(name, actual, schema_sha256):
    """Attach the evidence descriptor that version 2 keeps for every table."""
    return {"table": name, **actual, "schema_sha256": schema_sha256,
            "evidence": {"type": EVIDENCE_TYPE, "format": CURRENT_FORMAT}}


def fact(entry):
    """The comparable facts of a table evidence entry, independent of version."""
    if not isinstance(entry, dict):
        return entry
    return {key: entry[key] for key in ("table", "rows", "content_sha256", "schema_sha256")
            if key in entry}


def evidence_type(entry):
    """What kind of evidence a table carries; version 1 recorded content by convention."""
    if isinstance(entry, dict) and isinstance(entry.get("evidence"), dict):
        return entry["evidence"].get("type")
    return EVIDENCE_TYPE


def annotate_receipt(row):
    """Describe a receipt row, leaving its table evidence exactly as stored."""
    return annotate("receipt", row, row["receipt"])


def certificate(rehearsal, blueprint, receipt):
    """Build a version 2 certificate that keeps the version 1 receipt meaning."""
    receipt_format = supported("receipt", receipt)
    plan_format = receipt.get("plan_format", LEGACY_FORMAT)
    require(type(plan_format) is int and plan_format in SUPPORTED_FORMATS,
            "document_format", "凭证标注的来源计划版本不受支持。", format=plan_format)
    value = {"format": CERTIFICATE_FORMAT, "rehearsal": rehearsal, "blueprint": blueprint,
             "receipt_format": receipt_format, "plan_format": plan_format,
             "source": receipt["source"], "plan_sha256": receipt["plan_sha256"],
             "tables": receipt["tables"], "status": receipt["status"],
             "error": receipt["error"], "candidate": receipt["candidate"]}
    value["certificate_sha256"] = digest(encode(value).encode())
    return value


def verify_certificate(row):
    """Check that a certificate still binds its own content and the sealed image.

    The digest covers exactly the fields that were present when the certificate
    was written, so recomputing over the stored body minus the digest works for
    both the historic version 1 certificate and the version 2 certificate.
    """
    document = row["certificate"]
    body = {key: value for key, value in document.items() if key != "certificate_sha256"}
    require(digest(encode(body).encode()) == document.get("certificate_sha256"),
            "certificate_integrity", "封存证书摘要与保存内容不符。")
    require(document.get("candidate") == row["checksum"],
            "certificate_binding", "封存证书绑定的候选摘要与登记不符。",
            checksum=row["checksum"], candidate=document.get("candidate"))
    return row


def inspect(row):
    """Combine certificate integrity with the version report for one imprint."""
    document = row["certificate"]
    result = annotate("certificate", row, document)
    if result["format_supported"]:
        verify_certificate(row)
    return result


def capabilities(store):
    """What this release can read and write, for the workbench and the API."""
    return {"control_schema": store.control.recorded_version,
            "document_format": CURRENT_FORMAT, "legacy_format": LEGACY_FORMAT,
            "supported": list(SUPPORTED_FORMATS), "evidence_type": EVIDENCE_TYPE,
            "kinds": {kind: {"label": meta["label"],
                             "blocked_actions": list(meta["blocked_actions"]),
                             "available_actions": list(meta["available_actions"])}
                      for kind, meta in KINDS.items()}}
