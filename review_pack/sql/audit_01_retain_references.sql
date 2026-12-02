-- =============================================================================
-- 审计 SQL ① 应保留的引用判断（复合外键 + 二级外键 + 约束定义）
-- 材料：铸样迁移评审离线复算包（TenonTrace 铸样示例的匿名校验版）
--
-- 复算方式（二选一）：
--   1) 离线一键复算：  bash scripts/run_audit.sh
--   2) 手工 SQLite：  cd review_pack && sqlite3 :memory: < sql/audit_01_retain_references.sql
--      （本文件前两条 ATTACH 使用相对路径，须在包根目录 review_pack/ 下执行）
--
-- 判定口径：
--   * 复合外键 (cell, epoch) 按列顺序匹配父表主键 (cell, epoch)；
--   * SQLite 外键默认 MATCH SIMPLE：外键列中任一为 NULL 时该行不做引用校验，
--     因此 serial=8204（cell 为 NULL）是“保留下来的部分空引用”，不是孤儿；
--   * 所有检查行以 expected/actual/verdict 三列对账，verdict 必须全为 PASS。
-- =============================================================================

ATTACH DATABASE 'data/zhuyang_source.sqlite'    AS src;
ATTACH DATABASE 'data/zhuyang_candidate.sqlite' AS tgt;

WITH
src_composite AS (
    SELECT i.serial AS piece_serial,
           i.cell   AS fk_cell,
           i.epoch  AS fk_epoch,
           CASE
               WHEN i.cell IS NULL THEN 'NULL_PART_UNCHECKED'
               WHEN f.cell IS NULL THEN 'ORPHAN'
               ELSE 'MATCHED'
           END AS reference_judgment
    FROM src.ingot AS i
    LEFT JOIN src.furnace AS f
           ON f.cell  = i.cell
          AND f.epoch = i.epoch
),
tgt_composite AS (
    SELECT p.serial AS piece_serial,
           p.cell   AS fk_cell,
           p.epoch  AS fk_epoch,
           CASE
               WHEN p.cell IS NULL THEN 'NULL_PART_UNCHECKED'
               WHEN h.cell IS NULL THEN 'ORPHAN'
               ELSE 'MATCHED'
           END AS reference_judgment
    FROM tgt.cast_piece AS p
    LEFT JOIN tgt.heat_cell AS h
           ON h.cell  = p.cell
          AND h.epoch = p.epoch
),
src_secondary AS (
    SELECT a.serial, a.reading,
           CASE WHEN i.serial IS NULL THEN 'ORPHAN' ELSE 'MATCHED' END AS reference_judgment
    FROM src.assay AS a
    LEFT JOIN src.ingot AS i ON i.serial = a.serial
),
tgt_secondary AS (
    SELECT l.serial, l.reading,
           CASE WHEN p.serial IS NULL THEN 'ORPHAN' ELSE 'MATCHED' END AS reference_judgment
    FROM tgt.assay_log AS l
    LEFT JOIN tgt.cast_piece AS p ON p.serial = l.serial
),
checks AS (
    SELECT 'A01' AS check_id,
           '源库复合外键 (cell,epoch) 孤儿行（非空键部分）' AS check_name,
           '0' AS expected,
           CAST(SUM(CASE WHEN reference_judgment = 'ORPHAN' THEN 1 ELSE 0 END) AS TEXT) AS actual
    FROM src_composite
    UNION ALL
    SELECT 'A02',
           '候选复合外键 (cell,epoch) 孤儿行（非空键部分）',
           '0',
           CAST(SUM(CASE WHEN reference_judgment = 'ORPHAN' THEN 1 ELSE 0 END) AS TEXT)
    FROM tgt_composite
    UNION ALL
    SELECT 'A03',
           '候选复合外键-空键部分行（MATCH SIMPLE 不校验，缺值须保留）',
           '1',
           CAST(SUM(CASE WHEN reference_judgment = 'NULL_PART_UNCHECKED' THEN 1 ELSE 0 END) AS TEXT)
    FROM tgt_composite
    UNION ALL
    SELECT 'A04',
           '候选复合外键-键值匹配行数',
           '3',
           CAST(SUM(CASE WHEN reference_judgment = 'MATCHED' THEN 1 ELSE 0 END) AS TEXT)
    FROM tgt_composite
    UNION ALL
    SELECT 'A05',
           '源库复合外键-键值匹配行数',
           '3',
           CAST(SUM(CASE WHEN reference_judgment = 'MATCHED' THEN 1 ELSE 0 END) AS TEXT)
    FROM src_composite
    UNION ALL
    SELECT 'A06',
           '源库二级外键 assay(serial)->ingot(serial) 孤儿行',
           '0',
           CAST(SUM(CASE WHEN reference_judgment = 'ORPHAN' THEN 1 ELSE 0 END) AS TEXT)
    FROM src_secondary
    UNION ALL
    SELECT 'A07',
           '候选二级外键 assay_log(serial)->cast_piece(serial) 孤儿行',
           '0',
           CAST(SUM(CASE WHEN reference_judgment = 'ORPHAN' THEN 1 ELSE 0 END) AS TEXT)
    FROM tgt_secondary
    UNION ALL
    SELECT 'A08',
           '候选三表行数 cast_piece / heat_cell / assay_log',
           '4/3/3',
           CAST((SELECT COUNT(*) FROM tgt.cast_piece) AS TEXT) || '/' ||
           CAST((SELECT COUNT(*) FROM tgt.heat_cell)  AS TEXT) || '/' ||
           CAST((SELECT COUNT(*) FROM tgt.assay_log)   AS TEXT)
    UNION ALL
    SELECT 'A09',
           '源三表行数 ingot / furnace / assay',
           '4/3/3',
           CAST((SELECT COUNT(*) FROM src.ingot)   AS TEXT) || '/' ||
           CAST((SELECT COUNT(*) FROM src.furnace) AS TEXT) || '/' ||
           CAST((SELECT COUNT(*) FROM src.assay)   AS TEXT)
    UNION ALL
    SELECT 'A10',
           '复合与二级外键定义按列序保留（核对 sqlite_master DDL）',
           'true',
           CASE
               WHEN (SELECT INSTR(sql, 'FOREIGN KEY ("cell", "epoch") REFERENCES "heat_cell" ("cell", "epoch")')
                       FROM tgt.sqlite_master WHERE type = 'table' AND name = 'cast_piece') > 0
                AND (SELECT INSTR(sql, 'FOREIGN KEY ("serial") REFERENCES "cast_piece" ("serial")')
                       FROM tgt.sqlite_master WHERE type = 'table' AND name = 'assay_log') > 0
                AND (SELECT INSTR(sql, 'FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch)')
                       FROM src.sqlite_master WHERE type = 'table' AND name = 'ingot') > 0
                AND (SELECT INSTR(sql, 'FOREIGN KEY (serial) REFERENCES ingot(serial)')
                       FROM src.sqlite_master WHERE type = 'table' AND name = 'assay') > 0
               THEN 'true' ELSE 'false'
           END
)
SELECT check_id,
       check_name,
       expected,
       actual,
       CASE WHEN expected = actual THEN 'PASS' ELSE 'FAIL' END AS verdict
FROM checks
ORDER BY check_id;
