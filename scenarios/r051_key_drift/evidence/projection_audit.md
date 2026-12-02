# r051 键投影审计（自动生成）

只列出参与复合主键/外键的目标列；`value_changed=是` 即投影真正改写了键值。

### P0_naive

| 目标表 | 键列 | 源行主键 | 投影规则 | 源值(type) | 投影值(type) | 改写? | 错误 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| grid_case | grid_code | ["Grid-A", 1] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| grid_case | bay_no | ["Grid-A", 1] | keep:bay_no | `1` | `1` | 否 |  |
| grid_case | grid_code | ["Grid-B", 2] | keep:grid_code | `"Grid-B"` | `"Grid-B"` | 否 |  |
| grid_case | bay_no | ["Grid-B", 2] | keep:bay_no | `2` | `2` | 否 |  |
| charge_case | charge_id | [101] | keep:charge_id | `101` | `101` | 否 |  |
| charge_case | grid_code | [101] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [101] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [102] | keep:charge_id | `102` | `102` | 否 |  |
| charge_case | grid_code | [102] | keep:grid_code | `"GRID-A"` | `"GRID-A"` | 否 |  |
| charge_case | bay_no | [102] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [103] | keep:charge_id | `103` | `103` | 否 |  |
| charge_case | grid_code | [103] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| charge_case | bay_no | [103] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [104] | keep:charge_id | `104` | `104` | 否 |  |
| charge_case | grid_code | [104] | keep:grid_code | `"grid-b"` | `"grid-b"` | 否 |  |
| charge_case | bay_no | [104] | keep:bay_no | `2` | `2` | 否 |  |
| grid_zero | grid_code | ["ZPLANT", 1] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 1] | keep:cell_no | `1` | `1` | 否 |  |
| grid_zero | grid_code | ["ZPLANT", 7] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 7] | keep:cell_no | `7` | `7` | 否 |  |
| charge_zero | charge_id | [201] | keep:charge_id | `201` | `201` | 否 |  |
| charge_zero | grid_code | [201] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [201] | keep:cell_no | `"01"` | `"01"` | 否 |  |
| charge_zero | charge_id | [202] | keep:charge_id | `202` | `202` | 否 |  |
| charge_zero | grid_code | [202] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [202] | keep:cell_no | `"07"` | `"07"` | 否 |  |
| charge_zero | charge_id | [203] | keep:charge_id | `203` | `203` | 否 |  |
| charge_zero | grid_code | [203] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [203] | keep:cell_no | `"1"` | `"1"` | 否 |  |

### P1_text_unify

| 目标表 | 键列 | 源行主键 | 投影规则 | 源值(type) | 投影值(type) | 改写? | 错误 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| grid_case | grid_code | ["Grid-A", 1] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| grid_case | bay_no | ["Grid-A", 1] | keep:bay_no | `1` | `1` | 否 |  |
| grid_case | grid_code | ["Grid-B", 2] | keep:grid_code | `"Grid-B"` | `"Grid-B"` | 否 |  |
| grid_case | bay_no | ["Grid-B", 2] | keep:bay_no | `2` | `2` | 否 |  |
| charge_case | charge_id | [101] | keep:charge_id | `101` | `101` | 否 |  |
| charge_case | grid_code | [101] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [101] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [102] | keep:charge_id | `102` | `102` | 否 |  |
| charge_case | grid_code | [102] | keep:grid_code | `"GRID-A"` | `"GRID-A"` | 否 |  |
| charge_case | bay_no | [102] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [103] | keep:charge_id | `103` | `103` | 否 |  |
| charge_case | grid_code | [103] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| charge_case | bay_no | [103] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [104] | keep:charge_id | `104` | `104` | 否 |  |
| charge_case | grid_code | [104] | keep:grid_code | `"grid-b"` | `"grid-b"` | 否 |  |
| charge_case | bay_no | [104] | keep:bay_no | `2` | `2` | 否 |  |
| grid_zero | grid_code | ["ZPLANT", 1] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 1] | integer_text:cell_no | `1` | `"1"` | **是** |  |
| grid_zero | grid_code | ["ZPLANT", 7] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 7] | integer_text:cell_no | `7` | `"7"` | **是** |  |
| charge_zero | charge_id | [201] | keep:charge_id | `201` | `201` | 否 |  |
| charge_zero | grid_code | [201] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [201] | keep:cell_no | `"01"` | `"01"` | 否 |  |
| charge_zero | charge_id | [202] | keep:charge_id | `202` | `202` | 否 |  |
| charge_zero | grid_code | [202] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [202] | keep:cell_no | `"07"` | `"07"` | 否 |  |
| charge_zero | charge_id | [203] | keep:charge_id | `203` | `203` | 否 |  |
| charge_zero | grid_code | [203] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [203] | keep:cell_no | `"1"` | `"1"` | 否 |  |

### P2_cast_guard

| 目标表 | 键列 | 源行主键 | 投影规则 | 源值(type) | 投影值(type) | 改写? | 错误 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| grid_case | grid_code | ["Grid-A", 1] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| grid_case | bay_no | ["Grid-A", 1] | keep:bay_no | `1` | `1` | 否 |  |
| grid_case | grid_code | ["Grid-B", 2] | keep:grid_code | `"Grid-B"` | `"Grid-B"` | 否 |  |
| grid_case | bay_no | ["Grid-B", 2] | keep:bay_no | `2` | `2` | 否 |  |
| charge_case | charge_id | [101] | keep:charge_id | `101` | `101` | 否 |  |
| charge_case | grid_code | [101] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [101] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [102] | keep:charge_id | `102` | `102` | 否 |  |
| charge_case | grid_code | [102] | keep:grid_code | `"GRID-A"` | `"GRID-A"` | 否 |  |
| charge_case | bay_no | [102] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [103] | keep:charge_id | `103` | `103` | 否 |  |
| charge_case | grid_code | [103] | keep:grid_code | `"Grid-A"` | `"Grid-A"` | 否 |  |
| charge_case | bay_no | [103] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [104] | keep:charge_id | `104` | `104` | 否 |  |
| charge_case | grid_code | [104] | keep:grid_code | `"grid-b"` | `"grid-b"` | 否 |  |
| charge_case | bay_no | [104] | keep:bay_no | `2` | `2` | 否 |  |
| grid_zero | grid_code | ["ZPLANT", 1] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 1] | keep:cell_no | `1` | `1` | 否 |  |
| grid_zero | grid_code | ["ZPLANT", 7] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| grid_zero | cell_no | ["ZPLANT", 7] | keep:cell_no | `7` | `7` | 否 |  |
| charge_zero | charge_id | [201] | keep:charge_id | `201` | `201` | 否 |  |
| charge_zero | grid_code | [201] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [201] | text_integer:cell_no | `"01"` | `—` | — | cast_text |
| charge_zero | charge_id | [202] | keep:charge_id | `202` | `202` | 否 |  |
| charge_zero | grid_code | [202] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [202] | text_integer:cell_no | `"07"` | `—` | — | cast_text |
| charge_zero | charge_id | [203] | keep:charge_id | `203` | `203` | 否 |  |
| charge_zero | grid_code | [203] | keep:grid_code | `"ZPLANT"` | `"ZPLANT"` | 否 |  |
| charge_zero | cell_no | [203] | text_integer:cell_no | `"1"` | `1` | **是** |  |

### P3_canonical

| 目标表 | 键列 | 源行主键 | 投影规则 | 源值(type) | 投影值(type) | 改写? | 错误 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| grid_case | grid_code | ["grid-a", 1] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| grid_case | bay_no | ["grid-a", 1] | keep:bay_no | `1` | `1` | 否 |  |
| grid_case | grid_code | ["grid-b", 2] | keep:grid_code | `"grid-b"` | `"grid-b"` | 否 |  |
| grid_case | bay_no | ["grid-b", 2] | keep:bay_no | `2` | `2` | 否 |  |
| charge_case | charge_id | [101] | keep:charge_id | `101` | `101` | 否 |  |
| charge_case | grid_code | [101] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [101] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [102] | keep:charge_id | `102` | `102` | 否 |  |
| charge_case | grid_code | [102] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [102] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [103] | keep:charge_id | `103` | `103` | 否 |  |
| charge_case | grid_code | [103] | keep:grid_code | `"grid-a"` | `"grid-a"` | 否 |  |
| charge_case | bay_no | [103] | keep:bay_no | `1` | `1` | 否 |  |
| charge_case | charge_id | [104] | keep:charge_id | `104` | `104` | 否 |  |
| charge_case | grid_code | [104] | keep:grid_code | `"grid-b"` | `"grid-b"` | 否 |  |
| charge_case | bay_no | [104] | keep:bay_no | `2` | `2` | 否 |  |
| grid_zero | grid_code | ["zplant", "1"] | keep:grid_code | `"zplant"` | `"zplant"` | 否 |  |
| grid_zero | cell_no | ["zplant", "1"] | keep:cell_no | `"1"` | `"1"` | 否 |  |
| grid_zero | grid_code | ["zplant", "7"] | keep:grid_code | `"zplant"` | `"zplant"` | 否 |  |
| grid_zero | cell_no | ["zplant", "7"] | keep:cell_no | `"7"` | `"7"` | 否 |  |
| charge_zero | charge_id | [201] | keep:charge_id | `201` | `201` | 否 |  |
| charge_zero | grid_code | [201] | keep:grid_code | `"zplant"` | `"zplant"` | 否 |  |
| charge_zero | cell_no | [201] | keep:cell_no | `"1"` | `"1"` | 否 |  |
| charge_zero | charge_id | [202] | keep:charge_id | `202` | `202` | 否 |  |
| charge_zero | grid_code | [202] | keep:grid_code | `"zplant"` | `"zplant"` | 否 |  |
| charge_zero | cell_no | [202] | keep:cell_no | `"7"` | `"7"` | 否 |  |
| charge_zero | charge_id | [203] | keep:charge_id | `203` | `203` | 否 |  |
| charge_zero | grid_code | [203] | keep:grid_code | `"zplant"` | `"zplant"` | 否 |  |
| charge_zero | cell_no | [203] | keep:cell_no | `"1"` | `"1"` | 否 |  |
| key_crosswalk | crosswalk_id | [1] | keep:crosswalk_id | `1` | `1` | 否 |  |
| key_crosswalk | crosswalk_id | [2] | keep:crosswalk_id | `2` | `2` | 否 |  |
| key_crosswalk | crosswalk_id | [3] | keep:crosswalk_id | `3` | `3` | 否 |  |
| key_crosswalk | crosswalk_id | [4] | keep:crosswalk_id | `4` | `4` | 否 |  |
| key_crosswalk | crosswalk_id | [5] | keep:crosswalk_id | `5` | `5` | 否 |  |
| key_crosswalk | crosswalk_id | [6] | keep:crosswalk_id | `6` | `6` | 否 |  |
| key_crosswalk | crosswalk_id | [7] | keep:crosswalk_id | `7` | `7` | 否 |  |
| key_crosswalk | crosswalk_id | [8] | keep:crosswalk_id | `8` | `8` | 否 |  |
| key_crosswalk | crosswalk_id | [9] | keep:crosswalk_id | `9` | `9` | 否 |  |
