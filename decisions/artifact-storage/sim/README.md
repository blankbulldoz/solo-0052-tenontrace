# 对比实验台

本目录用**同一份真实候选**驱动两种存放后端，不改动任何生产代码：候选字节由
`tenontrace` 自身的登记/冻结/演练代码（`sample_data`、`cartridges.register`、
`blueprints.prepare`、`rehearsal.execute`）产出，实验层只替换「字节存哪里」。

## 文件

- `lab.py`
  - `InDBBackend`：现状设计，与 `tenontrace/control.sql`、`tenontrace/store.py`
    同构——`image(digest, bytes BLOB)` 与元数据共处一个 WAL 控制库，单事务提交。
  - `ExternalBackend`：候选设计——控制库只存 digest 指针，字节写入
    `artifacts/<前2位>/<其余62位>`，写入原语为 `tmp → fsync → 原子 rename → 目录 fsync`，
    顺序固定为先落盘字节、后提交指针事务。
  - `Fault`：在两个物理点抛异常模拟进程崩溃（`CRASH_AFTER_BLOB_WRITE`、
    `GC_WHILE_ROLLBACKABLE`）。
  - `build_real_candidate()`：跑真实流水线，拿到来源字节、计划与候选字节/摘要。
- `run_scenarios.py`：两个故障现场，产出 `../evidence/summary.json` 与 4 条
  `timeline-*.jsonl`（每行一个带 UTC 时间戳、相对毫秒与本地状态快照的事件）。
- `run_probes.py`：外键结构性保护探针 + 12 轮膨胀/备份探针 → `../evidence/probes.json`。
- `run_reclamation.py`：孤儿回收与 VACUUM 成本探针 → `../evidence/reclamation.json`。

## 运行

在仓库根目录：

```bash
python3 -I decisions/artifact-storage/sim/run_scenarios.py
python3 -I decisions/artifact-storage/sim/run_probes.py
python3 -I decisions/artifact-storage/sim/run_reclamation.py
```

`-I`（隔离模式）下脚本会显式把仓库根与本目录加入 `sys.path`。仅使用标准库。
计时字段随机器抖动；指针、代数、成功/失败、孤儿与否等结构结论跨运行逐字节一致。
