#!/usr/bin/env python3
"""铸样迁移接手件 · 实演入口。

用法（在仓库根目录 /workspace 下）：

    python3 handover/run_handover.py build      # 只重建三份源快照文件
    python3 handover/run_handover.py all        # 一键全量重演（重建控制库与全部证据）
    python3 handover/run_handover.py plan-a    # 只跑方案甲（原文保留）
    python3 handover/run_handover.py plan-b    # 只跑方案乙（整数重量）
    python3 handover/run_handover.py probes     # 只跑 001/1 与重量写法边界探针
    python3 handover/run_handover.py baseline   # 只重演仓库自带示例方案
    python3 handover/run_handover.py verify    # 用独立脚本复核全部证据

也可以直接：python3 handover/verify_handover.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kit import pipeline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="铸样迁移交接件可重演流水线")
    parser.add_argument("command", choices=["build", "all", "plan-a", "plan-b",
                                           "probes", "baseline", "verify"],
                        help="要执行的重演步骤")
    args = parser.parse_args()

    if args.command == "verify":
        import verify_handover
        report = verify_handover.run_verification()
        print(verify_handover.format_report(report))
        return 0 if report["ok"] else 1

    if args.command == "all":
        manifest = pipeline.run_all(fresh=True)
        print(f"[all] 完成：{len(manifest['runs'])} 次演练，证据在 handover/evidence/")
        print(f"[all] 关键数字：{json.dumps(manifest['key_numbers'], ensure_ascii=False, sort_keys=True)}")
        # 流水线结束后自动做一次独立核验。
        import verify_handover
        report = verify_handover.run_verification()
        print(verify_handover.format_report(report))
        return 0 if report["ok"] else 1

    result = pipeline.run_single(args.command)
    print(format_result(args.command, result))
    return 0


def format_result(command: str, result) -> str:
    import json
    if command == "build":
        lines = ["[build] 快照已重建："]
        for key, info in result.items():
            lines.append(f"  - {key}: {info['file']} sha256={info['sha256'][:16]}… ({info['bytes']}B)")
        return "\n".join(lines)
    if command == "probes":
        return "[probes] " + json.dumps(result, ensure_ascii=False, sort_keys=True)
    # 单个方案/基线返回的是凭证包 bundle。
    receipt = result.get("receipt", {})
    err = receipt.get("error") or {}
    artifact = result.get("artifact") or {}
    seal = result.get("seal") or {}
    lines = [f"[{command}] blueprint={result.get('blueprint_id')} "
             f"rehearsal={result.get('rehearsal_id')} status={receipt.get('status')}"]
    if err:
        lines.append(f"  阻塞：{err.get('code')} @ {err.get('stage')} "
                     f"details={json.dumps(err.get('details') or {}, ensure_ascii=False)}")
    if receipt.get("tables"):
        lines.append("  凭证行数：" + ", ".join(f"{t['table']}={t['rows']}" for t in receipt["tables"]))
    if artifact:
        lines.append(f"  候选库：{artifact.get('file')} sha256={artifact.get('sha256', '')[:16]}…")
    if seal:
        lines.append(f"  封存编号：imprint={seal.get('imprint_id')} checksum={str(seal.get('checksum'))[:16]}…")
    lines.append("  完整证据：evidence/run-" +
                 ("baseline-example.json" if command == "baseline" else f"{command}.json"))
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
