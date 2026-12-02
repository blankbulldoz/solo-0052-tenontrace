# 铸样迁移接手件 · TenonTrace 交接包

> 交给另一个班组的**真实可演交接件**：从仓库自带的「锭样示例方案」出发，
> 把两条交接口径做成两份各自能跑的方案，并补了 `001` 与 `1` 的现场。
> 所有结论都由榫谱（TenonTrace）同一套引擎实跑产生，证据文件、候选库、
> 控制库履历齐备，可用自带的独立核验脚本逐条复核。

## 先读哪份

| 文件 | 给谁看 | 内容 |
| --- | --- | --- |
| **[`交接手册.md`](交接手册.md)** | 接手人（主文档） | 背景、两条口径的契约映射、已确认结论、`001/1` 结论、实演步骤、找人矩阵、业务待决清单、签收单 |
| **[`确认路由.json`](确认路由.json)** | 接手人 + 交接双方负责人 | 机器可读的「分歧信号 → 规则 → 负责人角色 → 要问的问题 → 证据位置 → 确认后动作」 |
| [`evidence/evidence-report.md`](evidence/evidence-report.md) | 任何想快速看结果的人 | 本次全量运行自动生成的取证报告（数字、摘要、对照表） |
| [`evidence/verification-report.json`](evidence/verification-report.json) | 复核人 | 37 项独立核验的逐项 PASS/FAIL |
| [`plans/`](plans/) | 想改计划的人 | 方案甲、方案乙与 4 个边界探针的原生计划 JSON |
| [`kit/`](kit/)、[`run_handover.py`](run_handover.py)、[`verify_handover.py`](verify_handover.py) | 执行/复核人 | 流水线与独立核验脚本（只用标准库 + 仓库 `tenontrace`） |

## 三条命令实演（在仓库根目录 `/workspace` 下）

```bash
# 1) 一键全量重演：重建快照、控制库、7 次演练、5 份封存候选与全部证据，
#    结束自动跑 37 项独立核验。约几秒，不需要网络、不需要起服务。
python3 handover/run_handover.py all

# 2) 只做独立证据核验（不重跑，直接重新打开快照/候选/凭证比对）
python3 handover/verify_handover.py

# 3) 浏览器里看同一套控制库（登记、计划、凭证、封存、下载候选）
python3 -m tenontrace --state handover/state/control.sqlite --port 8736
#    打开 http://127.0.0.1:8736
```

也可以单独跑某一份方案（各自独立、可重复；会向控制库追加履历并刷新对应证据包）：

```bash
python3 handover/run_handover.py plan-a   # 方案甲：旧重量显示保留原文本
python3 handover/run_handover.py plan-b   # 方案乙：新库重量只能是整数
python3 handover/run_handover.py probes    # 001/1 标识探针 + 重量写法边界探针
python3 handover/run_handover.py baseline  # 仓库自带示例方案基线（mass_mg 合计 3840）
python3 handover/run_handover.py build     # 只重建 handover/snapshots/ 下的快照文件
```

环境要求与榫谱一致：Python 3.11+、SQLite 3.37+（本次实跑：Python 3.11.2 / SQLite 3.40.1），仅标准库。

## 这次实跑的结果（`all` 的预期输出）

- 独立核验 **37/37 PASS**（见 `evidence/verification-report.json`）。
- **基线示例**（仓库 `tenontrace/sample_data.py` 的示例方案，口径二的规范实现）：
  演练通过，候选 `cast_piece.mass_mg` 合计 **3840**，候选 SHA-256
  `5e29ffadbadf9d6340730c7eca1e5c47fda9bd3e5f2fa000dce2987c440607a2`
  —— 与 `python3 -m examples.walkthrough rehearse` 产生的候选摘要完全相同。
- **方案甲**（`mass_text TEXT` + `keep`，原文逐字保留）：通过，3 表 3/11/5 行，
  候选 `edd66de96268…`；11 行重量文本与源 `IS` 逐行相等（含 NULL）。
- **方案乙**（`mass_mg INTEGER` + `text_integer`，只能整数）：通过，3/11/5 行，
  `sum(mass_mg) = 8240`，候选 `63bb62c5574e…`。
- **甲乙对照**（真实 `tenontrace.receipts.compare`）：`heat_cell=equal`、
  `assay_log=equal`、`cast_piece=changed` —— 只有重量契约不同，关系骨架与编号未变。
- **`001`/`1` 现场**：源库中二者是不同 TEXT 主键（hex `303031` vs `31`，各 1 行，
  化验分别挂接）；`keep` 下并存为两个标识；严格 `text_integer` 对 `'001'` 阻塞
  （`cast_text`，定位来源键 `['text','001']`）；朴素 `int()` 归一在 INTEGER 主键上
  必撞唯一约束。两行除编号/班组外属性完全相同，**疑似同一铸样，但“是否同一”属业务裁定**。
- **重量写法边界探针**：`'1250.0'`、`'1,500'`、`' 990 '`、`'待定'` 在整数契约下
  首个阻塞在 `W-DEC`（`cast_text`）；原文保留契约下 6 种写法全部原样通过。

## 两份方案怎么选、分歧找谁

两条口径分别落成两份**各自能运行、都能产出通过凭证与封存库**的方案：

| | 方案甲（口径一） | 方案乙（口径二） |
| --- | --- | --- |
| 计划文件 | `plans/plan-a-text-preserve.json` | `plans/plan-b-integer-only.json` |
| 重量列 | `cast_piece.mass_text` **TEXT / keep** | `cast_piece.mass_mg` **INTEGER / text_integer** |
| 承诺 | 旧屏幕/旧台账显示逐字不变 | 新库重量只能是规范整数 |
| 主现场演练 | passed，已封存（imprint 2） | passed，已封存（imprint 3） |
| 候选库 | `artifacts/plan-a-text-candidate.sqlite` | `artifacts/plan-b-integer-candidate.sqlite` |
| 证据包 | `evidence/run-plan-a.json` | `evidence/run-plan-b.json` |
| 规则 owner（角色） | 铸样车间值班工长（旧显示/挂牌口径） | 数据迁移负责人（新库契约） |

**当两份方案结果不同（或探针阻塞）时，不要自行改规则、删行或静默转换**：
打开 [`确认路由.json`](确认路由.json) 或《交接手册》第 6 节，按分歧信号找到对应规则的
负责人角色，带上 `evidence/` 里的凭证去确认；确认结论记入《交接手册》第 7 节的决策表，
再按指引重跑。真实姓名与联系方式在交接会上填入路由文件的 `roles[].contact`。

## 目录地图

```
handover/
├── README.md                 # 本文件
├── 交接手册.md                # 完整接手文档（结论、Runbook、路由、签收单）
├── 确认路由.json              # 规则→负责人→问题→证据 的机器可读路由
├── run_handover.py           # 实演入口（all / plan-a / plan-b / probes / baseline / verify）
├── verify_handover.py        # 标准库独立核验（37 项）
├── kit/
│   ├── sources.py            # 三份现场快照 + 基线快照的确定性构造
│   └── pipeline.py           # 登记/冻结/演练/封存/取证全流程（调用 tenontrace 库 API）
├── plans/                    # 2 份正式方案 + 4 个探针计划（原生计划 JSON）
├── snapshots/                # 冻结来源快照（.sqlite，可直接打开）
├── state/control.sqlite      # 交接控制库（4 登记/7 计划/7 演练/5 封存，可用工作台打开）
├── artifacts/                # 5 份通过凭证导出的独立候选库（SHA-256 与凭证一致）
└── evidence/                 # 凭证包、目录事实、001/1 事实、对照、核验报告、冻结计划
```

> 数据说明：本包的现场数据是为交接演练合成的**铸样镜像**（沿用仓库示例的炉位/锭样/化验
> 域并加入 `001/1` 与重量写法边界）。真实交接时，把当班导出的源快照放到 `snapshots/`
> 并按同样流程登记即可；流水线不依赖任何外部服务。
