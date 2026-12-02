# r051 直接 SQL 对照证据（自动生成）

- 生成时间（UTC）：2026-12-02T03:08:42.417234+00:00
- SQLite 运行库：3.40.1（Python sqlite3 模块）
- 源 D1：`out/artifacts/source_r051.sqlite`（经登记入口回读，摘要见 summary.json）
- P0 同构复制品：`out/artifacts/replica_naive.sqlite`（tenontrace.ddl/copy 同代码重建）
- P1 同构复制品：`out/artifacts/replica_text_unify.sqlite`
- 新方案封存库 D3：`out/artifacts/imprint_canonical.sqlite`（/api/imprints 下载，摘要与凭证一致）
- 手工复跑：`python3 scenarios/r051_key_drift/run_diagnosis.py` 或对各库执行 `direct_sql_checks.sql`

## 1. 源库目录事实（DDL / 外键 / 索引排序序列 / foreign_key_check）

### 1.1 D1 建表 SQL（注意 `COLLATE NOCASE` 与列亲和）

```sql
CREATE TABLE charge_nc (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    bay_no    INTEGER NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, bay_no) REFERENCES grid_nc(grid_code, bay_no)
)

CREATE TABLE charge_zp (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    cell_no   TEXT NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, cell_no) REFERENCES grid_zp(grid_code, cell_no)
)

CREATE TABLE grid_nc (
    grid_code TEXT COLLATE NOCASE NOT NULL,
    bay_no    INTEGER NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, bay_no)
) WITHOUT ROWID

CREATE TABLE grid_zp (
    grid_code TEXT NOT NULL,
    cell_no   INTEGER NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, cell_no)
) WITHOUT ROWID
```

### 1.2 D1 `PRAGMA foreign_key_check`（源库自己的检查，应为空）

#### foreign_key_check（PRAGMA）

```sql
PRAGMA foreign_key_check;
```

| table | rowid | parent | fkid |
| --- | --- | --- | --- |

### 1.3.1 索引 `charge_nc_key` on `charge_nc` (unique=False, origin=c) —— xinfo 末列为 collation

| seqno | cid | name | desc | coll | key |
| --- | --- | --- | --- | --- | --- |
| `0` | `1` | `grid_code` | `0` | `BINARY` | `1` |
| `1` | `2` | `bay_no` | `0` | `BINARY` | `1` |
| `2` | `-1` | `NULL` | `0` | `BINARY` | `0` |

### 1.3.2 索引 `charge_zp_key` on `charge_zp` (unique=False, origin=c) —— xinfo 末列为 collation

| seqno | cid | name | desc | coll | key |
| --- | --- | --- | --- | --- | --- |
| `0` | `1` | `grid_code` | `0` | `BINARY` | `1` |
| `1` | `2` | `cell_no` | `0` | `BINARY` | `1` |
| `2` | `-1` | `NULL` | `0` | `BINARY` | `0` |

### 1.3.3 索引 `sqlite_autoindex_grid_nc_1` on `grid_nc` (unique=True, origin=pk) —— xinfo 末列为 collation

| seqno | cid | name | desc | coll | key |
| --- | --- | --- | --- | --- | --- |
| `0` | `0` | `grid_code` | `0` | `NOCASE` | `1` |
| `1` | `1` | `bay_no` | `0` | `BINARY` | `1` |
| `2` | `2` | `label` | `0` | `BINARY` | `0` |

### 1.3.4 索引 `sqlite_autoindex_grid_zp_1` on `grid_zp` (unique=True, origin=pk) —— xinfo 末列为 collation

| seqno | cid | name | desc | coll | key |
| --- | --- | --- | --- | --- | --- |
| `0` | `0` | `grid_code` | `0` | `BINARY` | `1` |
| `1` | `1` | `cell_no` | `0` | `BINARY` | `1` |
| `2` | `2` | `label` | `0` | `BINARY` | `0` |

## 2. 语义原语与源端逐行对照

#### SQL_PRIMITIVES（SQL）

```sql
-- 语义原语：同一对文本在 BINARY / NOCASE 下的相等性，以及前导零的数值归并
SELECT 'Grid-A' = 'grid-a' COLLATE BINARY  AS case_eq_binary,
       'Grid-A' = 'grid-a' COLLATE NOCASE  AS case_eq_nocase,
       'Grid-A' = 'GRID-A' COLLATE NOCASE  AS case_upper_eq_nocase,
       '01' = '1' COLLATE BINARY           AS zero_text_eq_binary,
       CAST('01' AS INTEGER)               AS zero_text_cast_int,
       CAST('07' AS INTEGER)               AS zero_text_cast_int_7,
       1 = CAST('01' AS INTEGER)           AS zero_numeric_eq;
```

| case_eq_binary | case_eq_nocase | case_upper_eq_nocase | zero_text_eq_binary | zero_text_cast_int | zero_text_cast_int_7 | zero_numeric_eq |
| --- | --- | --- | --- | --- | --- | --- |
| `0` | `1` | `1` | `0` | `1` | `7` | `1` |

#### SQL_CASE_MATRIX_SOURCE（SQL）

```sql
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
```

| charge_id | parent_code | child_code | p_type | c_type | p_hex | c_hex | eq_explicit_binary | eq_column_default_collation | eq_nocase |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `101` | `Grid-A` | `grid-a` | `text` | `text` | `477269642D41` | `677269642D61` | `0` | `1` | `1` |
| `102` | `Grid-A` | `GRID-A` | `text` | `text` | `477269642D41` | `475249442D41` | `0` | `1` | `1` |
| `103` | `Grid-A` | `Grid-A` | `text` | `text` | `477269642D41` | `477269642D41` | `1` | `1` | `1` |
| `104` | `Grid-B` | `grid-b` | `text` | `text` | `477269642D42` | `677269642D62` | `0` | `1` | `1` |

#### SQL_ZERO_MATRIX_SOURCE（SQL）

```sql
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
```

| charge_id | parent_cell | p_type | p_hex | child_cell | c_type | c_hex | eq_column_affinity | eq_text_binary | eq_numeric_coercion |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `201` | `1` | `integer` | `31` | `01` | `text` | `3031` | `1` | `0` | `1` |
| `202` | `7` | `integer` | `37` | `07` | `text` | `3037` | `1` | `0` | `1` |
| `203` | `1` | `integer` | `31` | `1` | `text` | `31` | `1` | `1` | `1` |

## 3. P0 朴素忠实目标侧（与 HTTP 阻塞凭证 findings 一致）

#### SQL_CASE_MATRIX_TARGET（SQL）

```sql
-- 目标侧（STRICT + 默认 BINARY，DDL 不带 COLLATE）：同一份投影文本
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;
```

| charge_id | parent_code | child_code | p_hex | c_hex | eq_binary |
| --- | --- | --- | --- | --- | --- |
| `101` | `NULL` | `grid-a` | `""` | `677269642D61` | `NULL` |
| `102` | `NULL` | `GRID-A` | `""` | `475249442D41` | `NULL` |
| `103` | `Grid-A` | `Grid-A` | `477269642D41` | `477269642D41` | `1` |
| `104` | `NULL` | `grid-b` | `""` | `677269642D62` | `NULL` |

#### SQL_ZERO_MATRIX_TARGET_A（SQL）

```sql
-- P0 复制品：父 cell_no STRICT INTEGER（keep），子 cell_no STRICT ANY（keep 文本 '01'）
SELECT c.charge_id,
       p.cell_no AS parent_cell, typeof(p.cell_no) AS p_type,
       c.cell_no AS child_cell, typeof(c.cell_no) AS c_type,
       (p.cell_no = c.cell_no) AS eq_column_affinity
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;
```

| charge_id | parent_cell | p_type | child_cell | c_type | eq_column_affinity |
| --- | --- | --- | --- | --- | --- |
| `201` | `1` | `integer` | `01` | `text` | `1` |
| `202` | `7` | `integer` | `07` | `text` | `1` |
| `203` | `1` | `integer` | `1` | `text` | `1` |

P0 复制品 `PRAGMA foreign_key_check`：`[{"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}, {"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}, {"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}]`

## 4. P1 统一 TEXT 事故目标侧

#### SQL_CASE_MATRIX_TARGET（SQL）

```sql
-- 目标侧（STRICT + 默认 BINARY，DDL 不带 COLLATE）：同一份投影文本
SELECT c.charge_id,
       p.grid_code AS parent_code, c.grid_code AS child_code,
       hex(p.grid_code) AS p_hex, hex(c.grid_code) AS c_hex,
       (p.grid_code COLLATE BINARY = c.grid_code COLLATE BINARY) AS eq_binary
FROM charge_case c
LEFT JOIN grid_case p ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no
ORDER BY c.charge_id;
```

| charge_id | parent_code | child_code | p_hex | c_hex | eq_binary |
| --- | --- | --- | --- | --- | --- |
| `101` | `NULL` | `grid-a` | `""` | `677269642D61` | `NULL` |
| `102` | `NULL` | `GRID-A` | `""` | `475249442D41` | `NULL` |
| `103` | `Grid-A` | `Grid-A` | `477269642D41` | `477269642D41` | `1` |
| `104` | `NULL` | `grid-b` | `""` | `677269642D62` | `NULL` |

#### SQL_ZERO_MATRIX_TARGET_B（SQL）

```sql
-- P1 复制品：两侧键均为 STRICT TEXT/BINARY；父值经 integer_text 成为 '1'/'7'，子值保留 '01'/'07'
SELECT c.charge_id,
       p.cell_no AS parent_cell, hex(p.cell_no) AS p_hex,
       c.cell_no AS child_cell, hex(c.cell_no) AS c_hex,
       (p.cell_no COLLATE BINARY = c.cell_no COLLATE BINARY) AS eq_binary
FROM charge_zero c
LEFT JOIN grid_zero p ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no
ORDER BY c.charge_id;
```

| charge_id | parent_cell | p_hex | child_cell | c_hex | eq_binary |
| --- | --- | --- | --- | --- | --- |
| `201` | `NULL` | `""` | `01` | `3031` | `NULL` |
| `202` | `NULL` | `""` | `07` | `3037` | `NULL` |
| `203` | `1` | `31` | `1` | `31` | `1` |

P1 复制品 `PRAGMA foreign_key_check`：`[{"table": "charge_zero", "rowid": null, "parent": "grid_zero", "reference": 0}, {"table": "charge_zero", "rowid": null, "parent": "grid_zero", "reference": 0}, {"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}, {"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}, {"table": "charge_case", "rowid": null, "parent": "grid_case", "reference": 0}]`

## 5. 类 A 结构修复反证：目标父键携带 `COLLATE NOCASE`（值不改写）

用同一套 keep 投影值、同一 STRICT/WITHOUT ROWID 形状，仅在目标父键 DDL 上恢复 `COLLATE NOCASE`（对应计划契约扩展点：目标键列可选 collation），落盘为 `out/artifacts/replica_nocase_fix.sqlite`。

`PRAGMA foreign_key_check`：`[]`（应为空）

#### query（SQL）

```sql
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
```

| charge_id | parent_code | child_code | eq_binary | eq_parent_default_nocase |
| --- | --- | --- | --- | --- |
| `101` | `Grid-A` | `grid-a` | `0` | `1` |
| `102` | `Grid-A` | `GRID-A` | `0` | `1` |
| `103` | `Grid-A` | `Grid-A` | `1` | `1` |
| `104` | `Grid-B` | `grid-b` | `0` | `1` |

解释：`eq_binary` 列对大小写变体仍为 0（BINARY 字节不同），但 `eq_parent_default_nocase` 全部为 1 且 FK 检查为空——证明差异纯粹来自排序序列，把源键排序语义带入目标即可修复类 A 行，无需任何值投影。

## 6. 新方案封存库 D3（通过凭证绑定字节；规范化孪生源 + keep）

#### SQL_COUNTS（SQL）

```sql
SELECT 'grid_case' AS table_name, COUNT(*) AS rows FROM grid_case
UNION ALL SELECT 'charge_case', COUNT(*) FROM charge_case
UNION ALL SELECT 'grid_zero', COUNT(*) FROM grid_zero
UNION ALL SELECT 'charge_zero', COUNT(*) FROM charge_zero
UNION ALL SELECT 'key_crosswalk', COUNT(*) FROM key_crosswalk
ORDER BY table_name;
```

| table_name | rows |
| --- | --- |
| `charge_case` | `4` |
| `charge_zero` | `3` |
| `grid_case` | `2` |
| `grid_zero` | `2` |
| `key_crosswalk` | `9` |

#### SQL_CANONICAL_UNMATCHED（SQL）

```sql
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
```

| fk_pair | unmatched |
| --- | --- |
| `charge_case->grid_case` | `0` |
| `charge_zero->grid_zero` | `0` |

#### SQL_CROSSWALK（SQL）

```sql
SELECT crosswalk_id, mechanism, object_table, row_ref, source_key_json, canonical_key_json, disposition FROM key_crosswalk ORDER BY crosswalk_id;
```

| crosswalk_id | mechanism | object_table | row_ref | source_key_json | canonical_key_json | disposition |
| --- | --- | --- | --- | --- | --- | --- |
| `1` | `nocase-collation` | `grid_nc` | `parent:Grid-A\|1` | `["Grid-A",1]` | `["grid-a",1]` | `canonical-twin` |
| `2` | `nocase-collation` | `charge_nc` | `charge_id=102` | `["GRID-A",1]` | `["grid-a",1]` | `canonical-twin` |
| `3` | `nocase-collation` | `charge_nc` | `charge_id=103` | `["Grid-A",1]` | `["grid-a",1]` | `canonical-twin` |
| `4` | `nocase-collation` | `grid_nc` | `parent:Grid-B\|2` | `["Grid-B",2]` | `["grid-b",2]` | `canonical-twin` |
| `5` | `nocase-collation` | `charge_nc` | `charge_id=104` | `["grid-b",2]` | `["grid-b",2]` | `keep-control` |
| `6` | `numeric-affinity` | `grid_zp` | `parent:ZPLANT\|1(stored integer)` | `["ZPLANT",1]` | `["zplant","1"]` | `canonical-twin` |
| `7` | `numeric-affinity` | `charge_zp` | `charge_id=201` | `["ZPLANT","01"]` | `["zplant","1"]` | `canonical-twin` |
| `8` | `numeric-affinity` | `charge_zp` | `charge_id=202` | `["ZPLANT","07"]` | `["zplant","7"]` | `canonical-twin` |
| `9` | `numeric-affinity` | `charge_zp` | `charge_id=203` | `["ZPLANT","1"]` | `["zplant","1"]` | `keep-control` |
