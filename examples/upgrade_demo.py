"""Upgrade a control database written by the previous release and keep producing.

The fixture ``examples/fixtures/legacy-v1-control.sqlite`` was produced by the
baseline release (commit 18f62e6) from the built-in ingot sample.  It already
holds, as version 1 documents with no explicit marker:

* blueprint 1         - the frozen plan
* blueprint 2         - a plan that fails to cast ``batch_ref`` to an integer
* blueprint 3         - a plan that drops ``assay`` and one ingot column
* rehearsal 1         - a passed receipt with per-table content fingerprints
* rehearsal 2         - a blocked receipt with no candidate
* rehearsal 3         - a second passed receipt for blueprint 3
* imprint 1           - a sealed certificate binding candidate ``5e29ffad``
  and the original source image
* lane ``pilot``      - generation 1 activate then generation 2 rollback

The flow copies the fixture, opens it with the current release and shows:
upgrade is repeatable (two opens), old and new records sit side by side in one
workspace read, the old plan and receipt can be reopened, re-rehearsed and
compared with new ones, the sealed candidate still downloads from the same
address with the same bytes and the same meaning, and a document claiming a
version this release does not know is refused with the exact actions that stay
unavailable.
"""
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.store import Store
from tenontrace.wire import digest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "legacy-v1-control.sqlite"
CANDIDATE = "5e29ffadbadf9d6340730c7eca1e5c47fda9bd3e5f2fa000dce2987c440607a2"
SOURCE = "c88b89d21046838b92ef379b4d1dfb3d6b6362932ab47e700b67eb02fda0c710"
CERTIFICATE_V1 = "5e9756011504b491c56326536e3a88c9d71eeb8a95d332d53fddfc94abd97843"


def copy_fixture(directory, name="control.sqlite"):
    """Each step gets its own copy; the checked-in fixture is never modified."""
    target = Path(directory) / name
    target.write_bytes(FIXTURE.read_bytes())
    return target


def open_store(path, expected_recorded=None):
    control = Control(path)
    if expected_recorded is not None:
        assert control.recorded_version == expected_recorded, control.recorded_version
    return Store(control)


def marks(entry):
    return {"format": entry["format"], "format_supported": entry["format_supported"]}


def refusal(error):
    return {"code": error.code, "status": error.status, **error.details}


def probe(path):
    """Read-only facts about the control file, including untouched documents."""
    with sqlite3.connect(path) as db:
        documents = {table: [digest(value.encode()) for (value,) in
                             db.execute(f"SELECT {column} FROM {table} ORDER BY id")]
                     for table, column in (("blueprint", "plan"), ("rehearsal", "receipt"),
                                           ("imprint", "certificate"))}
        lane = db.execute("SELECT generation,active,origin FROM lane WHERE name='pilot'").fetchone()
        user_version = db.execute("PRAGMA user_version").fetchone()[0]
    return {"documents": documents, "lane_generation": lane[0],
            "lane_at_origin": lane[1] == lane[2], "user_version": user_version}


def upgrade(tmp):
    """Open the fixture with the current release, twice, without rewriting it."""
    from tenontrace import blueprints, imprints, receipts, rehearsal, sample_data
    from tenontrace.errors import DomainError

    path = copy_fixture(tmp)
    before = probe(path)

    first = open_store(path, expected_recorded=0)
    second = open_store(path, expected_recorded=2)
    after = probe(path)

    assert before["user_version"] == 0 and after["user_version"] == 2
    assert after["lane_generation"] == 2 and after["lane_at_origin"] is True
    assert before["documents"] == after["documents"], "opening must not rewrite documents"
    assert [row["format"] for row in first.overview()["blueprints"]] == [1, 1, 1]
    assert marks(first.blueprint(1)) == {"format": 1, "format_supported": True}

    # The old plan can still be rehearsed; the new receipt carries version 2.
    new_run = rehearsal.execute(second, 1)
    assert new_run["receipt"]["status"] == "passed"
    assert new_run["receipt"]["format"] == 2 and new_run["receipt"]["plan_format"] == 1
    assert new_run["format"] == 2

    # The old passed receipt is still comparable with the new one.
    comparison = receipts.compare(second.rehearsal(1)["receipt"], new_run["receipt"])
    assert comparison["same_bytes"] is True
    assert {t["state"] for t in comparison["tables"]} == {"equal"}

    # Re-sealing the old receipt returns the identical version 1 certificate.
    resealed = imprints.seal(second, 1)
    assert resealed["format"] == 1
    assert resealed["certificate"]["certificate_sha256"] == CERTIFICATE_V1

    # A new plan frozen from the old source is written as version 2.
    draft = {**sample_data.example_blueprint(second.rehearsal(1)["receipt"]["source"]),
             "title": "锭样库第三版"}
    fresh = blueprints.prepare(second, draft)
    assert fresh["format"] == 2 and fresh["plan"]["format"] == 2

    # A draft that names an unsupported version is refused before freezing.
    try:
        blueprints.prepare(second, {**draft, "format": 9})
    except DomainError as error:
        assert refusal(error)["blocked_actions"] == ["freeze"]
    else:
        raise AssertionError("freeze accepted an unsupported draft version")

    rows = second.overview()
    return {
        "opened_twice": True,
        "control_schema": [before["user_version"], after["user_version"]],
        "overview": {key: len(value) for key, value in rows.items()},
        "versions": {key: [row["format"] for row in rows[key]]
                     for key in ("blueprints", "rehearsals", "imprints")},
        "rehearsed_legacy_plan": {"receipt": new_run["id"],
                                  "format": new_run["receipt"]["format"],
                                  "plan_format": new_run["receipt"]["plan_format"]},
        "old_vs_new": {"same_bytes": comparison["same_bytes"],
                       "states": {t["table"]: t["state"] for t in comparison["tables"]}},
        "resealed_unchanged": resealed["certificate"]["certificate_sha256"],
        "new_plan": {"id": fresh["id"], "format": fresh["format"]},
        "documents_untouched": before["documents"] == after["documents"],
        "fixture_documents": after["documents"],
    }


def artifact_addresses(tmp):
    """The sealed candidate downloads from the same address with the same bytes."""
    from tenontrace import api

    path = copy_fixture(tmp)
    store = open_store(path)

    identity, data = api.get(store, ["imprints", "1", "image"], {})
    assert identity == CANDIDATE and digest(data) == CANDIDATE
    with image_connection(data) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)
    assert store.blueprint(1)["source"] == SOURCE

    record = api.get(store, ["imprints", "1"], {})
    assert record["format"] == 1 and record["format_supported"] is True
    assert record["checksum"] == CANDIDATE and record["certificate"]["format"] == 1
    assert record["certificate"]["source"] == SOURCE
    return {"address": "/api/imprints/1/image", "candidate": digest(data),
            "origin": SOURCE, "rows": 3, "mass_mg": 3840, "certificate_format": 1}


def evidence_facts(entry):
    """The first table's evidence as stored, plus the type it carries."""
    from tenontrace.documents import evidence_type, fact

    table = entry["receipt"]["tables"][0]
    return {**fact(table), "evidence_type": evidence_type(table),
            "recorded_evidence": table.get("evidence")}


def side_by_side(tmp):
    """Old and new records of each kind in a single workspace read."""
    from tenontrace import blueprints, imprints, rehearsal, sample_data

    path = copy_fixture(tmp)
    store = open_store(path)
    source = SOURCE

    fresh_plan = blueprints.prepare(store, {**sample_data.example_blueprint(source),
                                            "title": "锭样库第三版"})
    fresh_run = rehearsal.execute(store, fresh_plan["id"])
    fresh_seal = imprints.seal(store, fresh_run["id"])
    replay = rehearsal.execute(store, 1)

    listing = {key: [{"id": row["id"], "format": row["format"]} for row in value]
               for key, value in store.overview().items()
               if key in {"blueprints", "rehearsals", "imprints"}}
    return {
        "plans": listing["blueprints"],
        "rehearsals": listing["rehearsals"],
        "imprints": listing["imprints"],
        "old_plan_mark": marks(store.blueprint(1)),
        "new_plan_mark": marks(store.blueprint(fresh_plan["id"])),
        "old_receipt_evidence": evidence_facts(store.rehearsal(1)),
        "replay_receipt_evidence": evidence_facts(store.rehearsal(replay["id"])),
        "new_receipt_evidence": evidence_facts(store.rehearsal(fresh_run["id"])),
        "old_certificate": {"format": mark(store, 1), "checksum": CANDIDATE},
        "new_certificate": {"format": mark(store, fresh_seal["id"]),
                            "checksum": fresh_seal["checksum"]},
        "lane_state": lane_state(store),
    }


def mark(store, imprint):
    from tenontrace import imprints

    return imprints.view(store, imprint)["format"]


def lane_state(store):
    from tenontrace import lanes

    history = lanes.history(store, "pilot")
    return {"generation": history["lane"]["generation"],
            "at_origin": history["lane"]["active"] == history["lane"]["origin"],
            "events": [{"generation": event["generation"], "action": event["action"]}
                       for event in history["events"]]}


def unknown_version(tmp):
    """Documents claiming an unsupported version are readable but not actionable."""
    from tenontrace import api, imprints, lanes
    from tenontrace.errors import DomainError

    path = copy_fixture(tmp)
    with sqlite3.connect(path) as db:
        plan = json.loads(db.execute("SELECT plan FROM blueprint WHERE id=1").fetchone()[0])
        plan["format"] = 9
        db.execute("UPDATE blueprint SET plan=? WHERE id=1", (json.dumps(plan, sort_keys=True),))
    store = open_store(path)

    try:
        api.post(store, ["blueprints", "1", "rehearse"], lambda **_: {}, {})
    except DomainError as error:
        plan_refusal = refusal(error)
    else:
        raise AssertionError("rehearse accepted an unsupported plan version")
    assert plan_refusal["code"] == "unsupported_format"
    assert plan_refusal["blocked_actions"] == ["rehearse"]
    assert plan_refusal["available_actions"] == ["read"]
    assert marks(store.blueprint(1)) == {"format": 9, "format_supported": False}

    with sqlite3.connect(path) as db:
        certificate = json.loads(db.execute("SELECT certificate FROM imprint WHERE id=1").fetchone()[0])
        certificate["format"] = 9
        db.execute("UPDATE imprint SET certificate=? WHERE id=1", (json.dumps(certificate, sort_keys=True),))

    # Reading the imprint is still allowed and says exactly what is blocked.
    record = imprints.view(store, 1)
    assert record["format"] == 9 and record["format_supported"] is False
    assert record["blocked_actions"] == ["activate"]
    assert record["available_actions"] == ["read", "download"]

    # Switching from that certificate is refused, naming the version and the action.
    try:
        lanes.activate(store, "pilot", {"generation": 2, "imprint": 1})
    except DomainError as error:
        activate_refusal = refusal(error)
    else:
        raise AssertionError("activate accepted an unsupported certificate version")
    assert activate_refusal["code"] == "unsupported_format"
    assert activate_refusal["blocked_actions"] == ["activate"]

    # The bound image is still downloadable from the same address.
    identity, data = api.get(store, ["imprints", "1", "image"], {})
    assert identity == CANDIDATE and digest(data) == CANDIDATE
    return {
        "plan": plan_refusal,
        "certificate": {"format": record["format"], "format_supported": record["format_supported"],
                        "blocked_actions": record["blocked_actions"],
                        "available_actions": record["available_actions"]},
        "activate": activate_refusal,
        "download_still_available": {"address": "/api/imprints/1/image", "sha256": digest(data)},
    }


def run():
    with TemporaryDirectory(prefix="tenon-upgrade-") as tmp:
        return {"upgrade": upgrade(tmp),
                "artifact": artifact_addresses(tmp),
                "side_by_side": side_by_side(tmp),
                "unknown_version": unknown_version(tmp)}


def main():
    print(json.dumps(run(), ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
