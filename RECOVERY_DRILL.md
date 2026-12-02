# RECOVERY_DRILL.md — 按通道恢复演习交付入口

本题（solo-0052-tenontrace / task-r053）的完整交付在 [`recovery_drill/`](recovery_drill/README.md)：

- **值班接收办法（手册）**：[`recovery_drill/README.md`](recovery_drill/README.md)
- **可执行接收工具**：`python3 recovery_drill/receive_lane.py --recovery-copy <恢复点副本> --state <当前工位控制库> --lane cast_night`
- **一键重演**：`bash recovery_drill/run_drill.sh`（构建两份时间点副本 → 通道级接收 → 独立部署验收）
- **验收 harness**：`python3 recovery_drill/accept_drill.py`（14/14 通过：可读指针、编号对应、字节摘要、沿恢复链回退，以及保留通道完整性）
- **证据**：`recovery_drill/acceptance/evidence.json`、`recovery_drill/acceptance/ACCEPTANCE_REPORT.md`、`recovery_drill/received/numbering-map.json`

一句话结论：指定通道 `cast_night` 在恢复点的候选链（R#1 撤销候选 VR
`e097b785…642b6`）已按 SHA-256 内容寻址、编号重映射（R#1→C#3、事件→C#4）接回当前工位库；
同号不同物的 C#1（VC1 `5e29ffad…`）与保留通道 `cast_day`（当前 C#2＝VC2 `0623fdff…`，
第 3 代及三条履历）原样保住；独立部署上恢复链回退（gen1→gen2 恢复共用镜像 D0）成功。
