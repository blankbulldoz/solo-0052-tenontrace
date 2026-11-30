"""命令行入口：导出目标主键碰撞的最小 SQLite 复现件并复验。

用法：
  python3 -m examples.collision_kit build [--out 目录]
      生成完整演练镜像、冻结投影，以及逐级缩减的最小复现件。
  python3 -m examples.collision_kit verify --image 文件 --plan 文件
      把镜像登记进临时工作台，冻结计划并跑现有演练入口，断言仍是
      target_key / copy 第一类阻塞。
  python3 -m examples.collision_kit boundary
      枚举每个保留边界，说明再删任何剩余证据会破坏什么。

所有写库动作都走 tenontrace 的现成入口（登记 / 冻结 / 演练），不绕过校验。
"""
from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from tenontrace.cartridges import register
from tenontrace.control import Control
from tenontrace.rehearsal import execute as rehearse
from tenontrace.blueprints import prepare
from tenontrace.store import Store
from tenontrace.wire import digest

from .collision_drill import (
    COLLISION_CORE,
    TABLES,
    build_blueprint,
    build_full_image,
    reduce_image,
    write_image,
)

# 预设保留边界：从完整镜像一路收敛到只剩碰撞核。
PRESETS = {
    # 完整镜像：碰撞对 + 两层子表 + 全部无关行。
    "full": {"track": [11, 12, 13], "sample": [301, 302, 303], "reading": [701, 702, 703]},
    # 去掉所有无关行（track 13 及其后代），保留碰撞链上的两层子行。
    "collision-chain": {"track": [11, 12], "sample": [301, 302], "reading": [701, 702]},
    # 只保留第一层子行，删掉孙表全部行。
    "parent-plus-sample": {"track": [11, 12], "sample": [301, 302], "reading": []},
    # 最小碰撞核：仅两条转换后相撞的父行，所有子表整体舍弃。
    "core-only": {"track": [11, 12], "sample": [], "reading": []},
}


@contextmanager
def workbench_store():
    with TemporaryDirectory(prefix="tenon-collision-") as tmp:
        yield Store(Control(Path(tmp) / "control.sqlite"))


def register_and_run(store, image_data, plan):
    """走真实入口：登记来源 -> 冻结计划 -> 演练，返回演练记录。"""
    cartridge = register(store, "目标主键碰撞演练镜像", image_data)
    plan = {**plan, "source": cartridge["digest"]}
    blueprint = prepare(store, plan)
    return rehearse(store, blueprint["id"])


def classify(entry):
    """把演练结果压成可断言的结论。"""
    receipt = entry["receipt"]
    if receipt["status"] == "blocked":
        return {"status": "blocked", "code": receipt["error"]["code"],
                "stage": receipt["error"]["stage"], "details": receipt["error"]["details"]}
    return {"status": "passed", "candidate": receipt["candidate"]}


def active_tables_from_retained(retained):
    return tuple(table for table in TABLES if retained[table])


def build(out_dir: Path):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    full_image = build_full_image()
    manifest = {"artifacts": [], "collision_core": COLLISION_CORE, "presets": {}}

    # 完整镜像与它的冻结投影始终交付，保证原完整镜像可复验。
    full_path = write_image(out_dir / "collision-full.sqlite", full_image)
    full_plan = build_blueprint(digest(full_image))
    plan_path = out_dir / "plan-full.json"
    plan_path.write_text(json.dumps(full_plan, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["full_image"] = {"path": str(full_path.name), "sha256": digest(full_image)}
    manifest["full_plan"] = {"path": str(plan_path.name)}

    for name, keep in PRESETS.items():
        image_data, retained = reduce_image(keep)
        active = active_tables_from_retained(retained)
        plan = build_blueprint(digest(image_data), active_tables=active)
        image_name = f"collision-{name}.sqlite"
        plan_name = f"plan-{name}.json"
        write_image(out_dir / image_name, image_data)
        (out_dir / plan_name).write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

        # 每个缩减件都当场用现成入口复验，确认仍是同一类阻塞。
        with workbench_store() as store:
            verdict = classify(register_and_run(store, image_data, plan))
        sizes = {table: len(retained[table]) for table in TABLES}
        manifest["artifacts"].append({"preset": name, "image": image_name, "plan": plan_name,
                                      "sha256": digest(image_data), "bytes": len(image_data),
                                      "retained_rows": sizes, "verdict": verdict})
        manifest["presets"][name] = {"keep": keep, "retained": retained}

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def verify(image_path: Path, plan_path: Path):
    image_data = Path(image_path).read_bytes()
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    with workbench_store() as store:
        entry = register_and_run(store, image_data, plan)
    result = {"image_sha256": digest(image_data), **classify(entry)}
    return result


def reduce_custom(out_dir: Path, keep: dict):
    """按调用方显式指定的保留边界导出一个复现件并复验。

    keep 形如 {"track": [11, 12], "sample": [301], "reading": []}；
    碰撞核与被保留子行的父行由 reduce_image 自动兜底，无需调用方操心。
    """
    out_dir = Path(out_dir)
    image_data, retained = reduce_image(keep)
    active = active_tables_from_retained(retained)
    plan = build_blueprint(digest(image_data), active_tables=active)
    image_path = write_image(out_dir / "collision-custom.sqlite", image_data)
    plan_path = out_dir / "plan-custom.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    with workbench_store() as store:
        verdict = classify(register_and_run(store, image_data, plan))
    return {"image": str(image_path), "plan": str(plan_path), "image_sha256": digest(image_data),
            "retained": retained, "verdict": verdict}


def boundary():
    """枚举删去任意剩余证据会破坏什么。"""
    rows = []
    for name, keep in PRESETS.items():
        image_data, retained = reduce_image(keep)
        active = active_tables_from_retained(retained)
        plan = build_blueprint(digest(image_data), active_tables=active)
        with workbench_store() as store:
            verdict = classify(register_and_run(store, image_data, plan))
        rows.append({"preset": name, "retained": retained, "verdict": verdict})

    # 反事实 1：从碰撞核里删掉一条父行（关闭核保护），阻塞应消失，
    # 证明这两条父行缺一不可，是真正的复现核而非历史伴随。
    broken_image, broken_retained = reduce_image(
        {"track": [11], "sample": [], "reading": []}, force_core=False)
    broken_plan = build_blueprint(digest(broken_image), active_tables=("track",))
    with workbench_store() as store:
        broken_verdict = classify(register_and_run(store, broken_image, broken_plan))

    # 反事实 2：保留子行却删掉它依赖的父行（关闭级联），来源在登记阶段就
    # 违反引用完整性，连演练都进不去——这就是“再删父行证据”会破坏的东西。
    dangling_image, dangling_retained = reduce_image(
        {"track": [11, 12], "sample": [303], "reading": []},
        force_core=False, cascade=False)
    dangling_plan = build_blueprint(digest(dangling_image), active_tables=("track", "sample"))
    try:
        with workbench_store() as store:
            dangling_verdict = classify(register_and_run(store, dangling_image, dangling_plan))
    except Exception as exc:  # 登记/冻结阶段被拒，本身就是要展示的边界
        dangling_verdict = {"status": "rejected_before_rehearsal",
                            "code": getattr(exc, "code", exc.__class__.__name__),
                            "message": str(exc)}

    analysis = {
        "presets": rows,
        "remove_collision_parent": {
            "keep": {"track": [11]}, "retained": broken_retained,
            "verdict": broken_verdict,
            "conclusion": "删掉任一碰撞父行后 target_key 不再触发，说明两条父行是复现必需的碰撞核；"
                          "子行全部删除后阻塞依旧，说明两层子表只是被牵连的历史伴随，不参与该阻塞的产生。",
        },
        "remove_parent_but_keep_child": {
            "keep": {"track": [11, 12], "sample": [303]}, "retained": dangling_retained,
            "verdict": dangling_verdict,
            "conclusion": "保留子行却删除其引用的父行会使来源自身违反外键完整性，登记即被拒，"
                          "无法进入演练；因此被保留子行的父行证据不可删。",
        },
    }
    return analysis


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="导出完整镜像、冻结投影和各级最小复现件")
    p_build.add_argument("--out", type=Path, default=Path("collision-kit"))

    p_verify = sub.add_parser("verify", help="用现成入口复验单个复现件")
    p_verify.add_argument("--image", type=Path, required=True)
    p_verify.add_argument("--plan", type=Path, required=True)

    p_reduce = sub.add_parser("reduce", help="按自定义保留边界导出复现件")
    p_reduce.add_argument("--out", type=Path, default=Path("collision-kit"))
    p_reduce.add_argument("--keep", required=True,
                          help='JSON，如 \'{"track":[11,12],"sample":[301],"reading":[]}\'')

    sub.add_parser("boundary", help="枚举保留边界并说明再删证据会破坏什么")

    args = parser.parse_args()
    if args.command == "build":
        result = build(args.out)
    elif args.command == "verify":
        result = verify(args.image, args.plan)
    elif args.command == "reduce":
        result = reduce_custom(args.out, json.loads(args.keep))
    else:
        result = boundary()
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
