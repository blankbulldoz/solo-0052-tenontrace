"""Read-only comparison of two lane histories.

Two workstations may start from the same sealed source, switch candidates on
separate lanes, and later one lane may return to a candidate the other already
visited.  A candidate checksum alone cannot describe that handover: the same file
can be reached along different paths.  Every history node therefore carries a
path identity built from its start image and every step along the way, including
the plan and source behind each activated seal.  Nodes are genuinely shared only
when their complete paths agree.  A candidate that merely appears on both lanes
is reported separately from a shared node, and a return to a file keeps the
forked path visible.

Each aligned-generation difference is attributed to the plan (blueprint), the
source image, or the lane action.  Windows match the history view: the most
recent ``bounds.MAX_LIST`` events, with truncation reported instead of assumed
away (a truncated prefix is never presented as a full shared history).
"""

from .bounds import MAX_LIST
from .errors import require
from .names import name
from .records import record, wanted
from .wire import digest, encode

START = "start"
WINDOW = "window"
ORIGIN = "origin"
SEALED = "sealed"
SHARED = "shared"
SHARED_WINDOW = "shared_window"
LEFT_ONLY = "left_only"
RIGHT_ONLY = "right_only"
COMMON = "common"
ACTIVATE = "activate"
ROLLBACK = "rollback"
CAUSES = ("plan", "source", "action")


def lane_record(db, lane):
    return wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))


def lane_events(db, lane, limit=MAX_LIST):
    rows = db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?",
                      (lane, limit)).fetchall()
    return [record(row) for row in reversed(rows)]


def origin_record(db, checksum):
    row = db.execute("SELECT digest,title,created FROM cartridge WHERE digest=?", (checksum,)).fetchone()
    return None if row is None else dict(row)


def seals_for(db, events):
    """Describe the seal recorded on each event, keyed by imprint id."""
    imprint_ids = {event["imprint"] for event in events if event["imprint"]}
    if not imprint_ids:
        return {}
    marks = ",".join("?" for _ in imprint_ids)
    rows = db.execute(f"SELECT id,rehearsal,checksum,certificate FROM imprint "
                      f"WHERE id IN ({marks}) ORDER BY id", tuple(sorted(imprint_ids))).fetchall()
    parents, seals = {}, {}
    for row in rows:
        entry = record(row)
        certificate = entry["certificate"]
        blueprint = certificate.get("blueprint")
        if blueprint is not None and blueprint not in parents:
            parent = db.execute("SELECT id,source,json_extract(plan,'$.title') AS title "
                                "FROM blueprint WHERE id=?", (blueprint,)).fetchone()
            parents[blueprint] = None if parent is None else {
                "id": parent["id"], "source": parent["source"], "title": parent["title"]}
        seals[entry["id"]] = {
            "imprint": entry["id"], "rehearsal": entry["rehearsal"],
            "checksum": entry["checksum"], "blueprint": blueprint,
            "plan_sha256": certificate.get("plan_sha256"),
            "plan_title": (parents.get(blueprint) or {}).get("title"),
            "source": certificate.get("source"),
        }
    return seals


def _step(event, seal):
    """One history step: its action and the plan/source behind the candidate."""
    facts = [event["action"], event["before"], event["after"]]
    if event["action"] == ACTIVATE and seal is not None and seal["checksum"] == event["after"]:
        facts.extend([seal["plan_sha256"], seal["source"]])
    return encode(facts)


def trace(lane, events, seals):
    """Return the lane's visible start node followed by every visible event node."""
    truncated = lane["generation"] > len(events)
    if events:
        start_after = events[0]["before"]
        start_generation = events[0]["generation"] - 1
    else:
        start_after = lane["origin"]
        start_generation = lane["generation"]
    marker = WINDOW if truncated else START
    identity = digest(encode([marker, start_generation, start_after]).encode())
    nodes = [{"lane": lane["name"], "generation": start_generation, "action": START,
              "before": None, "after": start_after, "imprint": None,
              "node": identity, "start": True, "complete": not truncated}]
    for event in events:
        step = _step(event, seals.get(event["imprint"]))
        identity = digest((identity + "|" + step).encode())
        nodes.append({"lane": lane["name"], "generation": event["generation"],
                      "action": event["action"], "before": event["before"],
                      "after": event["after"], "imprint": event["imprint"],
                      "node": identity, "start": False, "complete": not truncated})
    return nodes, truncated


def _visits(nodes):
    visits = {}
    for node in nodes:
        visits.setdefault(node["after"], []).append({
            "generation": node["generation"], "action": node["action"],
            "before": node["before"], "imprint": node["imprint"],
            "node": node["node"], "complete": node["complete"],
        })
    return visits


def _relation(node, shared_nodes):
    if node["node"] not in shared_nodes:
        return None
    return SHARED if node["complete"] else SHARED_WINDOW


def _node_view(node, relation, seals):
    return {
        "lane": node["lane"], "generation": node["generation"], "action": node["action"],
        "before": node["before"], "after": node["after"], "imprint": node["imprint"],
        "node": node["node"], "complete": node["complete"], "relation": relation,
        "seal": seals.get(node["imprint"]),
    }


def _difference_causes(left, right, seals):
    """Attribute one aligned-generation difference to plan, source or action."""
    if left is None or right is None:
        return ["action"]
    if left["start"] or right["start"]:
        return ["action"] if left["after"] == right["after"] else ["source"]

    causes = []
    if left["action"] != right["action"] or left["before"] != right["before"]:
        causes.append("action")
    left_seal, right_seal = seals.get(left["imprint"]), seals.get(right["imprint"])
    if left["action"] == right["action"] == ACTIVATE and left_seal and right_seal:
        if left_seal["source"] and right_seal["source"] and \
                left_seal["source"] != right_seal["source"]:
            causes.append("source")
        if left_seal["plan_sha256"] and right_seal["plan_sha256"] and \
                left_seal["plan_sha256"] != right_seal["plan_sha256"]:
            causes.append("plan")
    if not causes and (left["after"] != right["after"] or left["imprint"] != right["imprint"]):
        causes.append("action")
    return [kind for kind in CAUSES if kind in set(causes)]


def _candidates(left_visits, right_visits, seals, origins):
    entries = []
    for checksum in sorted(set(left_visits) | set(right_visits)):
        left_seen, right_seen = checksum in left_visits, checksum in right_visits
        relation = COMMON if left_seen and right_seen else (LEFT_ONLY if left_seen else RIGHT_ONLY)
        candidate_seals = [seal for seal in seals.values() if seal["checksum"] == checksum]
        candidate_seals = sorted(candidate_seals, key=lambda seal: seal["imprint"])
        entries.append({
            "candidate": checksum,
            "kind": ORIGIN if checksum in origins else SEALED,
            "relation": relation,
            "imprints": candidate_seals,
            "plans": sorted({seal["plan_sha256"] for seal in candidate_seals if seal["plan_sha256"]}),
            "plan_titles": sorted({seal["plan_title"] for seal in candidate_seals if seal["plan_title"]}),
            "sources": sorted({seal["source"] for seal in candidate_seals if seal["source"]}),
            "left": {"seen": left_seen, "visits": left_visits.get(checksum, [])},
            "right": {"seen": right_seen, "visits": right_visits.get(checksum, [])},
        })
    return entries


def compare(store, left, right):
    left_name, right_name = name(left), name(right)
    require(left_name != right_name, "lane_compare_self", "需要选择两条不同的通道。")
    with store.control.connection() as db:
        left_lane, right_lane = lane_record(db, left_name), lane_record(db, right_name)
        left_events, right_events = lane_events(db, left_name), lane_events(db, right_name)
        seals = seals_for(db, left_events + right_events)
        left_trace, left_truncated = trace(left_lane, left_events, seals)
        right_trace, right_truncated = trace(right_lane, right_events, seals)

        origins = {left_lane["origin"], right_lane["origin"]}
        shared_nodes = {node["node"] for node in left_trace} & {node["node"] for node in right_trace}

        def annotate(items, side):
            return sorted(({**item, "side": side, "shared": item["node"] in shared_nodes}
                           for item in items), key=lambda item: item["generation"])

        left_visits = {checksum: annotate(items, "left")
                       for checksum, items in _visits(left_trace).items()}
        right_visits = {checksum: annotate(items, "right")
                        for checksum, items in _visits(right_trace).items()}
        candidates = _candidates(left_visits, right_visits, seals, origins)

        for entry in candidates:
            ordered = sorted(entry["left"]["visits"] + entry["right"]["visits"],
                             key=lambda item: (item["generation"], item["side"]))
            forked = [item for item in ordered if not item["shared"]]
            entry["shared_visit"] = any(item["shared"] for item in ordered)
            entry["common_but_forked"] = entry["relation"] == COMMON and not entry["shared_visit"]
            entry["returned_after_shared"] = any(
                not item["shared"] and any(
                    earlier["shared"] for earlier in ordered
                    if earlier["generation"] < item["generation"])
                for item in ordered)
            entry["forked_visits"] = len(forked)
            entry["forked_generations"] = {
                side: [item["generation"] for item in forked if item["side"] == side]
                for side in ("left", "right")}
            entry["revisited"] = len(entry["left"]["visits"]) > 1 or len(entry["right"]["visits"]) > 1

        common = [entry for entry in candidates
                  if entry["relation"] == COMMON and entry["kind"] != ORIGIN]
        forked_common = [entry for entry in common if entry["common_but_forked"]]

        shared_rows = []
        right_by_node = {node["node"]: node for node in right_trace}
        for node in left_trace:
            counterpart = right_by_node.get(node["node"])
            if counterpart is None:
                continue
            relation = SHARED if node["complete"] else SHARED_WINDOW
            shared_rows.append({
                "node": node["node"], "action": node["action"], "after": node["after"],
                "imprint": node["imprint"], "complete": node["complete"], "relation": relation,
                "left": _node_view(node, relation, seals),
                "right": _node_view(counterpart, relation, seals),
            })

        branches = {
            "left": [_node_view(node, LEFT_ONLY, seals) for node in left_trace
                     if node["node"] not in shared_nodes],
            "right": [_node_view(node, RIGHT_ONLY, seals) for node in right_trace
                      if node["node"] not in shared_nodes],
        }

        aligned = {}
        for node in left_trace:
            if not node["start"]:
                aligned.setdefault(node["generation"], {})["left"] = node
        for node in right_trace:
            if not node["start"]:
                aligned.setdefault(node["generation"], {})["right"] = node
        differences = []
        if left_lane["origin"] != right_lane["origin"]:
            differences.append({
                "generation": 0, "start": True,
                "left": _node_view(left_trace[0], LEFT_ONLY, seals),
                "right": _node_view(right_trace[0], RIGHT_ONLY, seals),
                "causes": ["source"],
            })
        for generation in sorted(aligned):
            bundle = aligned[generation]
            left_node, right_node = bundle.get("left"), bundle.get("right")
            if left_node is not None and right_node is not None and \
                    left_node["node"] == right_node["node"]:
                continue
            causes = _difference_causes(left_node, right_node, seals)
            if not causes:
                continue
            differences.append({
                "generation": generation, "start": False,
                "left": None if left_node is None else _node_view(
                    left_node, _relation(left_node, shared_nodes) or LEFT_ONLY, seals),
                "right": None if right_node is None else _node_view(
                    right_node, _relation(right_node, shared_nodes) or RIGHT_ONLY, seals),
                "causes": causes,
            })

        flagged = {kind: any(kind in item["causes"] for item in differences) for kind in CAUSES}
        return {
            "left": left_lane,
            "right": right_lane,
            "same_origin": left_lane["origin"] == right_lane["origin"],
            "origins": {
                "left": origin_record(db, left_lane["origin"]),
                "right": origin_record(db, right_lane["origin"]),
            },
            "window": {"limit": MAX_LIST, "left_truncated": left_truncated,
                       "right_truncated": right_truncated,
                       "truncated": left_truncated or right_truncated},
            "traces": {
                "left": [_node_view(node, _relation(node, shared_nodes) or LEFT_ONLY, seals)
                         for node in left_trace],
                "right": [_node_view(node, _relation(node, shared_nodes) or RIGHT_ONLY, seals)
                          for node in right_trace],
            },
            "shared_nodes": shared_rows,
            "candidates": candidates,
            "common_candidates": [entry["candidate"] for entry in common],
            "forked_common_candidates": [entry["candidate"] for entry in forked_common],
            "branches": branches,
            "differences": differences,
            "causes": flagged,
            "identical": not differences,
            "summary": {
                "shared_node_count": sum(1 for row in shared_rows if row["complete"]),
                "shared_window_node_count": sum(1 for row in shared_rows if not row["complete"]),
                "common_candidate_count": len(common),
                "forked_common_candidate_count": len(forked_common),
                "left_only_node_count": len(branches["left"]),
                "right_only_node_count": len(branches["right"]),
                "difference_count": len(differences),
            },
        }
