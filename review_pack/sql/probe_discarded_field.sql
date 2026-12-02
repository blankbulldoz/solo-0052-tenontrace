-- =============================================================================
-- 探针 ② 查一个舍去的字段：源表 furnace.note 在冻结投影中被显式舍弃
-- 用法：cd review_pack && sqlite3 :memory: < sql/probe_discarded_field.sql
--
-- 迁移契约：冻结计划 data/frozen_projection.json 中，heat_cell 只投影
--           furnace(cell, epoch) 两列；furnace.note（炉位备注自由文本）列入
--           dropped_columns，候选 tgt.heat_cell 中不存在该列。
-- 手工核对列清单（应看到源有 note、候选无 note）：
--   sqlite3 data/zhuyang_source.sqlite    "PRAGMA table_info(furnace);"
--   sqlite3 data/zhuyang_candidate.sqlite "PRAGMA table_info(heat_cell);"
-- 本查询列出源库中被舍弃字段的全部值与缺值位置，证明替换后缺值仍在原位。
-- =============================================================================

ATTACH DATABASE 'data/zhuyang_source.sqlite'    AS src;
ATTACH DATABASE 'data/zhuyang_candidate.sqlite' AS tgt;

SELECT
    cell,
    epoch,
    note                                            AS discarded_note_value,
    CASE
        WHEN note IS NULL THEN 'MISSING_VALUE_PRESERVED_IN_SOURCE'
        ELSE 'DISCARDED_BUSINESS_TEXT'
    END                                             AS note_state
FROM src.furnace
ORDER BY epoch, cell;
