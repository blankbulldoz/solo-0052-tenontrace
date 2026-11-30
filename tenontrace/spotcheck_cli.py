"""离线抽查核验命令行。

用法：
    python3 -m tenontrace.spotcheck_cli verify 抽查包.json
    python3 -m tenontrace.spotcheck_cli verify 抽查包.json --json

核验只读取抽查包文件本身，使用标准库重算行哈希、内容指纹、结构摘要与外键闭包，
不连接工作台、控制库或任何网络。退出码 0 表示通过，1 表示核验失败或材料无法解析。
"""
import argparse
import json
import sys

from .errors import DomainError
from .spotcheck import verify
from .wire import pretty


def load_pack(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def render(result):
    lines = [f"抽查结论：{'通过' if result.get('status') == 'passed' else '失败'}",
             f"封存编号：{result.get('imprint')} · 根表：{result.get('root_table')}",
             f"候选摘要：{result.get('candidate_sha256')}"]
    for table in result.get("tables", []):
        lines.append(f"  - {table['table']}：范围内 {table['scoped_rows']} 行 / 全表 {table['table_rows']} 行")
    if result.get("findings"):
        lines.append("失败明细：")
        for finding in result["findings"]:
            detail = f" {json.dumps(finding['details'], ensure_ascii=False)}" if finding.get("details") else ""
            lines.append(f"  [{finding['code']}] {finding['message']}{detail}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    checker = sub.add_parser("verify", help="离线核验抽查包")
    checker.add_argument("pack", help="抽查包 JSON 文件路径")
    checker.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = parser.parse_args(argv)
    try:
        result = verify(load_pack(args.pack))
    except (OSError, ValueError) as exc:
        result = {"status": "failed", "findings": [
            {"code": "pack_unreadable", "message": f"抽查包无法读取或解析：{exc}", "details": {}}]}
    except DomainError as exc:
        result = {"status": "failed", "findings": [exc.payload()]}
    print(pretty(result) if args.json else render(result))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
