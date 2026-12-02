# r049 迁移快路讨论 · 复现包

本目录是「榫谱 TenonTrace 是否给迁移加原位 ALTER 快路」的技术讨论交付物。
主文档是 [`讨论记录.md`](./讨论记录.md)（结论、对照、决策清单）。

## 一键复现

```bash
# 主对照实验（SQLite 3.40.1 / Python 3.11，仅标准库 + 仓库内 tenontrace）
python3 -I discussions/r049-fast-path/lab/casting_lab.py \
  2>&1 | tee discussions/r049-fast-path/evidence/lab-transcript.txt

# legacy_alter_table 改写范围探针
python3 -I discussions/r049-fast-path/lab/legacy_alter_probe.py \
  2>&1 | tee discussions/r049-fast-path/evidence/legacy-alter.txt

# 真实榫谱工作台 12 个工作流证据
for f in register catalog freeze impact rehearse compare seal \
         download activate rollback history workspace; do
  python3 -m examples.walkthrough "$f"
done
```

无 `sqlite3` CLI 也可以读 [`lab/key_differences.sql`](./lab/key_differences.sql)；
其中语句与 `casting_lab.py` 执行的实验等价，脚本会把实际结果写入 `evidence/`。

## 目录

- `讨论记录.md` — 讨论记录与决策建议（含关键 SQL、实测证据、收敛条件、落地建议）
- `lab/key_differences.sql` — 关键差异 SQL（纯改名 / 类型+复合键 / FK 纪律 / 回退）
- `lab/casting_lab.py` — 七阶段对照实验运行器（55 项自检）
- `lab/legacy_alter_probe.py` — `legacy_alter_table` 行为探针
- `evidence/` — 实际运行输出（转录、工作台流程、补充时序与日志模式测量）
- `work/` — 脚本生成的实验数据库（已 gitignore，可删除重建）

## 一句话结论

纯改名在 SQLite 上是毫秒级元数据操作且能保持 FK 图与内容指纹；
改类型/改复合键没有原位语法，必须重建。快路应做成「保守白名单 + 同一凭证/通道闸门」
的候选构造器；铸样完整计划（含 `mass_text→mass_mg` 与 STRICT 目标）仍走重建，
短停写靠榫谱已有的离线候选 + 通道指针切换实现。
