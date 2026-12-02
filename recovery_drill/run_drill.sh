#!/usr/bin/env bash
# 一键重演：构建两份时间点副本 -> 按通道接收 cast_night -> 独立部署验收（含沿链回退）。
# 可重复运行：构建阶段会重建 copies/ 与 workstation/；接收前自动备份目标库。
set -euo pipefail

DRILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${DRILL_DIR}/.." && pwd)"
PYTHON="${PYTHON:-python3}"

echo "=============================================================="
echo " TenonTrace 按通道恢复演习"
echo " drill dir : ${DRILL_DIR}"
echo " repo root : ${REPO_ROOT}"
echo " python    : $(${PYTHON} --version 2>&1)"
echo "=============================================================="

echo; echo "[1/3] 构建两份时间点明确的控制库副本（真实工作台链路）"
"${PYTHON}" "${DRILL_DIR}/build_scenario.py"

echo; echo "[2/3] 通道级接收：仅把 cast_night 在恢复点的候选链接回当前工位库"
"${PYTHON}" "${DRILL_DIR}/receive_lane.py" \
  --recovery-copy "${DRILL_DIR}/copies/recovery-point-20261201T0240.sqlite" \
  --state        "${DRILL_DIR}/workstation/control.sqlite" \
  --lane         cast_night \
  --map          "${DRILL_DIR}/received/numbering-map.json" \
  --report       "${DRILL_DIR}/received/reception-report.json" \
  --backup-dir   "${DRILL_DIR}/received/backup"

echo; echo "[3/3] 独立部署实跑验收（新进程 + 新端口 + 接收库备份部署，含回退）"
"${PYTHON}" "${DRILL_DIR}/accept_drill.py" "$@"

echo; echo "=============================================================="
echo " 演习完成。验收报告：${DRILL_DIR}/acceptance/ACCEPTANCE_REPORT.md"
echo " 证据 JSON ：${DRILL_DIR}/acceptance/evidence.json"
echo " 编号台账 ：${DRILL_DIR}/received/numbering-map.json"
echo " 值班手册 ：${DRILL_DIR}/README.md"
echo "=============================================================="
