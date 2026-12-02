# r051 行级裁定（哪类解释适用于哪些行）

P0 = 朴素忠实计划（keep，零组保持源类型）；P1 = 键统一 TEXT 事故计划。
行级孤行集合由直接 SQL LEFT JOIN 矩阵确定（WITHOUT ROWID 目标的 `PRAGMA foreign_key_check` 不返回行 id）。

| 行 | 组 | 源端同键机制 | P0 | P1 | 裁定类别 |
| --- | --- | --- | --- | --- | --- |
| `charge_nc:101` | case | 父键 NOCASE 排序（collation 语义） | 孤行 | 孤行 | `A-collation` |
| `charge_nc:102` | case | 父键 NOCASE 排序（collation 语义） | 孤行 | 孤行 | `A-collation` |
| `charge_nc:103` | case-control | 逐字一致对照 | 匹配 | 匹配 | `control` |
| `charge_nc:104` | case | 父键 NOCASE 排序（collation 语义） | 孤行 | 孤行 | `A-collation` |
| `charge_zp:201` | zero | 父 INTEGER 亲和 vs 子前导零 TEXT（数值归并语义） | 匹配 | 孤行 | `B-projection` |
| `charge_zp:202` | zero | 父 INTEGER 亲和 vs 子前导零 TEXT（数值归并语义） | 匹配 | 孤行 | `B-projection` |
| `charge_zp:203` | zero-control | 规范文本对照 | 匹配 | 匹配 | `control` |

## 逐行裁定全文

### `charge_nc:101` — `A-collation`

- 源键（子）：`["grid-a", 1]`；源键（父）：`["Grid-A", 1]`
- 现场说明：子为小写，父为规范首大写；源 FK 经父索引 NOCASE 判同键
- 裁定：A 类·比较语义随结构重建改变：源父键索引携带 COLLATE NOCASE，计划契约与 STRICT 目标 DDL 不承载排序序列，目标缺省 BINARY 判异；投影为 keep，源/目标键字节完全一致（见 projection_audit），排除投影改值
- 适用计划：P0_naive, P1_text_unify

### `charge_nc:102` — `A-collation`

- 源键（子）：`["GRID-A", 1]`；源键（父）：`["Grid-A", 1]`
- 现场说明：子为全大写；同上
- 裁定：A 类·比较语义随结构重建改变：源父键索引携带 COLLATE NOCASE，计划契约与 STRICT 目标 DDL 不承载排序序列，目标缺省 BINARY 判异；投影为 keep，源/目标键字节完全一致（见 projection_audit），排除投影改值
- 适用计划：P0_naive, P1_text_unify

### `charge_nc:103` — `control`

- 源键（子）：`["Grid-A", 1]`；源键（父）：`["Grid-A", 1]`
- 现场说明：大小写完全一致，BINARY 也匹配；任何计划都不应报孤行
- 裁定：对照行：键值逐字节相同，A/B 两类机制都不适用
- 适用计划：无（对照行）

### `charge_nc:104` — `A-collation`

- 源键（子）：`["grid-b", 2]`；源键（父）：`["Grid-B", 2]`
- 现场说明：第二炉格的小写引用
- 裁定：A 类·比较语义随结构重建改变：源父键索引携带 COLLATE NOCASE，计划契约与 STRICT 目标 DDL 不承载排序序列，目标缺省 BINARY 判异；投影为 keep，源/目标键字节完全一致（见 projection_audit），排除投影改值
- 适用计划：P0_naive, P1_text_unify

### `charge_zp:201` — `B-projection`

- 源键（子）：`["ZPLANT", "01"]`；源键（父）：`["ZPLANT", 1]`
- 现场说明：子键含前导零文本 '01'，父键存储整数 1；源 FK 沿父键亲和归并判同
- 裁定：B 类·投影改写触发：P1 用 integer_text 把父键 cell_no 整数 1/7 改写为 规范文本 '1'/'7'，子键 keep 保留 '01'/'07'；两侧统一为 STRICT TEXT/BINARY 后，源端赖以同键的跨亲和数值归并不再触发，遂成孤行。P0 保持父 INTEGER/子 ANY-TEXT 的类型语义即通过，证明数据与源检查无误，差异由投影+类型口径选择引入；P2 证明现有 text_integer 规则拒绝非规范前导零写法
- 适用计划：P1_text_unify

### `charge_zp:202` — `B-projection`

- 源键（子）：`["ZPLANT", "07"]`；源键（父）：`["ZPLANT", 7]`
- 现场说明：子键 '07'，父键整数 7
- 裁定：B 类·投影改写触发：P1 用 integer_text 把父键 cell_no 整数 1/7 改写为 规范文本 '1'/'7'，子键 keep 保留 '01'/'07'；两侧统一为 STRICT TEXT/BINARY 后，源端赖以同键的跨亲和数值归并不再触发，遂成孤行。P0 保持父 INTEGER/子 ANY-TEXT 的类型语义即通过，证明数据与源检查无误，差异由投影+类型口径选择引入；P2 证明现有 text_integer 规则拒绝非规范前导零写法
- 适用计划：P1_text_unify

### `charge_zp:203` — `control`

- 源键（子）：`["ZPLANT", "1"]`；源键（父）：`["ZPLANT", 1]`
- 现场说明：无前导零规范写法；P0 亲和与 P1 BINARY 下都匹配
- 裁定：对照行：规范十进制写法，亲和归并与 BINARY 比较都判同
- 适用计划：无（对照行）

机器可读版本：`evidence/row_verdicts.json`；SQL 逐行数值：`evidence/sql_evidence.md`；投影前后值：`evidence/projection_audit.md`。
