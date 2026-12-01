"""Audit a sealed artifact in an isolated control-library copy.

The scenario follows what an operator does after sealing: copy the control
library aside, damage the stored candidate bytes in the copy only, then audit
downloads, quarantine the damaged artifact, rebuild it from the frozen plan, and
decide what to do with old download references and lanes.

Run as ``python3 -m examples.walkthrough audit``. Everything happens inside a
temporary directory; the real control library is never touched.
"""
import json
import shutil
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from tenontrace import recovery
from tenontrace.blueprints import prepare
from tenontrace.control import Control
from tenontrace.errors import DomainError
from tenontrace.imprints import seal
from tenontrace.imprints import view as imprint_view
from tenontrace.rehearsal import execute
from tenontrace.sample_data import load_example
from tenontrace.store import Store
from tenontrace.wire import digest


def copy_control(source, destination):
    """Copy a running WAL control library through SQLite's backup interface."""
    origin = sqlite3.connect(source)
    target = sqlite3.connect(destination)
    with target:
        origin.backup(target)
    origin.close()
    target.close()
    return Control(destination)


def overwrite(store, identity, data):
    """Replace stored bytes while keeping the registered digest key, as silent corruption would."""
    with store.control.connection(write=True) as db:
        db.execute("UPDATE image SET bytes=? WHERE digest=?", (data, identity))


def open_lane(store, source, name="pilot"):
    with store.control.connection(write=True) as db:
        db.execute("INSERT INTO lane(name,origin,active) VALUES (?,?,?)", (name, source, source))


def snapshot(state):
    return {"control": Path(state).name}


def prepare_case(root):
    state = root / "control.sqlite"
    store = Store(Control(state))
    sample = load_example(store)
    source = sample["cartridge"]["digest"]
    blueprint = prepare(store, sample["blueprint"])
    sealed = seal(store, execute(store, blueprint["id"])["id"])
    with store.control.connection(write=True) as db:
        db.execute("INSERT INTO lane(name,origin,active,generation) VALUES (?,?,?,?)", ("pilot", source, source, 0))
        db.execute("INSERT INTO lane_event(lane,generation,action,before,after,imprint) VALUES (?,?,?,?,?,?)",
                   ("pilot", 1, "activate", source, sealed["checksum"], sealed["id"]))
        db.execute("UPDATE lane SET active=?,generation=1,head=(SELECT max(id) FROM lane_event) WHERE name='pilot'",
                   (sealed["checksum"],))
    return state, source, blueprint, sealed


def damaged_control(root):
    """Copy the control library, damage only the copy, and audit there."""
    state, source, blueprint, imprint = prepare_case(root)
    copy = root / "audit-control.sqlite"
    copy_control(state, copy)
    store = Store(Control(copy))
    sealed = imprint_view(store, imprint["id"])
    good = store.raw_image(sealed["checksum"])
    # Two damage shapes an audit is expected to isolate.
    return store, sealed, good, source, blueprint


def truncated(store, sealed, good):
    return good[:-4096]


def altered(store, sealed, good):
    # Same length inside a data page, still opens and passes integrity_check.
    return good.replace(b"slate", b"slope")


def run_truncated(root):
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], truncated(store, sealed, good))
    try:
        recovery.guard(store, sealed, store.raw_image(sealed["checksum"]))
        raise AssertionError("truncated artifact should be quarantined")
    except DomainError as exc:
        report = exc.payload()
        detail = report["details"]
    readings = {
        "observed_sha256": detail["observed"],
        "bytes": detail["bytes"],
        "readable": detail["readable"],
        "findings": [item["code"] for item in detail["findings"]],
        "outcome": detail["disposition"]["outcome"],
        "reference": detail["disposition"]["reference"]["status"],
        "lane": detail["disposition"]["lanes"],
    }
    assert detail["readable"] is False
    assert {"byte_mismatch", "image_extent"} <= set(readings["findings"])
    assert readings["reference"] == "void"
    assert readings["lane"][0]["state"] == "active"
    return readings


def run_altered(root):
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], altered(store, sealed, good))
    try:
        recovery.guard(store, sealed, store.raw_image(sealed["checksum"]))
        raise AssertionError("altered artifact should be quarantined")
    except DomainError as exc:
        detail = exc.payload()["details"]
    assert detail["readable"] is True
    codes = {item["code"] for item in detail["findings"]}
    assert {"byte_mismatch", "readback_mismatch"} <= codes
    table = next(item for item in detail["findings"] if item.get("table") == "cast_piece")
    return {
        "readable": detail["readable"],
        "findings": sorted(codes),
        "cast_piece": {"expected": table["expected"]["content_sha256"][:12],
                       "actual": table["actual"]["content_sha256"][:12]},
        "reference": detail["disposition"]["reference"]["status"],
    }


def run_rebuild_same(root):
    """Damage the copy, rebuild from the frozen plan, and recover the exact sealed bytes."""
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], altered(store, sealed, good))
    report = recovery.repair(store, sealed)
    artifact = report["artifact"]
    assert report["status"] == "restored" and report["disposition"]["outcome"] == "identical"
    assert artifact["digest"] == sealed["checksum"] and store.raw_image(artifact["digest"]) == good
    return {"status": report["status"], "outcome": report["disposition"]["outcome"],
            "sha256": artifact["digest"], "reference": report["disposition"]["reference"]["status"],
            "readback": report["readback"], "history": history_events(store, sealed)}


def run_rebuild_new_bytes(root):
    """Rebuild at another page size: same content, different file bytes."""
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], altered(store, sealed, good))
    report = recovery.repair(store, sealed, page_size=1024)
    artifact = report["artifact"]
    assert report["status"] == "repaired" and report["disposition"]["outcome"] == "equivalent_new_bytes"
    assert artifact["digest"] != sealed["checksum"]
    assert store.raw_image(artifact["digest"]) != good
    repair_read = store.image(artifact["digest"])
    candidate_read = next(t for t in report["readback"] if t["table"] == "cast_piece")
    certificate = next(t for t in sealed["certificate"]["tables"] if t["table"] == "cast_piece")
    assert candidate_read["content_sha256"] == certificate["content_sha256"]
    assert digest(repair_read) == artifact["digest"]
    return {"status": report["status"], "outcome": report["disposition"]["outcome"],
            "sealed_sha256": sealed["checksum"][:12], "repaired_sha256": artifact["digest"][:12],
            "same_content": candidate_read["content_sha256"] == certificate["content_sha256"],
            "reference": report["disposition"]["reference"]["action"],
            "lanes": report["disposition"]["lanes"], "history": history_events(store, sealed)}


def run_rebuild_failure(root):
    """Corrupt the registered source so the frozen plan cannot be rebuilt at all."""
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], altered(store, sealed, good))
    overwrite(store, source, store.raw_image(source)[:-4096])
    try:
        recovery.repair(store, sealed)
        raise AssertionError("repair should fail when the source is damaged")
    except DomainError as exc:
        detail = exc.payload()["details"]
    assert detail["status"] == "failed" and detail["disposition"]["outcome"] == "rebuild_failed"
    assert detail["disposition"]["evidence"][0]["code"] == "source_corrupt"
    return {"status": detail["status"], "outcome": detail["disposition"]["outcome"],
            "stage": detail["disposition"]["stage"],
            "evidence": detail["disposition"]["evidence"],
            "reference": detail["disposition"]["reference"]["action"],
            "history": history_events(store, sealed)}


def history_events(store, sealed):
    return [{"action": event["action"], "expected": (event["expected"] or "")[:12],
             "observed": (event["observed"] or "")[:12], "bytes": event["bytes"]}
            for event in store.audit(sealed["id"])]


def run_lane_disposition(root):
    """After a successful repair, the old reference is void for reuse; lanes keep generation."""
    store, sealed, good, source, blueprint = damaged_control(root)
    overwrite(store, sealed["checksum"], altered(store, sealed, good))
    report = recovery.repair(store, sealed, page_size=8192)
    with store.control.connection() as db:
        lane = dict(db.execute("SELECT name,origin,active,generation FROM lane").fetchone())
        events = [dict(row) for row in db.execute("SELECT generation,action,before,after FROM lane_event")]
    return {"lane": {"generation": lane["generation"], "active": lane["active"][:12]},
            "events": [{"generation": e["generation"], "action": e["action"],
                        "before": e["before"][:12], "after": e["after"][:12]} for e in events],
            "reference": report["disposition"]["reference"],
            "lane_advice": report["disposition"]["lanes"]}


def main():
    with TemporaryDirectory(prefix="tenon-audit-") as tmp:
        base = Path(tmp)

        def isolated(name, work):
            case = base / name
            case.mkdir()
            return work(case)

        result = {
            "truncated": isolated("truncated", run_truncated),
            "altered": isolated("altered", run_altered),
            "rebuild_same_bytes": isolated("rebuild_same", run_rebuild_same),
            "rebuild_new_bytes": isolated("rebuild_new", run_rebuild_new_bytes),
            "rebuild_failure": isolated("rebuild_failure", run_rebuild_failure),
            "lane_disposition": isolated("lane", run_lane_disposition),
        }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
