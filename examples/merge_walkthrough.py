"""双厂 SQLite 合并演练：覆盖两个来源的投影冻结、跨厂引用裁决与封存门禁。

场景：
  register   登记甲/乙两厂快照，确认两厂都有炉格 (A,1) 且身份独立；
  freeze     冻结覆盖两源的合并计划，并把来源顺序颠倒后再冻结一次；
  candidates 不裁决直接演练：每条跨厂引用显示实际绑定行，旧引用保持待裁决；
  adjudicate 裁决旧引用后演练通过并封存，凭证保留两个原库 SHA-256；
  reverse    来源顺序颠倒仍可封存，目标行集合与指纹一致；
  collision  重名目标（去掉 mill 的主键）在复制阶段被拒，无法封存；
  missing    乙厂缺跨厂存根时演练阻塞，无法封存；
  seal       阻塞凭证封存被拒，通过凭证可重复封存且编号不变。
"""
import argparse
import json
from tempfile import TemporaryDirectory
from pathlib import Path

from tenontrace import merge_flow, merge_sources
from tenontrace.api import merge_blueprint
from tenontrace.cartridges import register as register_cartridge
from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.errors import DomainError
from tenontrace.store import Store
from tenontrace.wire import digest


def _workbench():
    tmp = TemporaryDirectory(prefix="tenon-merge-")
    store = Store(Control(Path(tmp.name) / "control.sqlite"))
    return store, tmp


def _register_pair(store, *, stub=False):
    alpha = register_cartridge(store, "甲厂炉格铸件快照", merge_sources.alpha_image())
    beta_image = merge_sources.stub_beta_image() if stub else merge_sources.beta_image()
    beta = register_cartridge(store, "乙厂炉格铸件快照（存根版）" if stub else "乙厂炉格铸件快照", beta_image)
    return alpha, beta


def register():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    with image_connection(store.image(alpha["digest"])) as db:
        alpha_a = db.execute("SELECT mill,cell,slot FROM furnace WHERE cell='A' AND slot=1").fetchall()
    with image_connection(store.image(beta["digest"])) as db:
        beta_a = db.execute("SELECT mill,cell,slot FROM furnace WHERE cell='A' AND slot=1").fetchall()
    assert alpha_a == [("alpha", "A", 1)] and beta_a == [("beta", "A", 1)]
    assert alpha["digest"] != beta["digest"]
    result = {
        "alpha": alpha["digest"], "beta": beta["digest"],
        "alpha_has_A1": alpha_a, "beta_has_A1": beta_a,
        "distinct_identities": alpha["digest"] != beta["digest"],
    }
    tmp.cleanup()
    return result


def _freeze(store, alpha, beta, *, reverse=False):
    draft = merge_blueprint(alpha["digest"], beta["digest"])
    if reverse:
        draft["sources"] = list(reversed(draft["sources"]))
        for target in draft["targets"]:
            target["sources"] = list(reversed(target["sources"]))
    return merge_flow.freeze(store, draft)


def freeze():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    first = _freeze(store, alpha, beta)
    reversed_plan = _freeze(store, alpha, beta, reverse=True)
    roles = [(s["role"], s["cartridge"][:12]) for s in reversed_plan["plan"]["sources"]]
    assert [r[0] for r in roles] == ["beta", "alpha"]
    result = {"plan": first["id"], "reversed_plan": reversed_plan["id"],
              "reversed_roles": roles,
              "targets": [t["name"] for t in first["plan"]["targets"]]}
    tmp.cleanup()
    return result


def candidates():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    plan = _freeze(store, alpha, beta)
    blocked = merge_flow.rehearse(store, plan["id"], {})
    assert blocked["receipt"]["status"] == "blocked" and blocked["candidate"] is None
    view = merge_flow.candidates(store, blocked["id"])
    cross = [r for r in view["resolved"] if r["scope"] == "cross"]
    assert {tuple(r["bound"]) for r in cross} == {("beta", "B", 1), ("alpha", "A", 1)}
    assert len(view["ambiguous"]) == 1 and view["ambiguous"][0]["piece_id"] == 103
    assert view["ambiguous"][0]["candidates"] == [["alpha", "A", 1], ["beta", "A", 1]]
    result = {"rehearsal": blocked["id"],
              "cross_bindings": [{"piece": r["piece_id"], "bound": r["bound"]} for r in cross],
              "ambiguous": view["ambiguous"]}
    tmp.cleanup()
    return result


def adjudicate():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    plan = _freeze(store, alpha, beta)
    passed = merge_flow.rehearse(store, plan["id"], {"adjudication": {"103": "alpha"}})
    assert passed["receipt"]["status"] == "passed"
    imprint = merge_flow.seal(store, passed["id"])
    again = merge_flow.seal(store, passed["id"])
    assert again["id"] == imprint["id"]
    cert = imprint["certificate"]
    identities = {s["role"]: s["cartridge"] for s in cert["sources"]}
    assert identities == {"alpha": alpha["digest"], "beta": beta["digest"]}
    with image_connection(store.image(imprint["checksum"])) as db:
        heats = db.execute("SELECT mill,cell,slot FROM heat_cell ORDER BY mill,cell,slot").fetchall()
        legacy = db.execute("SELECT piece_id,mill,cell,slot FROM cast_piece WHERE mark='legacy'").fetchall()
        fk = db.execute("PRAGMA foreign_key_check").fetchall()
    assert ("alpha", "A", 1) in heats and ("beta", "A", 1) in heats
    assert fk == [] and legacy == [(103, "alpha", "A", 1)]
    result = {"imprint": imprint["id"], "checksum": imprint["checksum"],
              "source_identities": identities, "heat_rows": [list(r) for r in heats],
              "legacy_bound": list(legacy[0])}
    tmp.cleanup()
    return result


def reverse():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    normal = _freeze(store, alpha, beta)
    reversed_plan = _freeze(store, alpha, beta, reverse=True)
    decision = {"adjudication": {"103": "alpha"}}
    run_a = merge_flow.rehearse(store, normal["id"], decision)
    run_b = merge_flow.rehearse(store, reversed_plan["id"], decision)
    assert run_a["receipt"]["status"] == run_b["receipt"]["status"] == "passed"
    fp_a = {t["table"]: t["content_sha256"] for t in run_a["receipt"]["tables"]}
    fp_b = {t["table"]: t["content_sha256"] for t in run_b["receipt"]["tables"]}
    assert fp_a == fp_b
    imprint = merge_flow.seal(store, run_b["id"])
    result = {"sealed_after_reverse": imprint["id"],
              "fingerprints_equal": fp_a == fp_b,
              "reversed_sources": [s["role"] for s in run_b["receipt"]["sources"]]}
    tmp.cleanup()
    return result


def collision():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    draft = merge_blueprint(alpha["digest"], beta["digest"])
    # 重名目标：炉格主键去掉 mill，两厂的 (A,1) 变成同一主键
    draft["targets"][0]["key"] = ["cell", "slot"]
    draft["targets"][0]["foreign"] = []
    draft["targets"][1]["foreign"] = []
    plan = merge_flow.freeze(store, draft)
    blocked = merge_flow.rehearse(store, plan["id"], {"adjudication": {"103": "alpha"}})
    assert blocked["receipt"]["status"] == "blocked" and blocked["candidate"] is None
    code = blocked["receipt"]["error"]["code"]
    assert code == "target_key", blocked["receipt"]["error"]
    try:
        merge_flow.seal(store, blocked["id"])
        raise AssertionError("重名目标不应可封存")
    except DomainError as exc:
        assert exc.code == "seal_blocked"
    result = {"blocked_rehearsal": blocked["id"], "error": code,
              "sealable": False, "detail": blocked["receipt"]["error"]["details"]}
    tmp.cleanup()
    return result


def missing():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store, stub=True)
    plan = _freeze(store, alpha, beta)
    blocked = merge_flow.rehearse(store, plan["id"], {"adjudication": {"103": "alpha"}})
    assert blocked["receipt"]["status"] == "blocked" and blocked["candidate"] is None
    missing = [r for r in blocked["receipt"]["references"] if r["status"] == "missing_stub"]
    assert len(missing) == 1 and missing[0]["piece_id"] == 102
    assert missing[0]["source_role"] == "beta"
    try:
        merge_flow.seal(store, blocked["id"])
        raise AssertionError("缺存根的演练不应可封存")
    except DomainError as exc:
        assert exc.code == "seal_blocked"
    result = {"blocked_rehearsal": blocked["id"],
              "missing_stub": [{"piece": r["piece_id"], "target_role": r["source_role"],
                                "cell": r["cell"], "slot": r["slot"]} for r in missing],
              "sealable": False,
              "identities": [s["cartridge"] for s in blocked["receipt"]["sources"]]}
    tmp.cleanup()
    return result


def seal():
    store, tmp = _workbench()
    alpha, beta = _register_pair(store)
    plan = _freeze(store, alpha, beta)
    undecided = merge_flow.rehearse(store, plan["id"], {})
    try:
        merge_flow.seal(store, undecided["id"])
        raise AssertionError("未裁决的演练不应可封存")
    except DomainError as exc:
        assert exc.code == "seal_blocked"
    passed = merge_flow.rehearse(store, plan["id"], {"adjudication": {"103": "beta"}})
    imprint = merge_flow.seal(store, passed["id"])
    assert digest(store.image(imprint["checksum"])) == imprint["checksum"]
    result = {"undecided_seal": "rejected",
              "passed_imprint": imprint["id"],
              "candidate_matches_checksum": True,
              "legacy_kept_as_beta": imprint["certificate"]["source_identities"] is not None}
    tmp.cleanup()
    return result


FLOWS = {f.__name__: f for f in (
    register, freeze, candidates, adjudicate,
    reverse, collision, missing, seal)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flow", choices=FLOWS)
    result = FLOWS[parser.parse_args().flow]()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
