# 铸样迁移交接件 · 自动取证报告

- 生成时间（UTC）：2026-12-02T06:52:31Z
- 运行命令：`python3 handover/run_handover.py all`
- Python 3.11.2 / SQLite 3.40.1
- 控制库：`state/control.sqlite`（可用 `python3 -m tenontrace --state state/control.sqlite` 打开工作台）

## 1. 快照与摘要

| 快照 | 文件 | 字节 | SHA-256（前 16） |
| --- | --- | --- | --- |
| cast_handover | `snapshots/cast_handover.sqlite` | 24576 | `2aef8e3cec473c0f` |
| id_crosswalk | `snapshots/id_crosswalk.sqlite` | 8192 | `12293ca3c19365f1` |
| weight_edges | `snapshots/weight_writing_edges.sqlite` | 8192 | `d738ded796a6f109` |
| baseline_example | `snapshots/baseline-example.sqlite` | 24576 | `c88b89d21046838b` |

## 2. 七次演练结果（凭证）

| 演练 | 计划 | 结果 |
| --- | --- | --- |
| 基线·仓库示例方案 | `tenontrace/sample_data.py::example_blueprint（仓库自带示例方案）` | 通过（heat_cell=3行, cast_piece=4行, assay_log=3行；候选 `5e29ffadbadf…`） |
| 方案甲·原文保留 | `plans/plan-a-text-preserve.json` | 通过（heat_cell=3行, cast_piece=11行, assay_log=5行；候选 `edd66de96268…`） |
| 方案乙·整数重量 | `plans/plan-b-integer-only.json` | 通过（heat_cell=3行, cast_piece=11行, assay_log=5行；候选 `63bb62c5574e…`） |
| 探针·001/1 文本键 | `plans/probe-id-keep.json` | 通过（piece_tag_keep=3行；候选 `e40c2bb9e9d3…`） |
| 探针·001/1 整数键 | `plans/probe-id-integer-key.json` | 阻塞 `cast_text` @ copy，目标列 tag_id，来源键 [['text', '001']] |
| 探针·重量写法原样 | `plans/probe-weight-keep.json` | 通过（weight_writing_keep=6行；候选 `eb22a3f28866…`） |
| 探针·重量写法整数 | `plans/probe-weight-integer.json` | 阻塞 `cast_text` @ copy，目标列 mass_mg，来源键 [['text', 'W-DEC']] |

## 3. 已确认的关键数字

- 仓库示例方案（`mass_text`→`mass_mg`，`text_integer`）封存候选中 `sum(mass_mg) = 3840`（README 基线值 3840）。
- 主交接现场方案乙候选 `cast_piece` 的 `sum(mass_mg) = 8240`（10 个规范文本重量；`'010'` 重量为空不计入）。
- 主现场行数：furnace=3、cast_piece=11、assay=5。
- `'001'` 与 `'1'` 两行除编号/班组外属性签名相同：**True**。
- 朴素数值归一（`int()`）下 001 与 1 主键冲突被复现：**True**。

## 4. 方案甲 vs 方案乙 凭证对照（tenontrace.receipts.compare）

- 同一来源：`True`；候选字节相同：`False`

| 目标表 | 对照状态 | 说明 |
| --- | --- | --- |
| `assay_log` | **equal** | 行数与内容指纹、结构摘要完全一致 |
| `cast_piece` | **changed** | 内容/结构证据不同：主表重量列契约不同（TEXT 原文 vs INTEGER 毫克）且 weight_basis 字面值不同 |
| `heat_cell` | **equal** | 行数与内容指纹、结构摘要完全一致 |

## 5. 001 与 1 的机械事实

- 源目录事实：piece_no 声明为 TEXT 且是显式主键；'001' 与 '1' 是不同字节串（hex 303031 vs 31，长度 3 vs 1），BINARY 排序下 '001' < '1'。
- SQLite 默认比较与 BINARY 排序均判定二者不相等；源表中各有 1 行，化验表分别挂载在 ('001', reading) 与 ('1', reading) 两个复合主键下。
- 两行的炉位/epoch/重量文本/批次/涂层签名完全相同，仅编号与登记班组不同，提示可能是同一铸样的两次挂牌，但这属于业务身份事实，源目录与凭证不能裁定。
- keep 投影（方案甲口径）逐字保留二者：目标库中仍是两个不同 TEXT 主键，展示与旧屏幕一致，核对标识按原文区分。
- text_integer 投影（方案乙对编号同样要求整数时）只接受规范十进制：'1'→1，'001' 触发 cast_text 阻塞；若用 Python int() 朴素归一，二者都变成 1，在 INTEGER PRIMARY KEY 上发生唯一键冲突（见 id-normalize-collision.json）。

明细见 `evidence/id-001-vs-1-facts.json` 与 `evidence/id-normalize-collision.json`。

## 6. 证据文件

- `evidence/catalog-baseline_example.json`
- `evidence/catalog-cast_handover.json`
- `evidence/catalog-id_crosswalk.json`
- `evidence/catalog-weight_edges.json`
- `evidence/compare-plan-a-plan-b.json`
- `evidence/id-001-vs-1-facts.json`
- `evidence/id-normalize-collision.json`
- `evidence/manifest.json`
- `evidence/run-baseline-example.json`
- `evidence/run-plan-a.json`
- `evidence/run-plan-b.json`
- `evidence/run-probe-id-integer-key.json`
- `evidence/run-probe-id-keep.json`
- `evidence/run-probe-weight-integer.json`
- `evidence/run-probe-weight-keep.json`
- `evidence/verification-report.json`
- `artifacts/*.sqlite`：通过凭证封存后导出的独立候选库（摘要与凭证一致）。
- `evidence/frozen/*.plan.json`：实际冻结进控制库的完整计划。

