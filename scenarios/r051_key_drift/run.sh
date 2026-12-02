#!/usr/bin/env bash
# r051 键语义漂移现场：一键复跑登记 / 演练 / SQL 对照 / 封存与通道证据。
# 用法： bash scenarios/r051_key_drift/run.sh [额外参数透传给 run_diagnosis.py]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${REPO_ROOT}"

python3 "${SCRIPT_DIR}/run_diagnosis.py" "$@"
