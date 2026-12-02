-- ======================================================================
-- r051 直接 SQL 对照证据（TenonTrace 场景 r051-key-drift）
-- ======================================================================
-- 本文件按节标注了各自的目标库；逐节执行，例如：
--   sqlite3 out/artifacts/source_r051.sqlite            < 第 0-2 节
--   sqlite3 out/artifacts/replica_naive.sqlite         < 第 3-4 节
--   sqlite3 out/artifacts/replica_text_unify.sqlite    < 第 5 节
--   sqlite3 out/artifacts/replica_nocase_fix.sqlite    < 第 6 节
--   sqlite3 out/artifacts/imprint_canonical.sqlite    < 第 7-9 节
-- 容器无 sqlite3 CLI 时，run_diagnosis.py 已用 Python 执行全部语句并渲染 evidence/sql_evidence.md；
-- PRAGMA foreign_key_check / index_xinfo 的结果见同一证据文件第 1 节。

-- ======================================================================
-- 0. 语义原语（可在任意库执行）
-- ======================================================================
-- 语义原语：同一对文本在 BINARY / NOCASE 下的相等性，以及前导零的数值归并
SELECT 'Grid-A' = 'grid-a' COLLATE BINARY  AS case_eq_binary,
       'Grid-A' = 'grid-a' COLLATE NOCASE  AS case_eq_nocase,
       'Grid-A' = 'GRID-A' COLLATE NOCASE  AS case_upper_eq_nocase,
       '01' = '1' COLLATE BINARY           AS zero_text_eq_binary,
       CAST('01' AS INTEGER)               AS zero_text_cast_int,
       CAST('07' AS INTEGER)               AS zero_text_cast_int_7,
       1 = CAST('01' AS INTEGER)           AS zero_numeric_eq;

-- ======================================================================
-- 1. 事故源库 D1：G1 大小写组逐行对照（对 source_r051.sqlite 执行）
-- ======================================================================
-- G1 源端逐行对照：父键携带 NOCASE 排序；显式 BINARY 谓词应判不等，NOCASE/列默认应判等
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       typeof(p.grid_code) AS p_type, typeof(c.grid_code) AS c_type,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_explicit_binary,
       (p.grid_code = c.grid_code) AS eq_column_default_collation,
       (p.grid_code COLLATE NOCASE = c.grid_code COLLATE NOCASE) AS eq_nocase
FROM charge_nc c
JOIN grid_nc p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;

-- ======================================================================
-- 2. 事故源库 D1：G2 前导零组逐行对照（对 source_r051.sqlite 执行）
-- ======================================================================
-- G2 源端逐行对照：父 cell_no 为 INTEGER 存储，子 cell_no 为带前导零 TEXT
-- 列间比较按亲和规则做数值归并（eq_column_affinity=1）；
-- 一旦把两侧都压成规范 TEXT 再按 BINARY 比较（eq_text_binary），'01' 与 '1' 不等
SELECT c.charge_id,
       p.cell_no AS parent_cell, typeof(p.cell_no) AS p_type, hex(p.cell_no) AS p_hex,
       c.cell_no AS child_cell, typeof(c.cell_no) AS c_type, hex(c.cell_no) AS c_hex,
       (p.cell_no = c.cell_no) AS eq_column_affinity,
       (CAST(p.cell_no AS TEXT) COLLATE BINARY = c.cell_no COLLATE BINARY) AS eq_text_binary,
       (p.cell_no = CAST(c.cell_no AS INTEGER)) AS eq_numeric_coercion
FROM charge_zp c
JOIN grid_zp p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;

-- ======================================================================
-- 3. P0 同构复制品：目标大小写组（对 replica_naive.sqlite 执行）
-- ======================================================================
-- 目标侧（STRICT + 默认 BINARY，DDL 不带 COLLATE）：同一份投影文本
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;

-- ======================================================================
-- 4. P0 同构复制品：目标零组类型保持（对 replica_naive.sqlite 执行）
-- ======================================================================
-- P0 复制品：父 cell_no STRICT INTEGER（keep），子 cell_no STRICT ANY（keep 文本 '01'）
SELECT c.charge_id,
       p.cell_no AS parent_cell, typeof(p.cell_no) AS p_type,
       c.cell_no AS child_cell, typeof(c.cell_no) AS c_type,
       (p.cell_no = c.cell_no) AS eq_column_affinity
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;

-- ======================================================================
-- 5. P1 同构复制品：目标零组统一 TEXT（对 replica_text_unify.sqlite 执行）
-- ======================================================================
-- P1 复制品：两侧键均为 STRICT TEXT/BINARY；父值经 integer_text 成为 '1'/'7'，子值保留 '01'/'07'
SELECT c.charge_id,
       p.cell_no AS parent_cell, hex(p.cell_no) AS p_hex,
       c.cell_no AS child_cell, hex(c.cell_no) AS c_hex,
       (p.cell_no COLLATE BINARY = c.cell_no COLLATE BINARY) AS eq_binary
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;

-- ======================================================================
-- 6. 类 A 结构修复反证：NOCASE 目标矩阵（对 replica_nocase_fix.sqlite 执行；该库由 run_diagnosis 生成）
-- ======================================================================
-- 结构修复反证库（replica_nocase_fix.sqlite）：目标父键 grid_code 显式携带 COLLATE NOCASE
-- 投影值与 P0 完全相同（keep）；原始 JOIN 走父键 NOCASE 全部匹配，
-- 而显式 BINARY 谓词仍判异——证明起作用的是排序序列而非值被改写。
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary,
       (p.grid_code = c.grid_code) AS eq_parent_default_nocase
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;

-- ======================================================================
-- 7. 新方案封存库 D3：行数（对 imprint_canonical.sqlite 执行）
-- ======================================================================
SELECT 'grid_case' AS table_name, COUNT(*) AS rows FROM grid_case
UNION ALL SELECT 'charge_case', COUNT(*) FROM charge_case
UNION ALL SELECT 'grid_zero', COUNT(*) FROM grid_zero
UNION ALL SELECT 'charge_zero', COUNT(*) FROM charge_zero
UNION ALL SELECT 'key_crosswalk', COUNT(*) FROM key_crosswalk
ORDER BY table_name;

-- ======================================================================
-- 8. 新方案封存库 D3：外键未匹配计数（对 imprint_canonical.sqlite 执行）
-- ======================================================================
-- 新方案封存库：两条复合外键的未匹配子行必须为 0
SELECT 'charge_case->grid_case' AS fk_pair, COUNT(*) AS unmatched
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
WHERE p.grid_code IS NULL
UNION ALL
SELECT 'charge_zero->grid_zero', COUNT(*)
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
WHERE p.grid_code IS NULL;

-- ======================================================================
-- 9. 规范化对照表（对 source_canonical.sqlite / imprint_canonical.sqlite 执行）
-- ======================================================================
SELECT crosswalk_id, mechanism, object_table, row_ref, source_key_json, canonical_key_json, disposition FROM key_crosswalk ORDER BY crosswalk_id;
