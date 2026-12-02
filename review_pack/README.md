# 铸样迁移评审包 · 离线复算材料

面向 **2026 年 12 月底第三方迁移评审** 的自包含材料。材料直接以 TenonTrace（榫谱）内置的
**铸样（锭样）示例**为数据源（`tenontrace/sample_data.py`：炉位 `furnace`、锭样 `ingot`、
化验 `assay` 三张关联表、共 10 行），用它替代真实业务库；业务值经过**确定性、类别保持**的
替换处理。第三方**只拿到本目录**，即可离线跑出与材料声明完全一致的结果。

- 不需要 TenonTrace 工程、不需要联网、不需要安装 sqlite3 命令行；
- 仅需 Python 3.11+（使用标准库 `sqlite3`；构建验证环境为 Python 3.11.2 / SQLite 3.40.1）；
- 全部判定由两条审计 SQL 给出，复算器负责执行、对账与指纹校验。

---

## 1. 一分钟复算

在本包根目录（`review_pack/`）下执行任一入口：

```bash
bash scripts/run_audit.sh
# 或
python3 scripts/run_audit.py
# 或指定包路径（在任意目录执行）
python3 /path/to/review_pack/scripts/run_audit.py --pack /path/to/review_pack
```

预期输出末尾为：

```
复算检查 N/N 通过。
结论： PASS —— 第三方仅凭本包即可复现全部声明结果。
```

进程退出码为 `0`（任何不一致都会以退出码 `1` 失败并在 `reports/audit_report.md` 列出原因）。
复算器会：校验 `SHA256SUMS.txt` / `MANIFEST.json` 字节指纹 → 对两个 SQLite 库做
`integrity_check` / `foreign_key_check` / 列结构核对 → 执行 `sql/` 下全部 SQL 并与
`data/frozen_expected.json` 逐行对账 → 重算 6 张表的内容指纹 → 核对 6 份 CSV 冻结快照 →
生成 `reports/audit_report.md` 与 `reports/audit_report.json`。

有 sqlite3 CLI 的评审人也可以直接手工跑审计（须在包根目录，SQL 内为相对 ATTACH 路径）：

```bash
cd review_pack
sqlite3 :memory: < sql/audit_01_retain_references.sql
sqlite3 :memory: < sql/audit_02_change_weight_summary.sql
```

用任意 SQLite 图形工具（DB Browser for SQLite 等）打开
`data/zhuyang_source.sqlite` 与 `data/zhuyang_candidate.sqlite` 亦可直接浏览。

## 2. 两条审计 SQL（本次评审的主证据）

| 审计 | 文件 | 验证的判断 | 冻结结果 |
| --- | --- | --- | --- |
| 审计一 | [`sql/audit_01_retain_references.sql`](sql/audit_01_retain_references.sql) | **应保留的引用判断**：复合外键 `cast_piece(cell,epoch)→heat_cell(cell,epoch)` 与源 `ingot(cell,epoch)→furnace(cell,epoch)` 同序同列保留；二级外键 `assay_log(serial)→cast_piece(serial)`；空键部分行按 MATCH SIMPLE 合法保留 | A01–A10 共 **10 项全部 PASS**；孤儿 0、匹配 3、空键部分 1 |
| 审计二 | [`sql/audit_02_change_weight_summary.sql`](sql/audit_02_change_weight_summary.sql) | **应改变的重量汇总**：`mass_text`（TEXT）经严格 `text_integer` 边界转换为 `mass_mg`（INTEGER）后的汇总与逐行对账 | B01–B13 共 **13 项全部 PASS**；交付批次 `SUM(mass_mg)=8155 mg`，转换损耗 0；铸样原始锚点 3840 mg；替换造成的汇总变动 `8155−3840=4315 mg` |

> 两个“变动”不要混淆：**8155 vs 3840 的差额 4315 来自业务值匿名替换**（替换影响，见
> [`impact/replacement_impact.md`](impact/replacement_impact.md)）；**文本转整数的迁移转换损耗为 0**，
> 因为交付的 4 个重量文本全部落在规范十进制整数边界内侧。边界两侧行为由探针③的矩阵逐例固定。

## 3. 三个现场可查点

| 要求 | 查询 | 预期要点 |
| --- | --- | --- |
| 查一条复合外键 | [`sql/probe_composite_fk.sql`](sql/probe_composite_fk.sql) | 4 行锭样逐行给出父复合键命中：3 行 `COMPOSITE_FK_MATCHED`，serial=8204（`cell=NULL`）为 `NULL_PART_UNCHECKED` |
| 查一个舍去的字段 | [`sql/probe_discarded_field.sql`](sql/probe_discarded_field.sql) | 源表 `furnace.note` 三行（含 1 个 NULL）；冻结计划将其列入 `dropped_columns`，候选 `heat_cell` 只有 `cell,epoch` 两列 |
| 查一次文本转整数 | [`sql/probe_text_to_integer.sql`](sql/probe_text_to_integer.sql) | 4 行真实 `mass_text` 全部 `STRICT_ACCEPT_EXACT`；13 例边界矩阵展示 `'012'→12`（严格规则拒绝）、`'12.9'` 裸 CAST 截尾为 12、`'abc'`/`''` 裸 CAST 归 0 等边界 |

## 4. 目录结构

```
review_pack/
├── README.md                         # 本入口
├── 审阅说明.md                        # 评审说明（背景、契约、口径、签收清单、边界）
├── MANIFEST.json                     # 交付文件清单 + 每文件 SHA-256/字节数
├── SHA256SUMS.txt                    # 全部交付文件的 SHA-256（sha256sum 格式）
├── sql/
│   ├── audit_01_retain_references.sql    # 审计一：引用判断（10 项判定网格）
│   ├── audit_02_change_weight_summary.sql# 审计二：重量汇总（13 项判定网格）
│   ├── probe_composite_fk.sql           # 探针：复合外键证据
│   ├── probe_discarded_field.sql         # 探针：舍去字段 note
│   └── probe_text_to_integer.sql         # 探针：文本转整数 + 边界矩阵
├── scripts/
│   ├── run_audit.py                  # 离线复算器（仅标准库；可被构建器复用）
│   └── run_audit.sh                  # 一键入口
├── data/
│   ├── zhuyang_source.sqlite         # 可打开的源库（替换后铸样，3 表 10 行，含 FK/索引/BLOB/NULL）
│   ├── zhuyang_candidate.sqlite      # 可打开的候选库（TenonTrace 引擎按冻结计划产出的通过凭证候选）
│   ├── frozen_projection.json        # 冻结投影：完整蓝图、舍弃字段、转换/引用契约、替换策略
│   ├── frozen_receipt.json           # 引擎演练通过凭证（状态 passed、三表行数与内容/结构指纹）
│   ├── frozen_expected.json          # 材料声明的全部 SQL 结果与指纹基准（复算对账目标）
│   └── snapshots/                    # 6 份 CSV 冻结行投影（源 3 + 候选 3，复算器逐行核对）
├── impact/
│   ├── replacement_impact.md         # 替换影响核验（人读）：哪些汇总/指纹变动、哪些判断不变
│   └── replacement_impact.json       # 同上的机器可读对比（原值铸样 vs 替换交付，同计划）
└── reports/
    ├── audit_report.md               # 最近一次复算报告（全部网格/指纹/检查明细）
    └── audit_report.json             # 最近一次复算的机器可读结果
```

## 5. 制品指纹（与 `SHA256SUMS.txt` 一致）

| 制品 | 字节数 | SHA-256 |
| --- | --- | --- |
| `data/zhuyang_source.sqlite` | 24576 | `36ecf829d422a634e37f7170743b4ea776b7e02c3910bc1105fbec8b7eeb0b75` |
| `data/zhuyang_candidate.sqlite` | 24576 | `6bc24e0338bd7177f83aa07c6f408b41b56a5ba82b202be2ed73cba820508a01` |

复算器每次运行都会重新计算并比对；若文件被改动，`SHA256SUMS` 校验或结果对账会立即失败。

## 6. 交付边界与对应表

- **交付范围 = 本 `review_pack/` 目录内的全部文件**（可整体打包为 zip 移交）。
- 任务要求“原值与替换对应表留在交付范围之外”：编制方生成的
  `原值 → 替换值` 对应表仅保存在工作区私有目录 `.review-private/replacement_map.json`，
  **不在本包内、不随材料交付**。包内只保留替换后数据、结构与 aggregate 级对比结论
  （`impact/`），足以解释迁移所需的相等关系、缺值与转换边界。
- 本材料是评审用**离线复算样本**，不是生产库迁移方案的全部合规评估；平台边界
  （视图/触发器/虚拟表/WAL 快照不在接入范围，旧默认值/触发行为/引用动作需外部评估）
  详见 [`审阅说明.md`](审阅说明.md) 第 8 节。
