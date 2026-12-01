from . import audits
from .errors import DomainError, require
from .records import identifier
from .wire import digest, encode


def plan_for(store, imprint):
    """Resolve the frozen plan a sealed artifact claims to come from, verifying its bindings."""
    certificate = imprint["certificate"]
    body = {key: value for key, value in certificate.items() if key != "certificate_sha256"}
    require(digest(encode(body).encode()) == certificate.get("certificate_sha256"), "certificate_tampered",
            "封存凭证自身摘要不符，拒绝据此重建。", status=409)
    entry, blueprint = store.rehearsal_plan(imprint["rehearsal"])
    require(entry["receipt"]["status"] == "passed", "audit_ineligible", "封存凭证的演练未通过。", status=409)
    plan = blueprint["plan"]
    require(digest(encode(plan).encode()) == certificate.get("plan_sha256"), "plan_tampered",
            "冻结计划摘要与封存凭证不符，拒绝据此重建。", status=409)
    require(entry["candidate"] == certificate.get("candidate"), "audit_candidate",
            "演练候选与封存凭证不符。", status=409)
    source = plan["source"]
    require(source == certificate["source"], "audit_source",
            "冻结计划的来源与封存凭证不符。", status=409)
    origin = store.cartridge(source)
    return blueprint, {"source": source, "targets": plan["targets"],
                       "origins": {table["name"]: table for table in origin["catalog"]["tables"]}}, entry


def lanes_for(store, checksum):
    with store.control.connection() as db:
        lanes = list(db.execute("SELECT name,origin,active,generation FROM lane ORDER BY name"))
        events = list(db.execute(
            "SELECT lane,generation,action,before,after,imprint FROM lane_event ORDER BY lane,generation"))
    report = []
    for lane in lanes:
        touched = [dict(event) for event in events if event["lane"] == lane["name"]]
        seen = any(event["before"] == checksum or event["after"] == checksum for event in touched)
        if lane["active"] == checksum:
            state, action = "active", "当前指针引用损坏件：先回退前驱恢复来源，再以修复件重新封存切换。"
        elif lane["origin"] == checksum:
            state, action = "origin", "通道来源即损坏件：该通道不能继续切换，需以完整来源重建通道。"
        elif seen:
            state, action = "historical", "损坏件只出现在历史事件：保留事件与摘要，代数不回拨，后续切换照常。"
        else:
            state, action = "unrelated", "通道未引用该制品，无需处置。"
        report.append({"lane": lane["name"], "generation": lane["generation"], "state": state,
                       "action": action, "events": len(touched)})
    return report


ACTIONS = {
    "identical": "字节与封存摘要一致：原下载引用可继续使用。",
    "equivalent_new_bytes": "语义与凭证一致但字节不同：原封存摘要的下载引用作废，改用修复摘要交付。",
    "diverged": "重建内容与凭证不一致：拒绝以修复件替换，原下载引用作废，需重新演练封存。",
    "rebuild_failed": "重建未能完成：原下载引用作废，先修复来源或控制库再重试。",
    "quarantined": "原下载引用作废：损坏件不得再交付。",
}


def settlement(store, imprint, findings, *, outcome, repaired=None, evidence=None):
    checksum = imprint["checksum"]
    action = ACTIONS[outcome]
    if outcome == "equivalent_new_bytes" and repaired:
        action = (f"语义与凭证一致但字节不同：封存摘要 {checksum[:12]} 的下载引用作废，"
                  f"改用修复摘要 {repaired[:12]} 交付。")
    return {"outcome": outcome, "findings": findings, "evidence": evidence or [], "repaired": repaired,
            "reference": {"status": "usable" if outcome == "identical" else "void", "action": action},
            "lanes": lanes_for(store, checksum)}


def corrupted(store, imprint, report):
    store.add_audit(imprint["id"], "quarantine", scope="download", expected=imprint["checksum"],
                    observed=report["observed"], findings=report["findings"], bytes_=report["bytes"],
                    disposition=None)
    report["disposition"] = settlement(store, imprint, report["findings"], outcome="quarantined")
    raise DomainError("image_corrupt", "封存镜像未通过下载核对，已隔离。", status=409, details=report)


def guard(store, imprint, data):
    """Verify stored bytes against the sealed certificate before handing them out."""
    if data is None:
        corrupted(store, imprint, {"imprint": imprint["id"], "checksum": imprint["checksum"],
                                   "observed": None, "bytes": 0, "readable": False, "status": "corrupt",
                                   "findings": [{"code": "byte_mismatch", "detail": "封存摘要的字节不在控制库中。"}]})
    try:
        _, plan, _ = plan_for(store, imprint)
    except DomainError as exc:
        corrupted(store, imprint, {"imprint": imprint["id"], "checksum": imprint["checksum"],
                                   "observed": digest(data), "bytes": len(data), "readable": False,
                                   "status": "corrupt", "findings": [{"code": "plan_missing", "detail": str(exc)}]})
    findings, readable = audits.inspect(data, expected=imprint["checksum"], plan=plan,
                                        receipt=imprint["certificate"])
    report = {"imprint": imprint["id"], "checksum": imprint["checksum"], "observed": digest(data),
              "bytes": len(data), "readable": readable, "status": "corrupt" if findings else "intact",
              "findings": [{"explanation": audits.DIAGNOSIS.get(item["code"], ""), **item} for item in findings]}
    if findings:
        corrupted(store, imprint, report)
    store.add_audit(imprint["id"], "verify", scope="download", expected=imprint["checksum"],
                    observed=report["observed"], findings=[], bytes_=len(data),
                    disposition=encode({"status": "served"}))
    return data


def source_bytes(store, plan):
    data = store.raw_image(plan["source"])
    if data is None or digest(data) != plan["source"]:
        raise audits.RebuildFailure("source", DomainError(
            "source_corrupt", "登记来源镜像缺失或已被改写，无法从计划重建。"))
    return data


def repair(store, imprint, *, page_size=None):
    """Rebuild from the frozen plan and classify the result against the sealed certificate."""
    try:
        _, plan, _ = plan_for(store, imprint)
    except DomainError as exc:
        findings = [{"code": "plan_missing", "detail": str(exc)}]
        return _failed(store, imprint, findings, None, "rebuild_failed", exc)
    sealed = store.raw_image(imprint["checksum"])
    if sealed is None:
        findings = [{"code": "byte_mismatch", "detail": "封存摘要的字节不在控制库中。"}]
    else:
        findings, _ = audits.inspect(sealed, expected=imprint["checksum"], plan=plan,
                                     receipt=imprint["certificate"])
    if not findings:
        return {"imprint": imprint["id"], "checksum": imprint["checksum"], "status": "intact",
                "certificate": imprint["certificate"],
                "disposition": settlement(store, imprint, [], outcome="identical")}
    try:
        data, evidence = audits.rebuild(source_bytes(store, plan), plan, page_size=page_size)
    except audits.RebuildFailure as exc:
        return _failed(store, imprint, findings, exc, "rebuild_failed",
                       DomainError(exc.error.code, str(exc.error), details={
                           "stage": exc.stage, **exc.error.payload()}))
    observed = digest(data)
    divergence, _ = audits.inspect(data, expected=observed, plan=plan, receipt=imprint["certificate"])
    if divergence:
        report = {"imprint": imprint["id"], "checksum": imprint["checksum"], "certificate": imprint["certificate"],
                  "status": "diverged", "findings": divergence, "rebuilt": observed, "bytes": len(data),
                  "disposition": settlement(store, imprint, findings, outcome="diverged", repaired=observed,
                                            evidence=evidence)}
        store.add_audit(imprint["id"], "rebuild", scope="plan", expected=imprint["checksum"], observed=observed,
                        bytes_=len(data), findings=divergence, disposition=encode(report["disposition"]["reference"]))
        raise DomainError("repair_diverged", "重建内容与封存凭证不一致，拒绝替换。", status=409, details=report)
    outcome = "identical" if observed == imprint["checksum"] else "equivalent_new_bytes"
    store.restore_image(observed, data)
    store.add_audit(imprint["id"], "rebuild", scope="plan", expected=imprint["checksum"], observed=observed,
                    bytes_=len(data), findings=findings, disposition=None)
    store.add_audit(imprint["id"], "repair", scope="plan", expected=imprint["checksum"], observed=observed,
                    bytes_=len(data), findings=[], disposition=encode(
                        settlement(store, imprint, findings, outcome=outcome, repaired=observed)["reference"]))
    report = {"imprint": imprint["id"], "checksum": imprint["checksum"], "certificate": imprint["certificate"],
              "status": "restored" if outcome == "identical" else "repaired", "readback": evidence,
              "disposition": settlement(store, imprint, findings, outcome=outcome, repaired=observed,
                                        evidence=evidence)}
    report["artifact"] = {"digest": observed, "bytes": len(data),
                          "download": f"/api/imprints/{imprint['id']}/repair/image"}
    return report


def _failed(store, imprint, findings, exc, outcome, error):
    report = {"imprint": imprint["id"], "checksum": imprint["checksum"], "status": "failed",
              "disposition": settlement(store, imprint, findings, outcome=outcome)}
    if exc is not None:
        report["disposition"]["evidence"] = [{"stage": exc.stage, **exc.error.payload()}]
        report["disposition"]["stage"] = exc.stage
    store.add_audit(imprint["id"], "rebuild", scope="plan", expected=imprint["checksum"], observed=None,
                    bytes_=0, findings=report["disposition"]["evidence"],
                    disposition=encode(report["disposition"]["reference"]))
    raise DomainError(error.code, error.payload()["message"], status=409, details=report)


def repaired_image(store, imprint):
    with store.control.connection() as db:
        row = db.execute("SELECT observed FROM audit_event WHERE imprint=? AND action='repair' "
                         "AND observed IS NOT NULL ORDER BY id DESC LIMIT 1",
                         (identifier(imprint["id"]),)).fetchone()
    require(row is not None, "no_repair", "该封存制品还没有成功的修复制品。", status=409)
    return row["observed"], store.image(row["observed"])


def repair_history(store, imprint):
    events = store.audit(imprint["id"])
    return {"imprint": imprint["id"], "checksum": imprint["checksum"],
            "repairs": [event for event in events if event["action"] == "repair"], "events": events}
