-- =============================================================================
-- 审计 SQL ② 应改变的重量汇总（mass_text 文本 -> mass_mg 整数，边界对账）
-- 材料：铸样迁移评审离线复算包（TenonTrace 铸样示例的匿名校验版）
--
-- 复算方式（二选一）：
--   1) 离线一键复算：  bash scripts/run_audit.sh
--   2) 手工 SQLite：  cd review_pack && sqlite3 :memory: < sql/audit_02_change_weight_summary.sql
--
-- 迁移契约（与 data/frozen_projection.json 一致）：
--   * 旧列 src.ingot.mass_text 为 TEXT；投影规则为 TenonTrace text_integer：
--     只接受规范十进制整数（正则 0|-?[1-9][0-9]{0,18}），其余写法在演练中
--     以 cast_text 阻塞，绝不使用 SQLite 裸 CAST 的“前缀截取/失败归 0”；
--   * 目标列 tgt.cast_piece.mass_mg 为 STRICT INTEGER，字面值单位 unit='mg'；
--   * 本批替换值全部落在规范边界内侧，因此转换零截尾损耗；边界两侧的行为
--     由 sql/probe_text_to_integer.sql 的边界矩阵逐例固定。
--   * 铸样示例原始重量合计为 3840 mg（项目 README 与 walkthrough 的声明锚点）；
--     替换后交付批次合计为 8155 mg，差额 4315 mg 是匿名替换造成的汇总变动，
--     不是迁移转换损耗（详见 impact/replacement_impact.md）。
-- =============================================================================

ATTACH DATABASE 'data/zhuyang_source.sqlite'    AS src;
ATTACH DATABASE 'data/zhuyang_candidate.sqlite' AS tgt;

WITH
baseline AS (
    SELECT 3840 AS zhuyang_declared_total_mg
),
src_w0 AS (
    SELECT s.serial,
           s.mass_text AS raw_text,
           CASE
               WHEN s.mass_text IS NULL THEN NULL
               -- 无符号规范整数：全数字、长度<=19、除单个 '0' 外不得以 0 开头
               WHEN s.mass_text NOT GLOB '*[^0-9]*'
                    AND length(s.mass_text) BETWEEN 1 AND 19
                    AND (length(s.mass_text) = 1 OR substr(s.mass_text, 1, 1) <> '0') THEN 1
               -- 负规范整数：'-' 后为 [1-9][0-9]{0,18}
               WHEN substr(s.mass_text, 1, 1) = '-'
                    AND length(s.mass_text) BETWEEN 2 AND 20
                    AND substr(s.mass_text, 2) NOT GLOB '*[^0-9]*'
                    AND substr(s.mass_text, 2, 1) GLOB '[1-9]'
                    AND length(substr(s.mass_text, 2)) <= 19 THEN 1
               ELSE 0
           END AS strict_ok
    FROM src.ingot AS s
),
src_w AS (
    SELECT serial,
           raw_text,
           strict_ok,
           CASE WHEN strict_ok = 1 THEN CAST(raw_text AS INTEGER) ELSE NULL END AS strict_mg
    FROM src_w0
),
recon AS (
    SELECT w.serial,
           w.strict_ok,
           w.strict_mg,
           p.mass_mg,
           typeof(p.mass_mg) AS mg_type,
           p.unit,
           (w.strict_mg - p.mass_mg) AS loss_mg,
           CASE WHEN w.strict_mg = p.mass_mg THEN 1 ELSE 0 END AS row_exact
    FROM src_w AS w
    JOIN tgt.cast_piece AS p ON p.serial = w.serial
),
agg AS (
    SELECT
        (SELECT COUNT(*) FROM src.ingot WHERE mass_text IS NOT NULL)                       AS src_nonnull_rows,
        (SELECT COUNT(*) FROM src_w WHERE strict_ok = 1)                                  AS src_canonical_rows,
        (SELECT COUNT(*) FROM src_w WHERE COALESCE(strict_ok, 0) = 0)                     AS src_noncanonical_rows,
        (SELECT COALESCE(SUM(strict_mg), 0) FROM src_w)                                  AS src_strict_total,
        (SELECT COALESCE(SUM(CAST(mass_text AS INTEGER)), 0) FROM src.ingot)              AS src_loose_cast_total,
        (SELECT COUNT(*) FROM tgt.cast_piece)                                             AS tgt_rows,
        (SELECT COALESCE(SUM(mass_mg), 0) FROM tgt.cast_piece)                            AS tgt_int_total,
        (SELECT COUNT(*) FROM tgt.cast_piece WHERE typeof(mass_mg) = 'integer')           AS tgt_integer_type_rows,
        (SELECT COUNT(*) FROM tgt.cast_piece WHERE unit = 'mg')                           AS unit_mg_rows,
        (SELECT COUNT(*) FROM recon WHERE row_exact = 1)                                  AS exact_rows,
        (SELECT COALESCE(SUM(loss_mg), 0) FROM recon)                                     AS conversion_loss
)
SELECT check_id, check_name, expected, actual,
       CASE WHEN expected = actual THEN 'PASS' ELSE 'FAIL' END AS verdict
FROM (
    SELECT 'B01' AS check_id,
           '源库 mass_text 非空行数（缺值位置保持口径）' AS check_name,
           '4' AS expected,
           CAST(src_nonnull_rows AS TEXT) AS actual
    FROM agg
    UNION ALL
    SELECT 'B02',
           '源库 mass_text 落在规范整数边界内侧的行数',
           '4',
           CAST(src_canonical_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B03',
           '源库 mass_text 越过严格转换边界的行数（应为 0）',
           '0',
           CAST(src_noncanonical_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B04',
           '源库文本重量按严格规则解析的合计 (mg)',
           '8155',
           CAST(src_strict_total AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B05',
           '源库裸 CAST 宽松合计（本批与严格口径一致，分歧只在边界矩阵）',
           '8155',
           CAST(src_loose_cast_total AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B06',
           '候选 cast_piece 行数',
           '4',
           CAST(tgt_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B07',
           '★ 迁移后重量汇总：候选 SUM(mass_mg)（INTEGER 域，应改变的汇总）',
           '8155',
           CAST(tgt_int_total AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B08',
           '候选 mass_mg 存储类为 INTEGER 的行数',
           '4',
           CAST(tgt_integer_type_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B09',
           '源严格解析与候选 mass_mg 逐行一致的行数',
           '4',
           CAST(exact_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B10',
           '文本转整数截尾/越界损耗合计 (mg，应为 0)',
           '0',
           CAST(conversion_loss AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B11',
           '候选字面值单位 unit=''mg'' 覆盖行数',
           '4',
           CAST(unit_mg_rows AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B12',
           '铸样示例原始重量合计声明锚点 (mg，项目文档基线)',
           '3840',
           CAST((SELECT zhuyang_declared_total_mg FROM baseline) AS TEXT)
    FROM agg
    UNION ALL
    SELECT 'B13',
           '匿名替换造成的重量汇总变动 = 8155 - 3840 (mg)',
           '4315',
           CAST(tgt_int_total - (SELECT zhuyang_declared_total_mg FROM baseline) AS TEXT)
    FROM agg
) AS grid
ORDER BY check_id;
