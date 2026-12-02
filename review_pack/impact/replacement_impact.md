# 替换影响核验：哪些汇总与字节指纹会变动

- 替换种子：`20261202`（确定性、可重放构建）
- 对比口径：同一冻结评审计划（舍弃 note、text_integer、保留复合外键），仅替换业务值
- 原值-替换对应表：`.review-private/replacement_map.json`（编制方留存），**不包含在 `review_pack/` 交付范围内**

## 1. 汇总与缺值（原值铸样 → 交付替换值）

| 指标 | 原值铸样 | 替换交付 | 是否变动 |
| --- | --- | --- | --- |
| 铸样重量汇总（源 mass_text 解析合计, mg） | `3840` | `8155` | **变动** |
| 迁移后重量汇总（候选 SUM(mass_mg), mg） | `3840` | `8155` | **变动** |
| furnace.epoch 数值合计 | `11` | `311` | **变动** |
| ingot.serial 数值合计 | `1610` | `32810` | **变动** |
| assay.reading 数值合计 | `4` | `34` | **变动** |
| 候选 cast_piece.unit='mg' 行数 | `4` | `4` | 不变 |
| 源行数 furnace/ingot/assay | `3/4/3` | `3/4/3` | 不变 |
| 候选行数 heat_cell/cast_piece/assay_log | `3/4/3` | `3/4/3` | 不变 |
| furnace.note 缺值行数（被舍弃字段） | `1` | `1` | 不变 |
| ingot.cell 缺值行数（复合外键空键部分） | `1` | `1` | 不变 |
| ingot.batch_ref 缺值行数 | `1` | `1` | 不变 |
| ingot.coating 缺值行数 | `2` | `2` | 不变 |
| assay.memo 缺值行数 | `1` | `1` | 不变 |
| mass_text 规范整数边界内行数 | `4` | `4` | 不变 |
| mass_text 越过严格边界行数 | `0` | `0` | 不变 |

结论：所有依赖业务值的数值汇总（重量、epoch/serial/reading 合计）随替换变动；
行数、各列缺值数、规范边界内/外行数保持不变——这正是解释迁移所需的相等关系、缺值与转换边界。

## 2. 引用判断（替换前后必须一致）

| 检查 | 原值铸样判定 | 替换交付判定 | 保持 |
| --- | --- | --- | --- |
| 源复合外键判定 | `{"MATCHED": 3, "NULL_PART": 1, "ORPHAN": 0, "fk_check_violations": 0}` | `{"MATCHED": 3, "NULL_PART": 1, "ORPHAN": 0, "fk_check_violations": 0}` | ✅ 一致 |
| 候选复合外键判定 | `{"MATCHED": 3, "NULL_PART": 1, "ORPHAN": 0, "fk_check_violations": 0}` | `{"MATCHED": 3, "NULL_PART": 1, "ORPHAN": 0, "fk_check_violations": 0}` | ✅ 一致 |
| 源二级外键判定 | `{"MATCHED": 3, "NULL_PART": 0, "ORPHAN": 0, "fk_check_violations": 0}` | `{"MATCHED": 3, "NULL_PART": 0, "ORPHAN": 0, "fk_check_violations": 0}` | ✅ 一致 |
| 候选二级外键判定 | `{"MATCHED": 3, "NULL_PART": 0, "ORPHAN": 0, "fk_check_violations": 0}` | `{"MATCHED": 3, "NULL_PART": 0, "ORPHAN": 0, "fk_check_violations": 0}` | ✅ 一致 |

## 3. 字节指纹（文件 SHA-256）

| 制品 | 字节数 | SHA-256 |
| --- | --- | --- |
| original_source（tenontrace raw_example() 字节（工作区基线）） | 24576 | `c88b89d21046838b92ef379b4d1dfb3d6b6362932ab47e700b67eb02fda0c710` |
| replaced_source（review_pack/data/zhuyang_source.sqlite） | 24576 | `36ecf829d422a634e37f7170743b4ea776b7e02c3910bc1105fbec8b7eeb0b75` |
| original_candidate（.review-private/work/orig_candidate.sqlite（不交付）） | 24576 | `8da606d63d50fa7e95a9eea46881362a9237e36d262392c14cc7dabac1364774` |
| replaced_candidate（review_pack/data/zhuyang_candidate.sqlite） | 24576 | `6bc24e0338bd7177f83aa07c6f408b41b56a5ba82b202be2ed73cba820508a01` |

替换后源库与候选库的文件字节指纹均与原值版不同；候选库由 TenonTrace 引擎在同一计划下重建。

## 4. 表内容指纹与结构指纹

| 表 | 行数 | 内容指纹 content_sha256 |
| --- | --- | --- |
| `original_source:furnace` | 3 | `0ae4713a2e7303a20905b86746248e9120911e90eac67d625713441e2002d682` |
| `original_source:ingot` | 4 | `b176f1ad446d9c818a65e93b1b16bf64af836f71f59d06d18ff7fa16e31d1a43` |
| `original_source:assay` | 3 | `2b31b24805894c8cd4c7aea32a732e42685780a60732c8c83775d54b14ceb7c9` |
| `replaced_source:furnace` | 3 | `ff1c89d9aba93ac2de06fa9c072637ed7e7a53fa5ad3a0297f12dc885ae30a4b` |
| `replaced_source:ingot` | 4 | `c99e84b269653b7489d1f504d3a3730805de837324752e0313699c27e0634456` |
| `replaced_source:assay` | 3 | `e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b` |
| `original_candidate:heat_cell` | 3 | `ec3f803ecdb3b4bf2c818a1a6921502d66c55e6f88ff28837cbedfe68d282772` |
| `original_candidate:cast_piece` | 4 | `9708fb4d46c9e5a4655bdf3259735351b2cad9071574eb6b1e22c630f1bf59a4` |
| `original_candidate:assay_log` | 3 | `2b31b24805894c8cd4c7aea32a732e42685780a60732c8c83775d54b14ceb7c9` |
| `replaced_candidate:heat_cell` | 3 | `0b9e75d8bda3e5ff139fe251d09935fb1391c43ae3910478d8a9542e3e5748b8` |
| `replaced_candidate:cast_piece` | 4 | `f042095b6e341d0086ef8ea7cda5f7731a21354d394fd75c2775f519e9e41e0f` |
| `replaced_candidate:assay_log` | 3 | `e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b` |

TenonTrace 演练凭证中的候选表结构指纹（schema_sha256）在替换前后**完全一致**；候选三张表的内容指纹**全部改变**。

## 5. 核验结论

1. **会变动的**：一切值依赖的汇总（重量合计 3840 → 8155 mg、各键列数值合计）、全部表内容指纹、四个数据库制品的文件字节指纹。
2. **不会变动的**：表行数（3/4/3）、复合外键与二级外键的判定（孤儿 0、空键部分 1、匹配 3）、各列 NULL 缺值位置与数量、BLOB 存储类、mass_text 规范整数边界计数（4/0）、候选表结构指纹与迁移契约。
3. 因此第三方复算时，审计 SQL 的**判定结构与 PASS 结论**不依赖具体业务值；材料声明的 8155、4315 等数字对应交付的替换值，运行 `python3 scripts/run_audit.py` 即逐一对账。
