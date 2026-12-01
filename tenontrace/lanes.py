from .bounds import MAX_LIST, WINDOW_DEPTH_DEFAULT, WINDOW_POLICIES
from .errors import DomainError, require
from .imprints import view
from .names import name
from .records import identifier, wanted
from .shapes import choice, generation, object_fields, target_generation, window_depth
from .wire import decode, encode


def event_record(row):
    event = dict(row)
    if event.get("note") is not None:
        event["note"] = decode(event["note"])
    return event


def lane_record(db, lane):
    return wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))


def create(store, payload):
    object_fields(payload, ("name", "source"), ("window_depth", "window_policy"))
    lane = name(payload["name"])
    source = store.cartridge(payload["source"])["digest"]
    depth = window_depth(payload["window_depth"]) if "window_depth" in payload else WINDOW_DEPTH_DEFAULT
    policy = choice(payload["window_policy"], WINDOW_POLICIES) if "window_policy" in payload else "lineage"
    with store.control.connection(write=True) as db:
        inserted = db.execute(
            "INSERT OR IGNORE INTO lane(name,origin,active,window_depth,window_policy) VALUES (?,?,?,?,?)",
            (lane, source, source, depth, policy))
        if not inserted.rowcount:
            raise DomainError("lane_exists", "通道已经存在。", status=409)
        return lane_record(db, lane)


def configure(store, lane, payload):
    object_fields(payload, (), ("window_depth", "window_policy"))
    require(payload, "fields", "至少提供一项窗口配置。")
    depth = window_depth(payload["window_depth"]) if "window_depth" in payload else None
    policy = choice(payload["window_policy"], WINDOW_POLICIES) if "window_policy" in payload else None
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        db.execute(
            "UPDATE lane SET window_depth=COALESCE(?,window_depth),window_policy=COALESCE(?,window_policy) WHERE name=?",
            (depth, policy, lane))
        return lane_record(db, lane)


def check_generation(current, expected):
    if current["generation"] != expected:
        raise DomainError("stale_generation", "通道代数已变化，请重新核对指针。", status=409,
                          details={"current": current["generation"], "active": current["active"]})


def append(db, current, action, after, imprint, *, lineage=None, origin_snapshot=None, note=None):
    return db.execute(
        "INSERT INTO lane_event(lane,generation,action,before,after,imprint,lineage,origin_snapshot,note,"
        "previous_head) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (current["name"], current["generation"] + 1, action, current["active"], after, imprint,
         lineage, origin_snapshot, encode(note) if note is not None else None, current["head"]),
    ).lastrowid


def lineage_of(db, lane, image_digest):
    """最近一次让该镜像生效的事件所登记的来源；回退与恢复由此继承同源范围。"""
    row = db.execute(
        "SELECT lineage FROM lane_event WHERE lane=? AND after=? AND lineage IS NOT NULL "
        "ORDER BY generation DESC LIMIT 1", (lane, image_digest)).fetchone()
    return row["lineage"] if row is not None else None


def event_lineage(event, current_origin):
    """回退类事件本身不登记来源，其恢复出的镜像继承通道当前批准的同源范围。"""
    return event["lineage"] if event["lineage"] is not None else current_origin


def activate(store, lane, payload):
    object_fields(payload, ("generation", "imprint"))
    expected = generation(payload["generation"])
    imprint = view(store, identifier(payload["imprint"]))
    candidate = imprint["checksum"]
    store.image(candidate)
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["active"] != imprint["certificate"]["source"]:
            raise DomainError("wrong_predecessor", "候选的来源与通道当前指针不同。", status=409,
                              details={"active": current["active"], "source": imprint["certificate"]["source"]})
        require(current["active"] != candidate, "unchanged", "候选与当前镜像相同，无需切换。")
        head = append(db, current, "activate", candidate, imprint["id"],
                      lineage=imprint["certificate"]["source"])
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
        return lane_record(db, lane)


def rollback(store, lane, payload):
    object_fields(payload, ("generation",))
    expected = generation(payload["generation"])
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["head"] is None:
            raise DomainError("no_predecessor", "通道已经处于原始镜像。", status=409)
        head = wanted(db, "SELECT * FROM lane_event WHERE id=? AND lane=?", (current["head"], lane))
        restored_lineage = lineage_of(db, lane, head["before"]) or current["origin"]
        new_head = append(db, current, "rollback", head["before"], None, lineage=restored_lineage)
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                   (head["before"], head["previous_head"], lane))
        return lane_record(db, lane)


def rebase(store, lane, payload):
    """通道回到原始镜像后改挂另一批来源库；只在原始镜像上允许，历史保留换来源事件。"""
    object_fields(payload, ("generation", "source"))
    expected = generation(payload["generation"])
    source = store.cartridge(payload["source"])["digest"]
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        if current["active"] != current["origin"]:
            raise DomainError("not_at_origin", "只有回到原始镜像的通道才能更换来源批次。", status=409,
                              details={"active": current["active"], "origin": current["origin"]})
        if current["origin"] == source:
            raise DomainError("unchanged", "新来源与通道当前来源相同，无需更换。", status=409)
        head = append(db, current, "rebase", source, None,
                      lineage=source, origin_snapshot=current["origin"])
        db.execute("UPDATE lane SET origin=?,active=?,generation=generation+1,head=? WHERE name=?",
                   (source, source, head, lane))
        return lane_record(db, lane)


def window_events(db, lane, depth):
    current_generation = wanted(db, "SELECT generation FROM lane WHERE name=?", (lane,))["generation"]
    cutoff = current_generation - depth
    return [event_record(row) for row in db.execute(
        "SELECT * FROM lane_event WHERE lane=? AND generation>? ORDER BY generation DESC", (lane, cutoff))]


def recovery_view(db, lane, current):
    """按通道当前窗口配置计算可恢复目标；候选身份在写入事务内重新计算，不接受过期视图。

    每个窗口内事件代都是一个可选目标（同一镜像可在多个代生效，逐代保留）。
    lineage 口径只放行来源批次等于通道当前 origin 的目标；history 口径按曾经
    生效的代顺序放行窗口内全部目标。
    """
    events = window_events(db, lane, current["window_depth"])
    window_generations = [event["generation"] for event in events]
    targets, rejected = [], []
    for event in events:
        lineage = event_lineage(event, current["origin"])
        entry = {
            "generation": event["generation"],
            "image": event["after"],
            "lineage": lineage,
            "action": event["action"],
            "same_lineage": lineage == current["origin"],
        }
        if current["window_policy"] == "lineage" and not entry["same_lineage"]:
            rejected.append({**entry, "reason": "outside_lineage"})
        else:
            targets.append(entry)
    return {"depth": current["window_depth"], "policy": current["window_policy"],
            "generations": window_generations, "targets": targets, "rejected": rejected}


def restore(store, lane, payload):
    object_fields(payload, ("generation", "target_generation"))
    expected = generation(payload["generation"])
    target = target_generation(payload["target_generation"])
    with store.control.connection(write=True) as db:
        current = lane_record(db, name(lane))
        check_generation(current, expected)
        view_data = recovery_view(db, lane, current)
        if target not in view_data["generations"]:
            raise DomainError("outside_window", "目标代数不在当前跨代恢复窗口内。", status=409,
                              details={"target_generation": target, "window_generations": view_data["generations"]})
        event = wanted(db, "SELECT * FROM lane_event WHERE lane=? AND generation=?", (lane, target))
        candidate = event["after"]
        lineage = event_lineage(event, current["origin"])
        if current["window_policy"] == "lineage" and lineage != current["origin"]:
            raise DomainError("outside_lineage", "目标来自另一批来源库，超出已批准的同源范围。", status=409,
                              details={"target_generation": target, "lineage": lineage,
                                       "origin": current["origin"]})
        if current["active"] == candidate:
            raise DomainError("unchanged", "目标镜像与当前镜像相同，无需恢复。", status=409)
        crossed = [g for g in view_data["generations"] if target < g <= current["generation"]]
        note = {"policy": current["window_policy"], "target_generation": target,
                "crossed_generations": crossed, "lineage": lineage}
        head = append(db, current, "restore", candidate, None,
                      lineage=lineage, note=note)
        db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
        return lane_record(db, lane)


def history(store, lane):
    with store.control.connection() as db:
        current = lane_record(db, name(lane))
        events = [event_record(row) for row in db.execute(
            "SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?", (lane, MAX_LIST))]
        return {"lane": current, "events": events, "truncated": current["generation"] > MAX_LIST,
                "window": recovery_view(db, lane, current)}
