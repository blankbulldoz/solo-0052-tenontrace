"""控制库维护：盘点镜像归属，清理非交付试跑，把空间归还给卷。

保留规则固定为“先证明保留，再清理其余”：

* 封存凭证绑定的候选摘要必须可用，任何人随时可以下载并核对摘要。
* 通道当前指针、事件前驱与回退链上的镜像必须可用，回退要保持可执行。
* 来源镜像被目录、计划或通道引用时保留。
* 其余通过凭证改写成“已清理”登账，候选字节删除；演练编号不变，
  计划和通道引用不受影响。阻塞凭证本就没有候选，原样保留。
* 清理只删没有任何保留引用的镜像行。SQLite 不会因为删行而缩小主文件，
  所以维护在同一个写事务内完成清理，随后做检查点与 VACUUM；文件尺寸的
  最终回落以关闭连接后重新打开为准，重开验收覆盖这一点。
* 维护可重跑：第二次不再有可清候选，凭证与通道不改变，也不重复登账。
"""
import sqlite3

from .bounds import MAX_LIST
from .errors import DomainError, require
from .wire import decode, encode

TRIAL = "通过凭证未封存，也不在通道当前指针或事件前驱上，属于非交付试跑。"
RECLAIM_WAIT = 2.5
BUSY_TIMEOUT_MS = int(RECLAIM_WAIT * 1000)


def _reasons(db):
    reasons = {}

    def note(digest, text):
        reasons.setdefault(digest, []).append(text)

    for row in db.execute("SELECT digest, title FROM cartridge ORDER BY digest"):
        note(row[0], f"来源登记「{row[1]}」")
    for row in db.execute("SELECT name, origin, active FROM lane ORDER BY name"):
        note(row[1], f"通道 {row[0]} 的来源")
        note(row[2], f"通道 {row[0]} 当前指针")
    for row in db.execute("SELECT id, rehearsal, checksum FROM imprint ORDER BY id"):
        note(row[2], f"封存 {row[0]}（凭证 {row[1]}）")
    for row in db.execute("SELECT lane, id, before, after FROM lane_event ORDER BY id"):
        note(row[2], f"通道 {row[0]} 事件 {row[1]} 前驱快照")
        note(row[3], f"通道 {row[0]} 事件 {row[1]} 结果")
    return reasons


def _referenced(db):
    referenced = set()
    for row in db.execute("SELECT origin, active FROM lane"):
        referenced.update(row)
    for row in db.execute("SELECT before, after FROM lane_event"):
        referenced.update(row)
    for row in db.execute("SELECT checksum FROM imprint"):
        referenced.update(row)
    for row in db.execute("SELECT digest FROM cartridge"):
        referenced.update(row)
    return referenced


def _trials(db, referenced):
    """按候选摘要分组列出非交付试跑；同一候选可能来自多次重跑。"""
    trials = {}
    for row in db.execute(
            "SELECT r.id, r.blueprint, r.candidate, length(i.bytes), r.receipt "
            "FROM rehearsal r JOIN image i ON i.digest=r.candidate "
            "WHERE r.candidate IS NOT NULL ORDER BY r.id"):
        identity, blueprint, candidate, size, receipt = row
        document = decode(receipt)
        if document["status"] != "passed" or candidate in referenced:
            continue
        entry = trials.setdefault(candidate, {"candidate": candidate, "bytes": size,
                                              "rehearsals": [], "blueprints": set(),
                                              "reason": TRIAL})
        entry["rehearsals"].append(identity)
        entry["blueprints"].add(blueprint)
    result = []
    for entry in trials.values():
        entry["blueprints"] = sorted(entry["blueprints"])
        result.append(entry)
    return sorted(result, key=lambda entry: entry["rehearsals"][0])


def _usage(db):
    page = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    return {"page_size": page, "page_count": pages, "freelist_pages": free,
            "free_bytes": free * page, "main_bytes": pages * page}


def survey(db):
    """只读盘点：每份镜像的去留理由、可清试跑与预计归还空间。"""
    reasons = _reasons(db)
    trials = _trials(db, _referenced(db))
    reclaimable = {trial["candidate"] for trial in trials}
    images = []
    for row in db.execute("SELECT digest, length(bytes) AS bytes FROM image ORDER BY digest"):
        digest = row["digest"]
        images.append({"digest": digest, "bytes": row["bytes"],
                       "retained": digest in reasons, "reasons": reasons.get(digest, []),
                       "reclaimable": digest in reclaimable})
    return {"images": images, "trials": trials,
            "reclaimable_bytes": sum(trial["bytes"] for trial in trials),
            **_usage(db)}


def apply(db):
    """在调用方已开启的写事务内清理试跑；任何保留引用冲突都会让整次维护回滚。"""
    before = survey(db)
    trials = _trials(db, _referenced(db))
    removed = []
    for trial in trials:
        candidate = trial["candidate"]
        row = db.execute(
            "SELECT 1 FROM lane WHERE origin=? OR active=? UNION ALL "
            "SELECT 1 FROM lane_event WHERE before=? OR after=? UNION ALL "
            "SELECT 1 FROM imprint WHERE checksum=? UNION ALL "
            "SELECT 1 FROM cartridge WHERE digest=? LIMIT 1",
            (candidate, candidate, candidate, candidate, candidate, candidate)).fetchone()
        if row is not None:
            raise DomainError("retention", "试跑候选仍被保留引用，维护已停止。",
                              details={"candidate": candidate})
        size = db.execute("SELECT length(bytes) FROM image WHERE digest=?", (candidate,)).fetchone()
        require(size is not None and size[0] == trial["bytes"], "retention",
                "候选字节与盘点结果不一致，维护已停止。", candidate=candidate)
        for identity in trial["rehearsals"]:
            receipt = db.execute("SELECT receipt FROM rehearsal WHERE id=?", (identity,)).fetchone()[0]
            document = decode(receipt)
            require(document["status"] == "passed" and document["candidate"] == candidate,
                    "retention", "试跑凭证与候选不一致，维护已停止。", rehearsal=identity)
            document["status"] = "pruned"
            document["pruned"] = {"reason": "非交付试跑，候选字节已从控制库清理。"}
            db.execute("UPDATE rehearsal SET candidate=NULL, receipt=? WHERE id=?",
                       (encode(document), identity))
        db.execute("DELETE FROM image WHERE digest=?", (candidate,))
        removed.append({"candidate": candidate, "bytes": trial["bytes"],
                        "rehearsals": trial["rehearsals"], "blueprints": trial["blueprints"],
                        "reason": TRIAL})
    return {"before": before, "after": survey(db), "pruned": removed,
            "reclaimed_bytes": sum(item["bytes"] for item in removed)}


def record(db, report):
    """保存维护摘要；没有清理时不留新记录，保证重跑不增长。"""
    if not report["pruned"]:
        return {"recorded": False, "pruned": 0, "reclaimed_bytes": 0}
    items = report["pruned"][:MAX_LIST]
    text = encode({"pruned": items, "pruned_count": len(report["pruned"]),
                   "truncated": len(report["pruned"]) > len(items),
                   "reclaimed_bytes": report["reclaimed_bytes"]})
    row = db.execute("SELECT id, summary FROM maintenance ORDER BY id DESC LIMIT 1").fetchone()
    if row is not None and row[1] == text:
        return {"recorded": False, "replayed": True, "id": row[0],
                "pruned": len(report["pruned"]), "reclaimed_bytes": report["reclaimed_bytes"]}
    cur = db.execute("INSERT INTO maintenance(summary) VALUES (?)", (text,))
    return {"recorded": True, "id": cur.lastrowid, "pruned": len(report["pruned"]),
            "reclaimed_bytes": report["reclaimed_bytes"]}


def settle_pending(db, usage, files):
    """补记上次未能归还空间就结束的维护结果，让登账与磁盘事实一致。"""
    row = db.execute("SELECT id, summary FROM maintenance ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    summary = decode(row["summary"])
    if "after" in summary or "pruned_count" not in summary:
        return None
    summary["after"] = {key: usage[key] for key in ("page_count", "freelist_pages",
                                                    "free_bytes", "main_bytes")}
    summary["disk"] = {**summary.get("disk", {}), "after": files}
    summary["reclaim_deferred"] = True
    db.execute("UPDATE maintenance SET summary=? WHERE id=?", (encode(summary), row["id"]))
    return row["id"]


def db_last_ledger(control):
    with control.connection() as db:
        row = db.execute("SELECT id FROM maintenance ORDER BY id DESC LIMIT 1").fetchone()
    return None if row is None else row["id"]


def settle_after(db, identity, *, after, disk_after, wal):
    """只补记归还空间后的结果，保留原维护的 before/staged/pruned 事实。"""
    row = db.execute("SELECT summary FROM maintenance WHERE id=?", (identity,)).fetchone()
    if row is None:
        return None
    summary = decode(row["summary"])
    summary["after"] = {key: after[key] for key in ("page_count", "freelist_pages",
                                                    "free_bytes", "main_bytes")}
    summary["disk"] = {**summary.get("disk", {}), "after": disk_after}
    summary["wal"] = wal
    summary.pop("reclaim_deferred", None)
    db.execute("UPDATE maintenance SET summary=? WHERE id=?", (encode(summary), identity))
    return identity


def disk(path):
    """读取主文件、WAL 与共享内存的当前字节数；不打开数据库。"""
    result = {"main": path.stat().st_size if path.exists() else 0, "wal": 0, "shm": 0}
    for suffix, key in (("-wal", "wal"), ("-shm", "shm")):
        sidecar = path.with_name(path.name + suffix)
        result[key] = sidecar.stat().st_size if sidecar.exists() else 0
    return result


def reclaim(control):
    """检查点并 VACUUM，把空闲页和 WAL 归还给卷；独立连接、自动提交。

    返回维护过程中的 WAL 占用，供验收说明“写阶段涨、整理后归零”。占用超时
    会放弃本次归还而不撤销已提交的清理，调用方可稍后重跑。
    """
    require(control.path.exists(), "maintenance_state", "控制库尚未创建。")
    db = sqlite3.connect(control.path, timeout=RECLAIM_WAIT, isolation_level=None)
    marks = {"before": disk(control.path)}
    try:
        db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        require(checkpoint[0] == 0, "maintenance_busy", "检查点被其他连接占用，请重试。")
        marks["checkpoint"] = disk(control.path)
        db.execute("VACUUM")
        marks["vacuum"] = disk(control.path)
        checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        require(checkpoint[0] == 0, "maintenance_busy", "整理后的检查点被其他连接占用。")
        marks["truncate"] = disk(control.path)
    except sqlite3.OperationalError as exc:
        raise DomainError("maintenance_busy", "整理控制库时遇到其他连接占用。",
                          details={"sqlite": str(exc)}) from exc
    finally:
        db.close()
    return marks


def truncate(control):
    """把维护登账产生的小事务回灌主文件并清空 WAL 文件。"""
    db = sqlite3.connect(control.path, timeout=10, isolation_level=None)
    try:
        db.execute("PRAGMA busy_timeout=10000")
        checkpoint = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        require(checkpoint[0] == 0, "maintenance_busy", "收尾检查点被其他连接占用。")
    except sqlite3.OperationalError as exc:
        raise DomainError("maintenance_busy", "收尾检查点遇到其他连接占用。",
                          details={"sqlite": str(exc)}) from exc
    finally:
        db.close()


def view(control):
    """HTTP 读视图：保留/可清清单、空间账和最近维护摘要。"""
    with control.connection() as db:
        report = survey(db)
        ledger = [{"id": row["id"], "created": row["created"], "summary": decode(row["summary"])}
                  for row in db.execute(
                      "SELECT id, summary, created FROM maintenance ORDER BY id DESC LIMIT 10")]
    return {"disk": disk(control.path), "ledger": ledger, **report}


def run(control):
    """完整维护：先盘点，再在写事务内清理并登账，最后归还空间。

    清理与登账先提交，归还空间失败不撤销已清理事实；重跑会接着完成检查点与
    VACUUM，因此调用方可以安全重试。
    """
    start_files = disk(control.path)
    try:
        with control.connection(write=True) as db:
            pending = db.execute("SELECT summary FROM maintenance ORDER BY id DESC LIMIT 1").fetchone()
            if pending is not None and "after" not in decode(pending["summary"]):
                settle_pending(db, _usage(db), start_files)
            report = apply(db)
            staged = _usage(db)
            ledger = record(db, report)
    except sqlite3.IntegrityError as exc:
        raise DomainError("retention", "维护与保留引用冲突，已整体回退。",
                          details={"sqlite": str(exc)}) from exc
    try:
        marks = reclaim(control)
    except DomainError as exc:
        return {"before": report["before"], "staged": staged, "after": staged,
                "pruned": report["pruned"], "reclaimed_bytes": report["reclaimed_bytes"],
                "ledger": {**ledger, "settled": None},
                "disk": {"before": start_files, "after": disk(control.path), "reclaimed": None},
                "wal": {"before": start_files},
                "reclaim": {"ok": False, "code": exc.code, "message": str(exc), "retry": True}}
    reclaimed_files = disk(control.path)
    identity = ledger.get("id") or db_last_ledger(control)
    if identity is not None:
        with control.connection(write=True) as db:
            end = survey(db)
            settled = settle_after(db, identity, after=end, disk_after=reclaimed_files, wal=marks)
    else:
        with control.connection() as db:
            end = survey(db)
        settled = None
    try:
        truncate(control)
    except DomainError:
        # 收尾检查点失败只影响 WAL 文件归零，不影响已登记的空间账与保留制品。
        pass
    final_files = disk(control.path)
    return {"before": report["before"], "staged": staged, "after": end,
            "pruned": report["pruned"], "reclaimed_bytes": report["reclaimed_bytes"],
            "ledger": {**ledger, "settled": settled},
            "disk": {"before": start_files, "after": final_files,
                     "reclaimed": reclaimed_files}, "wal": marks,
            "reclaim": {"ok": True}}
