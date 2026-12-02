-- =============================================================================
-- 探针 ① 查一条复合外键：候选 cast_piece(cell, epoch) -> heat_cell(cell, epoch)
-- 用法：cd review_pack && sqlite3 :memory: < sql/probe_composite_fk.sql
--       （或运行 python3 scripts/run_audit.py，结果会冻结进 reports/audit_report.md）
--
-- 说明：这是评审现场可直接执行的“一条复合外键”查询。逐行给出外键值、父表
--       命中的复合键与判定；serial=8204 的 cell 为 NULL，按 MATCH SIMPLE
--       属于“部分空引用、不触发校验”，不是孤儿。
-- 其它可手工执行的核对：
--   sqlite3 data/zhuyang_candidate.sqlite "PRAGMA foreign_key_list(cast_piece);"
--   sqlite3 data/zhuyang_candidate.sqlite "PRAGMA foreign_key_check;"
-- =============================================================================

ATTACH DATABASE 'data/zhuyang_source.sqlite'    AS src;
ATTACH DATABASE 'data/zhuyang_candidate.sqlite' AS tgt;

SELECT
    p.serial                                          AS cast_piece_serial,
    p.cell                                            AS fk_cell,
    p.epoch                                           AS fk_epoch,
    h.cell                                            AS parent_cell,
    h.epoch                                           AS parent_epoch,
    CASE
        WHEN p.cell IS NULL THEN 'NULL_PART_UNCHECKED'
        WHEN h.cell IS NULL THEN 'ORPHAN_COMPOSITE_KEY'
        ELSE 'COMPOSITE_FK_MATCHED'
    END                                               AS reference_judgment
FROM tgt.cast_piece AS p
LEFT JOIN tgt.heat_cell AS h
       ON h.cell  = p.cell
      AND h.epoch = p.epoch
ORDER BY p.serial;
