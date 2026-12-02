# 铸样迁移评审包 · 离线复算报告

- 材料：铸样迁移评审离线复算材料（TenonTrace 铸样示例·类别保持替换版）
- 材料日期：2026-12-02　评审窗口：2026-12 月底迁移评审
- 复算器：`scripts/run_audit.py`（Python 标准库，离线）
- 总体结论：**PASS —— 全部声明结果复算一致**

## 1. 字节指纹校验

共校验 23 个交付文件（SHA256SUMS.txt + MANIFEST.json）。

| 文件 | SHA-256（前 16 位） | 结果 |
| --- | --- | --- |
| README.md | 319669d37532b3d6 | OK |
| data/frozen_expected.json | 5f6f72b5f0784165 | OK |
| data/frozen_projection.json | a5364936e0759f15 | OK |
| data/frozen_receipt.json | 8bad87a510c2a8a2 | OK |
| data/snapshots/candidate_assay_log.csv | f93872c6cf9b6383 | OK |
| data/snapshots/candidate_cast_piece.csv | c91872e4d74561cd | OK |
| data/snapshots/candidate_heat_cell.csv | 7225bc5d2cc8fb86 | OK |
| data/snapshots/source_assay.csv | f93872c6cf9b6383 | OK |
| data/snapshots/source_furnace.csv | 0e62a8e0cbf1ac24 | OK |
| data/snapshots/source_ingot.csv | b2c89779ae3e23d3 | OK |
| data/zhuyang_candidate.sqlite | 6bc24e0338bd7177 | OK |
| data/zhuyang_source.sqlite | 36ecf829d422a634 | OK |
| impact/replacement_impact.json | fea8900bcea97859 | OK |
| impact/replacement_impact.md | cb48ca11d652d4b9 | OK |
| scripts/run_audit.py | f83d78c490b1b93d | OK |
| scripts/run_audit.sh | f4aaf0dde0cb3bb7 | OK |
| sql/audit_01_retain_references.sql | 14c47c2440ba5821 | OK |
| sql/audit_02_change_weight_summary.sql | d28aea63f94525c1 | OK |
| sql/probe_composite_fk.sql | b4b85e5f25c8c3d5 | OK |
| sql/probe_discarded_field.sql | d27cbf979aaa1afb | OK |
| sql/probe_text_to_integer.sql | b13cc194e2a380f4 | OK |
| 审阅说明.md | 440ccc16b2520da4 | OK |
| MANIFEST.json | 7e65065a691a42f3 | OK |

## 2. 数据库完整性与引用 PRAGMA

### source：`data/zhuyang_source.sqlite`

- `PRAGMA integrity_check`：ok
- `PRAGMA foreign_key_check` 违规行数：0
- 列结构：

| 表 | 列 |
| --- | --- |
| assay | serial, reading, memo |
| furnace | cell, epoch, note |
| ingot | serial, cell, epoch, mass_text, batch_ref, coating |

### candidate：`data/zhuyang_candidate.sqlite`

- `PRAGMA integrity_check`：ok
- `PRAGMA foreign_key_check` 违规行数：0
- 列结构：

| 表 | 列 |
| --- | --- |
| assay_log | serial, reading, memo |
| cast_piece | serial, cell, epoch, mass_mg, batch_ref, coating, unit |
| heat_cell | cell, epoch |

## 3. 两条审计 SQL 的判定网格

### `sql/audit_01_retain_references.sql`

| check_id | check_name | expected | actual | verdict |
| --- | --- | --- | --- | --- |
| A01 | 源库复合外键 (cell,epoch) 孤儿行（非空键部分） | 0 | 0 | PASS |
| A02 | 候选复合外键 (cell,epoch) 孤儿行（非空键部分） | 0 | 0 | PASS |
| A03 | 候选复合外键-空键部分行（MATCH SIMPLE 不校验，缺值须保留） | 1 | 1 | PASS |
| A04 | 候选复合外键-键值匹配行数 | 3 | 3 | PASS |
| A05 | 源库复合外键-键值匹配行数 | 3 | 3 | PASS |
| A06 | 源库二级外键 assay(serial)->ingot(serial) 孤儿行 | 0 | 0 | PASS |
| A07 | 候选二级外键 assay_log(serial)->cast_piece(serial) 孤儿行 | 0 | 0 | PASS |
| A08 | 候选三表行数 cast_piece / heat_cell / assay_log | 4/3/3 | 4/3/3 | PASS |
| A09 | 源三表行数 ingot / furnace / assay | 4/3/3 | 4/3/3 | PASS |
| A10 | 复合与二级外键定义按列序保留（核对 sqlite_master DDL） | true | true | PASS |

### `sql/audit_02_change_weight_summary.sql`

| check_id | check_name | expected | actual | verdict |
| --- | --- | --- | --- | --- |
| B01 | 源库 mass_text 非空行数（缺值位置保持口径） | 4 | 4 | PASS |
| B02 | 源库 mass_text 落在规范整数边界内侧的行数 | 4 | 4 | PASS |
| B03 | 源库 mass_text 越过严格转换边界的行数（应为 0） | 0 | 0 | PASS |
| B04 | 源库文本重量按严格规则解析的合计 (mg) | 8155 | 8155 | PASS |
| B05 | 源库裸 CAST 宽松合计（本批与严格口径一致，分歧只在边界矩阵） | 8155 | 8155 | PASS |
| B06 | 候选 cast_piece 行数 | 4 | 4 | PASS |
| B07 | ★ 迁移后重量汇总：候选 SUM(mass_mg)（INTEGER 域，应改变的汇总） | 8155 | 8155 | PASS |
| B08 | 候选 mass_mg 存储类为 INTEGER 的行数 | 4 | 4 | PASS |
| B09 | 源严格解析与候选 mass_mg 逐行一致的行数 | 4 | 4 | PASS |
| B10 | 文本转整数截尾/越界损耗合计 (mg，应为 0) | 0 | 0 | PASS |
| B11 | 候选字面值单位 unit='mg' 覆盖行数 | 4 | 4 | PASS |
| B12 | 铸样示例原始重量合计声明锚点 (mg，项目文档基线) | 3840 | 3840 | PASS |
| B13 | 匿名替换造成的重量汇总变动 = 8155 - 3840 (mg) | 4315 | 4315 | PASS |

## 4. 三条现场探针结果（冻结快照）

### `sql/probe_composite_fk.sql`

| cast_piece_serial | fk_cell | fk_epoch | parent_cell | parent_epoch | reference_judgment |
| --- | --- | --- | --- | --- | --- |
| 8201 | c17 | 103 | c17 | 103 | COMPOSITE_FK_MATCHED |
| 8202 | c17 | 104 | c17 | 104 | COMPOSITE_FK_MATCHED |
| 8203 | d29 | 104 | d29 | 104 | COMPOSITE_FK_MATCHED |
| 8204 | NULL | 104 | NULL | NULL | NULL_PART_UNCHECKED |

### `sql/probe_discarded_field.sql`

| cell | epoch | discarded_note_value | note_state |
| --- | --- | --- | --- |
| c17 | 103 | 重熔 | DISCARDED_BUSINESS_TEXT |
| c17 | 104 | NULL | MISSING_VALUE_PRESERVED_IN_SOURCE |
| d29 | 104 | 窄流槽 | DISCARDED_BUSINESS_TEXT |

### `sql/probe_text_to_integer.sql`

| section | row_key | raw_text | loose_cast_int | strict_canonical_flag | conversion_judgment | explanation |
| --- | --- | --- | --- | --- | --- | --- |
| BOUNDARY_MATRIX | b01 | 0 | 0 | 1 | STRICT_ACCEPT_EXACT | 规范零：严格规则接受，转换为 0 |
| BOUNDARY_MATRIX | b02 | 1250 | 1250 | 1 | STRICT_ACCEPT_EXACT | 规范十进制整数：严格接受，精确转换 |
| BOUNDARY_MATRIX | b03 | 012 | 12 | 0 | STRICT_REJECT_AT_BOUNDARY | 前导零 012：严格正则拒绝；裸 CAST 却得 12 |
| BOUNDARY_MATRIX | b04 | 00 | 0 | 0 | STRICT_REJECT_AT_BOUNDARY | 前导双零 00：严格拒绝；裸 CAST 得 0 |
| BOUNDARY_MATRIX | b05 | 12.9 | 12 | 0 | STRICT_REJECT_AT_BOUNDARY | 小数 12.9：严格拒绝；裸 CAST 向零截尾得 12（重量损耗边界） |
| BOUNDARY_MATRIX | b06 | 99.99 | 99 | 0 | STRICT_REJECT_AT_BOUNDARY | 小数 99.99：严格拒绝；裸 CAST 截尾得 99 |
| BOUNDARY_MATRIX | b07 |   8   | 8 | 0 | STRICT_REJECT_AT_BOUNDARY | 首尾空白：严格拒绝；裸 CAST 去空白得 8 |
| BOUNDARY_MATRIX | b08 | -7 | -7 | 1 | STRICT_ACCEPT_EXACT | 负规范整数 -7：严格接受，精确转换 |
| BOUNDARY_MATRIX | b09 | -7.9 | -7 | 0 | STRICT_REJECT_AT_BOUNDARY | 负小数 -7.9：严格拒绝；裸 CAST 向零截尾得 -7 |
| BOUNDARY_MATRIX | b10 | 12mg | 12 | 0 | STRICT_REJECT_AT_BOUNDARY | 带单位后缀 12mg：严格拒绝；裸 CAST 前缀截取得 12 |
| BOUNDARY_MATRIX | b11 | abc | 0 | 0 | STRICT_REJECT_AT_BOUNDARY | 非数字 abc：严格拒绝；裸 CAST 静默归 0（危险口径） |
| BOUNDARY_MATRIX | b12 |  | 0 | 0 | STRICT_REJECT_AT_BOUNDARY | 空串：严格拒绝；裸 CAST 静默归 0 |
| BOUNDARY_MATRIX | b13 | NULL | NULL | NULL | MISSING_NULL_PASSED | NULL 缺值：投影保留为 NULL，不参与合计 |
| REAL_COLUMN | r8201 | 2640 | 2640 | 1 | STRICT_ACCEPT_EXACT | 交付批次真实重量文本；候选 mass_mg 逐行等于严格解析值 |
| REAL_COLUMN | r8202 | 3180 | 3180 | 1 | STRICT_ACCEPT_EXACT | 交付批次真实重量文本；候选 mass_mg 逐行等于严格解析值 |
| REAL_COLUMN | r8203 | 1475 | 1475 | 1 | STRICT_ACCEPT_EXACT | 交付批次真实重量文本；候选 mass_mg 逐行等于严格解析值 |
| REAL_COLUMN | r8204 | 860 | 860 | 1 | STRICT_ACCEPT_EXACT | 交付批次真实重量文本；候选 mass_mg 逐行等于严格解析值 |

## 5. 表内容指纹与 CSV 冻结投影

| 表（库:表） | 行数 | 内容指纹 content_sha256 |
| --- | --- | --- |
| source:furnace | 3 | ff1c89d9aba93ac2de06fa9c072637ed7e7a53fa5ad3a0297f12dc885ae30a4b |
| source:ingot | 4 | c99e84b269653b7489d1f504d3a3730805de837324752e0313699c27e0634456 |
| source:assay | 3 | e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b |
| candidate:heat_cell | 3 | 0b9e75d8bda3e5ff139fe251d09935fb1391c43ae3910478d8a9542e3e5748b8 |
| candidate:cast_piece | 4 | f042095b6e341d0086ef8ea7cda5f7731a21354d394fd75c2775f519e9e41e0f |
| candidate:assay_log | 3 | e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b |

| CSV 快照 | 结果 | 行数/原因 |
| --- | --- | --- |
| data/snapshots/source_furnace.csv | OK | 3 |
| data/snapshots/source_ingot.csv | OK | 4 |
| data/snapshots/source_assay.csv | OK | 3 |
| data/snapshots/candidate_heat_cell.csv | OK | 3 |
| data/snapshots/candidate_cast_piece.csv | OK | 4 |
| data/snapshots/candidate_assay_log.csv | OK | 3 |

## 6. 检查汇总

| 检查项 | 结果 | 细节 |
| --- | --- | --- |
| 字节指纹 README.md | PASS |  |
| 字节指纹 data/frozen_expected.json | PASS |  |
| 字节指纹 data/frozen_projection.json | PASS |  |
| 字节指纹 data/frozen_receipt.json | PASS |  |
| 字节指纹 data/snapshots/candidate_assay_log.csv | PASS |  |
| 字节指纹 data/snapshots/candidate_cast_piece.csv | PASS |  |
| 字节指纹 data/snapshots/candidate_heat_cell.csv | PASS |  |
| 字节指纹 data/snapshots/source_assay.csv | PASS |  |
| 字节指纹 data/snapshots/source_furnace.csv | PASS |  |
| 字节指纹 data/snapshots/source_ingot.csv | PASS |  |
| 字节指纹 data/zhuyang_candidate.sqlite | PASS |  |
| 字节指纹 data/zhuyang_source.sqlite | PASS |  |
| 字节指纹 impact/replacement_impact.json | PASS |  |
| 字节指纹 impact/replacement_impact.md | PASS |  |
| 字节指纹 scripts/run_audit.py | PASS |  |
| 字节指纹 scripts/run_audit.sh | PASS |  |
| 字节指纹 sql/audit_01_retain_references.sql | PASS |  |
| 字节指纹 sql/audit_02_change_weight_summary.sql | PASS |  |
| 字节指纹 sql/probe_composite_fk.sql | PASS |  |
| 字节指纹 sql/probe_discarded_field.sql | PASS |  |
| 字节指纹 sql/probe_text_to_integer.sql | PASS |  |
| 字节指纹 审阅说明.md | PASS |  |
| 字节指纹 MANIFEST.json | PASS |  |
| MANIFEST 指纹 README.md | PASS | MANIFEST 声明 319669d37532b3d607c1dd444b45ca61e449672ba3f1a9e1d83634a6baa588ea 实际 319669d37532b3d607c1dd444b45ca61e449672ba3f1a9e1d83634a6baa588ea |
| MANIFEST 指纹 data/frozen_expected.json | PASS | MANIFEST 声明 5f6f72b5f0784165f80aab7edc58dc4f05ecc8d73474d4ada8de44c79f4e718b 实际 5f6f72b5f0784165f80aab7edc58dc4f05ecc8d73474d4ada8de44c79f4e718b |
| MANIFEST 指纹 data/frozen_projection.json | PASS | MANIFEST 声明 a5364936e0759f158d3579e2a269fef61b867e7ae89e4ea8d0012c7fb1149e06 实际 a5364936e0759f158d3579e2a269fef61b867e7ae89e4ea8d0012c7fb1149e06 |
| MANIFEST 指纹 data/frozen_receipt.json | PASS | MANIFEST 声明 8bad87a510c2a8a2ae6b738e6e578923aca206aeeb3b6016887db351d2a22726 实际 8bad87a510c2a8a2ae6b738e6e578923aca206aeeb3b6016887db351d2a22726 |
| MANIFEST 指纹 data/snapshots/candidate_assay_log.csv | PASS | MANIFEST 声明 f93872c6cf9b63833bea40d9e696fd99774c7ea7de8346a515ca8d08f9a4fb10 实际 f93872c6cf9b63833bea40d9e696fd99774c7ea7de8346a515ca8d08f9a4fb10 |
| MANIFEST 指纹 data/snapshots/candidate_cast_piece.csv | PASS | MANIFEST 声明 c91872e4d74561cdce840abafa3012005d5fbca5ad10138f31568330eec065eb 实际 c91872e4d74561cdce840abafa3012005d5fbca5ad10138f31568330eec065eb |
| MANIFEST 指纹 data/snapshots/candidate_heat_cell.csv | PASS | MANIFEST 声明 7225bc5d2cc8fb86e6282c46d4903451ede1e64fc67f3fde4f948e5de1ee5590 实际 7225bc5d2cc8fb86e6282c46d4903451ede1e64fc67f3fde4f948e5de1ee5590 |
| MANIFEST 指纹 data/snapshots/source_assay.csv | PASS | MANIFEST 声明 f93872c6cf9b63833bea40d9e696fd99774c7ea7de8346a515ca8d08f9a4fb10 实际 f93872c6cf9b63833bea40d9e696fd99774c7ea7de8346a515ca8d08f9a4fb10 |
| MANIFEST 指纹 data/snapshots/source_furnace.csv | PASS | MANIFEST 声明 0e62a8e0cbf1ac248e5e9eac1db236fec31e3c04b2bcbc0390cfb239703855c1 实际 0e62a8e0cbf1ac248e5e9eac1db236fec31e3c04b2bcbc0390cfb239703855c1 |
| MANIFEST 指纹 data/snapshots/source_ingot.csv | PASS | MANIFEST 声明 b2c89779ae3e23d3185c80786dca74b3705134f23aabfbd4325c0ee3a6078993 实际 b2c89779ae3e23d3185c80786dca74b3705134f23aabfbd4325c0ee3a6078993 |
| MANIFEST 指纹 data/zhuyang_candidate.sqlite | PASS | MANIFEST 声明 6bc24e0338bd7177f83aa07c6f408b41b56a5ba82b202be2ed73cba820508a01 实际 6bc24e0338bd7177f83aa07c6f408b41b56a5ba82b202be2ed73cba820508a01 |
| MANIFEST 指纹 data/zhuyang_source.sqlite | PASS | MANIFEST 声明 36ecf829d422a634e37f7170743b4ea776b7e02c3910bc1105fbec8b7eeb0b75 实际 36ecf829d422a634e37f7170743b4ea776b7e02c3910bc1105fbec8b7eeb0b75 |
| MANIFEST 指纹 impact/replacement_impact.json | PASS | MANIFEST 声明 fea8900bcea97859b85dc83f1e495dc28f0792020c161e4d7c671124df6b55cb 实际 fea8900bcea97859b85dc83f1e495dc28f0792020c161e4d7c671124df6b55cb |
| MANIFEST 指纹 impact/replacement_impact.md | PASS | MANIFEST 声明 cb48ca11d652d4b97510379e29b5e78cf5dfdeb6a4c85776db79c5e45f6b6c0f 实际 cb48ca11d652d4b97510379e29b5e78cf5dfdeb6a4c85776db79c5e45f6b6c0f |
| MANIFEST 指纹 scripts/run_audit.py | PASS | MANIFEST 声明 f83d78c490b1b93d93ba17af56faeaa0e60aa5bf23ae6301a2cd8d1374d80c58 实际 f83d78c490b1b93d93ba17af56faeaa0e60aa5bf23ae6301a2cd8d1374d80c58 |
| MANIFEST 指纹 scripts/run_audit.sh | PASS | MANIFEST 声明 f4aaf0dde0cb3bb705b8d3ff253c4559d4747791fc8042e9ebf8e8b2d1e8e4d2 实际 f4aaf0dde0cb3bb705b8d3ff253c4559d4747791fc8042e9ebf8e8b2d1e8e4d2 |
| MANIFEST 指纹 sql/audit_01_retain_references.sql | PASS | MANIFEST 声明 14c47c2440ba582124428b09000c5af7457e4ca1eea8e364061a42813e5130e4 实际 14c47c2440ba582124428b09000c5af7457e4ca1eea8e364061a42813e5130e4 |
| MANIFEST 指纹 sql/audit_02_change_weight_summary.sql | PASS | MANIFEST 声明 d28aea63f94525c13190c73ce65885b8bea989f49b11f5442d1224ab5ffafec7 实际 d28aea63f94525c13190c73ce65885b8bea989f49b11f5442d1224ab5ffafec7 |
| MANIFEST 指纹 sql/probe_composite_fk.sql | PASS | MANIFEST 声明 b4b85e5f25c8c3d5f50cb11d9f98def35c25d69cecac9d9cd23b8958f8b96f2a 实际 b4b85e5f25c8c3d5f50cb11d9f98def35c25d69cecac9d9cd23b8958f8b96f2a |
| MANIFEST 指纹 sql/probe_discarded_field.sql | PASS | MANIFEST 声明 d27cbf979aaa1afb8d31f851f33df1d2726060642d82ea3e713d4941b468a40e 实际 d27cbf979aaa1afb8d31f851f33df1d2726060642d82ea3e713d4941b468a40e |
| MANIFEST 指纹 sql/probe_text_to_integer.sql | PASS | MANIFEST 声明 b13cc194e2a380f4ae65153e420b534b71d86d7afa203d06b6affe4ab6da6ef4 实际 b13cc194e2a380f4ae65153e420b534b71d86d7afa203d06b6affe4ab6da6ef4 |
| MANIFEST 指纹 审阅说明.md | PASS | MANIFEST 声明 440ccc16b2520da4389c0d4aee6dec5f2920d16903c2c2588085624bfc124494 实际 440ccc16b2520da4389c0d4aee6dec5f2920d16903c2c2588085624bfc124494 |
| source integrity_check=ok | PASS | ['ok'] |
| source foreign_key_check 无违规 | PASS | 0 行违规 |
| source 列结构 furnace | PASS | 期望 ['cell', 'epoch', 'note'] 实际 ['cell', 'epoch', 'note'] |
| source 列结构 ingot | PASS | 期望 ['serial', 'cell', 'epoch', 'mass_text', 'batch_ref', 'coating'] 实际 ['serial', 'cell', 'epoch', 'mass_text', 'batch_ref', 'coating'] |
| source 列结构 assay | PASS | 期望 ['serial', 'reading', 'memo'] 实际 ['serial', 'reading', 'memo'] |
| candidate integrity_check=ok | PASS | ['ok'] |
| candidate foreign_key_check 无违规 | PASS | 0 行违规 |
| candidate 列结构 heat_cell | PASS | 期望 ['cell', 'epoch'] 实际 ['cell', 'epoch'] |
| candidate 列结构 cast_piece | PASS | 期望 ['serial', 'cell', 'epoch', 'mass_mg', 'batch_ref', 'coating', 'unit'] 实际 ['serial', 'cell', 'epoch', 'mass_mg', 'batch_ref', 'coating', 'unit'] |
| candidate 列结构 assay_log | PASS | 期望 ['serial', 'reading', 'memo'] 实际 ['serial', 'reading', 'memo'] |
| 结果复算一致 audit_01_retain_references.sql | PASS | 10 行 |
| 审计判定全 PASS audit_01_retain_references.sql | PASS | 10 项检查全部 PASS |
| 结果复算一致 audit_02_change_weight_summary.sql | PASS | 13 行 |
| 审计判定全 PASS audit_02_change_weight_summary.sql | PASS | 13 项检查全部 PASS |
| 结果复算一致 probe_composite_fk.sql | PASS | 4 行 |
| 结果复算一致 probe_discarded_field.sql | PASS | 3 行 |
| 结果复算一致 probe_text_to_integer.sql | PASS | 17 行 |
| 内容指纹 source:furnace | PASS | 期望 ff1c89d9aba93ac2de06fa9c072637ed7e7a53fa5ad3a0297f12dc885ae30a4b 实际 ff1c89d9aba93ac2de06fa9c072637ed7e7a53fa5ad3a0297f12dc885ae30a4b |
| 内容指纹 source:ingot | PASS | 期望 c99e84b269653b7489d1f504d3a3730805de837324752e0313699c27e0634456 实际 c99e84b269653b7489d1f504d3a3730805de837324752e0313699c27e0634456 |
| 内容指纹 source:assay | PASS | 期望 e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b 实际 e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b |
| 内容指纹 candidate:heat_cell | PASS | 期望 0b9e75d8bda3e5ff139fe251d09935fb1391c43ae3910478d8a9542e3e5748b8 实际 0b9e75d8bda3e5ff139fe251d09935fb1391c43ae3910478d8a9542e3e5748b8 |
| 内容指纹 candidate:cast_piece | PASS | 期望 f042095b6e341d0086ef8ea7cda5f7731a21354d394fd75c2775f519e9e41e0f 实际 f042095b6e341d0086ef8ea7cda5f7731a21354d394fd75c2775f519e9e41e0f |
| 内容指纹 candidate:assay_log | PASS | 期望 e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b 实际 e71bf85d96e91e856d72612d2f06eee7608b962d74ebab5d784edeba7727308b |
| CSV 快照一致 data/snapshots/source_furnace.csv | PASS | 3 行 |
| CSV 快照一致 data/snapshots/source_ingot.csv | PASS | 4 行 |
| CSV 快照一致 data/snapshots/source_assay.csv | PASS | 3 行 |
| CSV 快照一致 data/snapshots/candidate_heat_cell.csv | PASS | 3 行 |
| CSV 快照一致 data/snapshots/candidate_cast_piece.csv | PASS | 4 行 |
| CSV 快照一致 data/snapshots/candidate_assay_log.csv | PASS | 3 行 |
