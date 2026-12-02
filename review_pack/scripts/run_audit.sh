#!/usr/bin/env bash
# 铸样迁移评审包 · 离线复算入口
# 用法：在任意目录执行  bash review_pack/scripts/run_audit.sh
# 或进入包根目录执行  bash scripts/run_audit.sh
# 仅需 Python 3.11+（标准库 sqlite3）；不依赖 TenonTrace、网络或 sqlite3 CLI。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACK_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

PYTHON_BIN="${PYTHON:-python3}"
exec "${PYTHON_BIN}" "${PACK_DIR}/scripts/run_audit.py" --pack "${PACK_DIR}" "$@"
