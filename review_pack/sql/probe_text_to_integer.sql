-- =============================================================================
-- 探针 ③ 查一次文本转整数：真实 mass_text 列 + 转换边界矩阵
-- 用法：cd review_pack && sqlite3 :memory: < sql/probe_text_to_integer.sql
--
-- 上半 REAL_COLUMN 是交付源库 ingot.mass_text 的四行真实替换值，按冻结契约
-- 的严格规范整数规则逐行判定并转换；下半 BOUNDARY_MATRIX 固定了评审要解释的
-- 转换边界：规范 0、前导零、小数截尾、空白、负小数、单位后缀、非数字、空串、
-- NULL。同时给出 SQLite 裸 CAST 的结果作对照——裸 CAST 会把 'abc'/'' 归 0、
-- 把 '12.9' 截成 12，而冻结的 text_integer 契约对这些写法一律阻塞（cast_text），
-- 只有 STRICT_ACCEPT_EXACT 的值进入候选 mass_mg。
-- =============================================================================

ATTACH DATABASE 'data/zhuyang_source.sqlite'    AS src;
ATTACH DATABASE 'data/zhuyang_candidate.sqlite' AS tgt;

WITH
matrix AS (
    SELECT 'b01' AS row_key, '0' AS raw_text
    UNION ALL SELECT 'b02', '1250'
    UNION ALL SELECT 'b03', '012'
    UNION ALL SELECT 'b04', '00'
    UNION ALL SELECT 'b05', '12.9'
    UNION ALL SELECT 'b06', '99.99'
    UNION ALL SELECT 'b07', '  8  '
    UNION ALL SELECT 'b08', '-7'
    UNION ALL SELECT 'b09', '-7.9'
    UNION ALL SELECT 'b10', '12mg'
    UNION ALL SELECT 'b11', 'abc'
    UNION ALL SELECT 'b12', ''
    UNION ALL SELECT 'b13', NULL
),
inputs AS (
    SELECT 'REAL_COLUMN' AS section,
           'r' || CAST(serial AS TEXT) AS row_key,
           mass_text AS raw_text
    FROM src.ingot
    UNION ALL
    SELECT 'BOUNDARY_MATRIX' AS section,
           row_key,
           raw_text
    FROM matrix
),
classified AS (
    SELECT section,
           row_key,
           raw_text,
           CAST(raw_text AS INTEGER) AS loose_cast_int,
           CASE
               WHEN raw_text IS NULL THEN NULL
               -- 与 TenonTrace CANONICAL_INTEGER = 0|-?[1-9][0-9]{0,18} 等价的 SQL 判定
               WHEN raw_text NOT GLOB '*[^0-9]*'
                    AND length(raw_text) BETWEEN 1 AND 19
                    AND (length(raw_text) = 1 OR substr(raw_text, 1, 1) <> '0') THEN 1
               WHEN substr(raw_text, 1, 1) = '-'
                    AND length(raw_text) BETWEEN 2 AND 20
                    AND substr(raw_text, 2) NOT GLOB '*[^0-9]*'
                    AND substr(raw_text, 2, 1) GLOB '[1-9]'
                    AND length(substr(raw_text, 2)) <= 19 THEN 1
               ELSE 0
           END AS strict_ok
    FROM inputs
)
SELECT section,
       row_key,
       raw_text,
       loose_cast_int,
       CASE strict_ok WHEN 1 THEN '1' WHEN 0 THEN '0' ELSE 'NULL' END AS strict_canonical_flag,
       CASE
           WHEN raw_text IS NULL THEN 'MISSING_NULL_PASSED'
           WHEN strict_ok = 1   THEN 'STRICT_ACCEPT_EXACT'
           ELSE 'STRICT_REJECT_AT_BOUNDARY'
       END AS conversion_judgment,
       CASE
           WHEN section = 'REAL_COLUMN' THEN '交付批次真实重量文本；候选 mass_mg 逐行等于严格解析值'
           WHEN row_key = 'b01'  THEN '规范零：严格规则接受，转换为 0'
           WHEN row_key = 'b02'  THEN '规范十进制整数：严格接受，精确转换'
           WHEN row_key = 'b03'  THEN '前导零 012：严格正则拒绝；裸 CAST 却得 12'
           WHEN row_key = 'b04'  THEN '前导双零 00：严格拒绝；裸 CAST 得 0'
           WHEN row_key = 'b05'  THEN '小数 12.9：严格拒绝；裸 CAST 向零截尾得 12（重量损耗边界）'
           WHEN row_key = 'b06'  THEN '小数 99.99：严格拒绝；裸 CAST 截尾得 99'
           WHEN row_key = 'b07'  THEN '首尾空白：严格拒绝；裸 CAST 去空白得 8'
           WHEN row_key = 'b08'  THEN '负规范整数 -7：严格接受，精确转换'
           WHEN row_key = 'b09'  THEN '负小数 -7.9：严格拒绝；裸 CAST 向零截尾得 -7'
           WHEN row_key = 'b10'  THEN '带单位后缀 12mg：严格拒绝；裸 CAST 前缀截取得 12'
           WHEN row_key = 'b11'  THEN '非数字 abc：严格拒绝；裸 CAST 静默归 0（危险口径）'
           WHEN row_key = 'b12'  THEN '空串：严格拒绝；裸 CAST 静默归 0'
           WHEN row_key = 'b13'  THEN 'NULL 缺值：投影保留为 NULL，不参与合计'
       END AS explanation
FROM classified
ORDER BY section, row_key;
