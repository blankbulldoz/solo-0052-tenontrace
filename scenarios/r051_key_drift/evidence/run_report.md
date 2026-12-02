# r051 演练运行报告

- 开始：2026-12-02T03:08:42.417234+00:00
- 结束：2026-12-02T03:08:42.685124+00:00
- SQLite：3.40.1 / Python 3.11.2
- 全部断言通过：**True**（41 项）

| 检查 | 结果 | 细节 |
| --- | --- | --- |
| scene.sources_built | PASS |  |
| scene.d1_header | PASS |  |
| register.d1_digest | PASS | 11f0d23a7fae47b0 |
| register.idempotent | PASS | catalog tables=11 rows |
| register.d2_digest | PASS |  |
| register.d1_image_bytes_match | PASS |  |
| register.d2_image_bytes_match | PASS |  |
| catalog.captures_nocase_collation | PASS | [{"collation": "NOCASE", "column": "grid_code", "descending": false, "expression": false}] |
| catalog.composite_pk | PASS |  |
| catalog.composite_fk | PASS |  |
| freeze.P0_naive | PASS | blueprint_id=1 |
| freeze.P1_text_unify | PASS | blueprint_id=2 |
| freeze.P2_cast_guard | PASS | blueprint_id=3 |
| freeze.P3_canonical | PASS | blueprint_id=4 |
| rehearse.P0_blocked_fk_integrity | PASS | findings=[{'parent': 'grid_case', 'reference': 0, 'rowid': None, 'table': 'charge_case'}, {'parent': 'grid_case', 'reference': 0, 'rowid': None, 'table': 'charg |
| rehearse.P0_case_rows_only | PASS | {"counts": {"charge_case": 3}, "parents": {"charge_case": ["grid_case"]}} |
| rehearse.P1_blocked_fk_integrity | PASS | findings=[{'parent': 'grid_zero', 'reference': 0, 'rowid': None, 'table': 'charge_zero'}, {'parent': 'grid_zero', 'reference': 0, 'rowid': None, 'table': 'charg |
| rehearse.P1_case_and_zero_rows | PASS | {"counts": {"charge_zero": 2, "charge_case": 3}, "parents": {"charge_zero": ["grid_zero"], "charge_case": ["grid_case"]}} |
| rehearse.P2_blocked_cast_text_copy | PASS | {"column": "cell_no", "source": "charge_zp", "source_key": [["integer", "201"]], "target": "charge_zero"} |
| rehearse.P2_names_zero_row_and_column | PASS | {"column": "cell_no", "target": "charge_zero", "source": "charge_zp", "source_key": [["integer", "201"]]} |
| rehearse.P3_passed | PASS | {"grid_case": 2, "charge_case": 4, "grid_zero": 2, "charge_zero": 3, "key_crosswalk": 9} |
| rehearse.P3_row_counts | PASS | {"grid_case": 2, "charge_case": 4, "grid_zero": 2, "charge_zero": 3, "key_crosswalk": 9} |
| compare.canonical_runs_content_equal | PASS | {"charge_case": "equal", "charge_zero": "equal", "grid_case": "equal", "grid_zero": "equal", "key_crosswalk": "equal"} |
| seal.idempotent_same_id | PASS | imprint_id=1 |
| seal.checksum_binds_candidate | PASS |  |
| seal.imprint_image_digest | PASS |  |
| lane.created_gen0_origin_source | PASS | lane=r051_furnace_key |
| lane.activated_gen1_candidate | PASS | active=c23c493d96f73d51 |
| lane.rollback_gen2_restores_source | PASS |  |
| lane.history_actions | PASS | ["rollback", "activate"] |
| lane.restored_image_matches_d2 | PASS |  |
| workspace.overview_records | PASS | {"blueprints": 4, "cartridges": 2, "imprints": 1, "lanes": 1, "rehearsals": 5} |
| replica.P0_fk_counts_match_receipt | PASS | replica={'charge_case': 3} receipt={'charge_case': 3} |
| replica.P1_fk_counts_match_receipt | PASS | replica={'charge_zero': 2, 'charge_case': 3} receipt={'charge_zero': 2, 'charge_case': 3} |
| fix.nocase_collation_target_fk_clean | PASS | [] |
| fix.nocase_matrix_all_matched_under_parent_collation | PASS | {"101": 1, "102": 1, "103": 1, "104": 1} |
| fix.nocase_matrix_binary_still_distinguishes_variants | PASS | {"101": 0, "102": 0, "103": 1, "104": 0} |
| sql.P0_case_orphan_rows | PASS | [101, 102, 104] |
| sql.P0_zero_rows_all_match | PASS | [] |
| sql.P1_case_orphan_rows | PASS | [101, 102, 104] |
| sql.P1_zero_orphan_rows | PASS | [201, 202] |

## 产物

- `evidence/summary.json` — 全部编号、摘要、findings 与断言
- `evidence/receipts/*.json` — 四份演练的完整凭证（含阻塞错误细节）
- `evidence/plans/*_plan.json` — 冻结计划原文
- `evidence/sql_evidence.md` / `sql_evidence.json` — 直接 SQL 对照（含 NOCASE 修复反证）
- `evidence/projection_audit.md` / `.json` — 逐行投影前后值
- `evidence/row_verdicts.json` / `ROW_VERDICTS.md` — 行级 A/B 裁定
- `evidence/lane_history.json` / `compare_canonical_runs.json` / `workspace.json`
- `direct_sql_checks.sql` — 可手工复跑的 SQL
- `out/artifacts/*.sqlite` — 源库 D1/D2、登记回读镜像、P0/P1 同构复制品、NOCASE 修复反证库、P3 封存库 D3、回退镜像
