# r051 诊断报告：复合键大小写 / 前导零导致的“迁移后孤行”

> 场景包：`scenarios/r051_key_drift/` ｜ 复跑：`bash scenarios/r051_key_drift/run.sh`（41 项断言全过，退出 0）
> 运行环境：Python 3.11.2、SQLite 3.40.1（`sqlite3.sqlite_version`）、标准库实现，未改动 `tenontrace/` 核心代码。
> 最近一次运行的固定身份：源 D1 `11f0d23a…da991`、规范源 D2 `3667e1c6…b8d37`、新方案封存 D3 `c23c493d…b2d8606`（两次独立 P3 演练候选字节相同）。

## 一、结论（先回答三个问题）

1. **源端确实把这些值视为同键——但两条行组依赖的是两种不同的 SQLite 比较语义，不是数据“本来就相等”：**
   - 大小写行（子 `grid-a`/`GRID-A` ↔ 父 `Grid-A`）：源父键索引显式携带 `COLLATE NOCASE`，外键匹配沿用父键排序序列，故判同。直接 SQL 中显式 `BINARY` 谓词 `'Grid-A'='grid-a'` = **0**，`COLLATE NOCASE` = **1**；源库 `PRAGMA foreign_key_check` 为空。
   - 前导零行（子 `cell_no='01'/'07'` ↔ 父 `cell_no=1/7` 整数存储）：源父键列为 `INTEGER` 亲和，外键键比较按父键亲和做数值归并，`'01'` 与整数 `1` 判同；但 `'01' = '1' COLLATE BINARY` = **0**，`CAST('01' AS INTEGER)` = 1。源库 `PRAGMA foreign_key_check` 同样为空。
   - 工作台在**登记源快照时**就会跑 `PRAGMA integrity_check` + `PRAGMA foreign_key_check`（`tenontrace/cartridges.py:11-14` → `tenontrace/integrity.py:4-11`）。D1 能登记成功（`register.*` 断言通过），本身就是“源端无孤行”的平台级事实；下面的 SQL 矩阵进一步解释了它为什么无异常。

2. **目标侧孤行由两类机制分别造成，行级归属明确（见第四节表）：**
   - **A 类·比较语义随换结构改变**——大小写行 101/102/104：计划列契约没有 collation 槽位（`tenontrace/blueprints.py:17-20` 只接受 `name/kind/from/required`），目标 DDL 一律发 `列名 类型 [NOT NULL]` + `PRIMARY KEY`，且表尾固定 `STRICT, WITHOUT ROWID`、**从不输出 `COLLATE`**（`tenontrace/ddl.py:8-17`）。于是源父键的 `NOCASE` 在重建时丢失，目标全部按默认 BINARY 比较。投影是 `keep`，审计证明这些键值源/目标逐字节相同（`evidence/projection_audit.md` P0 段“改写? 否”），所以**不是投影改值**。P0/P1 演练均在 `integrity` 阶段被 `foreign_key` 阻塞，凭证 findings 为 `charge_case×3`；直接 SQL 矩阵在 P0 复制品上定位到正是 101/102/104 父键为 NULL。反证库 `replica_nocase_fix.sqlite` 仅给目标父键加回 `COLLATE NOCASE`、投影不动，`foreign_key_check` 立即为空、4 行全匹配。
   - **B 类·某项投影真的改掉了值**——前导零行 201/202（在 P1“键统一 TEXT”草案下）：P1 把父键 `grid_zero.cell_no` 从源整数经 `integer_text` 投影成规范文本 `'1'/'7'`（审计 P1 段明确标记 `1 → "1"`、`7 → "7"`，`value_changed=是`），子键 `keep` 保留 `'01'/'07'`；两侧变成 STRICT TEXT/BINARY 后，源端赖以同键的跨亲和数值归并不再触发，`'01'` 与 `'1'` 成孤。**单变量对照**：P0 保持父 `INTEGER`（keep）、子 `ANY`（keep 原文 `'01'`），同一批行在 HTTP 演练与同构复制品中全部匹配（P0 findings 只有大小写 3 行；SQL 孤儿 id 集合 `p0_zero=[]`）。另外 P2 探针证明现有 `text_integer` 的规范十进制正则 `0|-?[1-9][0-9]{0,18}`（`tenontrace/projection.py:12,34-37`）**直接拒绝 `'01'/'07'`**，首行 201 在 `copy` 阶段以 `cast_text` 阻塞，凭证 details 带列名 `cell_no` 与源行键。
   - 两类在 G2 上是**耦合因果**而非互斥：投影改写（B）是触发点，结构把键统一成 TEXT/BINARY 使旧比较前提消失（A 面）。判别时用 P0 vs P1 的单变量对照把两者拆开；对 G1 则是纯 A（投影零改写）。

3. **既有封存与新方案的处置（第五节、第六节）：**
   - 事故计划 P0/P1/P2 的演练凭证都是 `blocked` 且 `candidate=null`，按 `tenontrace/imprints.py:9-11` **只有 passed 可封存**；实测对 P0 调封存返回 400 `seal_blocked`。因此这条事故路径在工作台里**不会产生可交接封存件、也不能进通道**——正确动作是拦截在凭证层，而不是放行后再处理。
   - 对现实中**已经存在的旧封存/旧切换镜像**（外部工具或更早流程产出）：封存字节与证书不可变、通道事件只追加，**不得就地改写或覆盖重封**；按本报告方法逐行定类后，A 类保留其排序前提并在新方案中继承排序或规范化键，B 类把旧封存作为错误投影证据标记 superseded，用修正计划产出**新通过凭证 → 新封存编号 → 通道切换**，需要时 `rollback` 原子恢复前驱（本次 P3 已实测 gen0→1 切换、过期代数/错误前驱 409、gen1→2 回退且回退镜像 SHA-256 等于 D2）。
   - 今日契约内即可落地的新方案是**规范化孪生源 D2 + 键对照表 + 全 keep 计划 P3**：已端到端跑通（通过凭证 5 表行数 2/4/2/3/9、两次演练内容指纹全 `equal` 且候选字节相同、封存 #1、通道履历完整）。产品侧根治建议是给计划契约增加键级 `collation` 与规范化投影规则，并把“源键排序/亲和未被目标继承”列入影响报告告警（第六节）。

## 二、最小现场（能走现有入口的构造）

源库 D1 共 4 表 11 行，全部小写 ASCII 标识符、显式非空主键、复合主键/复合外键、普通索引；
由 `scenarios/r051_key_drift/scene.py` 用工作台同款 `tenontrace.engine.image_connection()` 建库并 `serialize()`，
文件头满足入口校验（`SQLite format 3`、字节 18-20 为 `\x01\x01` 回滚日志格式、28 KiB ≪ 8 MiB）。

| 表 | 角色 | 键结构与关键声明 | 行 |
| --- | --- | --- | --- |
| `grid_nc` | 炉格父表·G1 | 复合 PK `(grid_code TEXT COLLATE NOCASE, bay_no INTEGER)` `WITHOUT ROWID` | 父 `('Grid-A',1)`、`('Grid-B',2)` |
| `charge_nc` | 装炉子表·G1 | PK `charge_id`；FK `(grid_code,bay_no)→grid_nc`；普通索引；子列 `grid_code TEXT`（BINARY） | 101 `grid-a`、102 `GRID-A`、103 `Grid-A`（逐字对照）、104 `grid-b` |
| `grid_zp` | 炉格父表·G2 | 复合 PK `(grid_code TEXT, cell_no INTEGER)` `WITHOUT ROWID`（父位号是整数亲和） | 父 `('ZPLANT',1)`、`('ZPLANT',7)` |
| `charge_zp` | 装炉子表·G2 | PK `charge_id`；FK `(grid_code,cell_no)→grid_zp`；子列 `cell_no TEXT`（保留零前缀） | 201 `'01'`、202 `'07'`、203 `'1'`（规范对照） |

规范化孪生源 D2 另含同构 4 表（键全部规范为小写/去零 TEXT）+ `key_crosswalk` 9 行，
逐行记录 `mechanism / object_table / row_ref / source_key_json / canonical_key_json / disposition`
（见 `evidence/sql_evidence.md` 第 6 节对照表）。

入口走法与 `examples/walkthrough.py` 完全同构：`make_server("127.0.0.1", 0, Store(Control(<临时控制库>)))`
起真实 HTTP 服务，urllib 发请求；浏览器/API 手工操作时等价于：

```bash
python3 -m tenontrace            # 默认 127.0.0.1:8736，控制库 .tenon-state/control.sqlite
# 或保留本次控制库：
python3 scenarios/r051_key_drift/run_diagnosis.py --keep-state /tmp/r051-control
python3 -m tenontrace --state /tmp/r051-control/control.sqlite --port 8736
# 然后在界面上传 out/artifacts/source_r051.sqlite，或用 evidence/plans/P*_plan.json 冻计划
```

## 三、第一步证据：源端是否真把它们视为同键

全部数值见 `evidence/sql_evidence.md`（由 `sql_checks.py` 对落盘库执行具名 SQL 生成，
原始结果在 `evidence/sql_evidence.json`）。

**目录事实（工作台登记到的源结构）**：`PRAGMA index_xinfo(sqlite_autoindex_grid_nc_1)` 的
collation 列对 `grid_code` 报告 `NOCASE`（`evidence/catalog_d1.json` 中也有同一份事实，
说明目录层已经看见排序序列，只是计划/DDL 层没有消费它）；`grid_zp` 自动索引两列均 `BINARY`，
但 `grid_zp.cell_no` 的声明类型是 `INTEGER`（亲和在 `pragma_table_xinfo` 的 type 列）。

**语义原语（SQL_PRIMITIVES 实测行）**：

| `'Grid-A'='grid-a' BINARY` | `... NOCASE` | `'Grid-A'='GRID-A' NOCASE` | `'01'='1' BINARY` | `CAST('01' AS INTEGER)` | `1=CAST('01' AS INTEGER)` |
| --- | --- | --- | --- | --- | --- |
| 0 | 1 | 1 | 0 | 1 | 1 |

**G1 源端逐行矩阵（`SQL_CASE_MATRIX_SOURCE`）**：101/102/104 的 `eq_explicit_binary=0`，
但 `eq_column_default_collation=1`、`eq_nocase=1`，hex 对照直观可见字节不同
（父 `477269642D41`=`Grid-A` vs 子 `677269642D61`=`grid-a`、`475249442D41`=`GRID-A`）；
103 三者全 1。源库 `PRAGMA foreign_key_check` 结果集为空表。

**G2 源端逐行矩阵（`SQL_ZERO_MATRIX_SOURCE`）**：201 父 `cell_no=1 typeof=integer hex=31`、
子 `'01' typeof=text hex=3031`，`eq_column_affinity=1`、`eq_numeric_coercion=1`、
而 `eq_text_binary`（把父整数压成 TEXT 后 BINARY 比）= **0**；202 同理（`37` vs `3037`）；
203（`'1'` vs 整数 1）三个谓词全 1。源库 FK 检查为空。

机制说明（与 SQLite 3.40 行为一致，本包探针 `probe*` 阶段已穷举验证）：外键校验用父表唯一索引
做键查找，比较沿用**父键索引列的排序序列**与键比较亲和；因此父键 `NOCASE` 让大小写变体匹配，
父键 `INTEGER` 亲和让子侧规范数值文本（含可被数值解析的 `'01'`）归并到整数键。
注意两个容易误判的点：① 裸 `SELECT 1='1'` 为 0，亲和只在列/索引键比较路径上起作用；
② 本工作台目标全部是 `WITHOUT ROWID`，`PRAGMA foreign_key_check` 对其子违例返回的
`rowid` 为 NULL（凭证 findings 只有表名/父表/FK 槽位），**行级归属必须靠 LEFT JOIN 矩阵**——
本包的 SQL 证据正是这样补齐的。

## 四、判别方法与行级裁定（哪类解释适用于哪些行）

判别流水线（脚本已自动化为断言）：

1. **登记即源检**：上传 D1，工作台 `inspect_image` 跑完整性+FK 检查；重复上传返回同一登记（幂等断言）。
2. **冻结计划**：P0/P1/P2 绑定 D1，P3 绑定 D2；服务端冻结后的计划 `from.cast` 被规范化补全。
3. **演练拿凭证**：阻塞凭证保存 `error.stage/code/details.findings`，不保存 candidate 字节；
   通过凭证绑定候选 SHA-256 与五表指纹。
4. **投影审计**：用 `tenontrace.projection.projected` 对每个键列逐行重放，记录源值→投影值与
   `value_changed`（`evidence/projection_audit.md`）。
5. **同构目标复制品 + 直接 SQL**：用 `tenontrace.ddl.create_table` + `copy_rows.copy_table`
   按冻结计划重建 P0/P1 目标落盘，跑 `PRAGMA foreign_key_check` 与 LEFT JOIN 矩阵；
   复制品 findings 计数与 HTTP 凭证逐表一致（断言 `replica.P0/P1_fk_counts_match_receipt`）。
6. **单变量对照定因**：P0（不改写键值/保持类型语义）vs P1（统一 TEXT + 父键 cast）。

裁定总表（完整版含全文理由：`evidence/ROW_VERDICTS.md` / `row_verdicts.json`）：

| 行 | 组 | 源端同键依据 | P0 朴素忠实 | P1 统一 TEXT | 类别 | 解释适用范围 |
| --- | --- | --- | --- | --- | --- | --- |
| `charge_nc:101`（子 `grid-a`） | 大小写 | 父键 NOCASE | **孤行**（SQL 孤儿 id） | 孤行 | **A-collation** | 所有“匹配依赖源键非 BINARY 排序”的行；投影 keep 零改写，换结构丢 collation 即触发；P0/P1 均复现，NOCASE 反证库可修复 |
| `charge_nc:102`（子 `GRID-A`） | 大小写 | 父键 NOCASE | 孤行 | 孤行 | **A-collation** | 同上（全大写变体） |
| `charge_nc:104`（子 `grid-b`） | 大小写 | 父键 NOCASE | 孤行 | 孤行 | **A-collation** | 同上（第二父键 `Grid-B`） |
| `charge_nc:103`（`Grid-A` 逐字） | 对照 | 字节相同 | 匹配 | 匹配 | control | 任何排序/投影口径下都不是问题；用于证明检查与矩阵本身有效 |
| `charge_zp:201`（子 `'01'`） | 前导零 | 父 INTEGER 亲和数值归并 | **匹配** | **孤行** | **B-projection（耦合语义前提消失）** | 仅在 P1 这类把父键 `integer_text` 改写成 `'1'`、两侧压成 TEXT/BINARY 的计划下成孤；P0 类型保持即通过；若误走 `text_integer` 收 `'01'` 则 P2 在 copy 阶段直接 `cast_text` 拦截 |
| `charge_zp:202`（子 `'07'`） | 前导零 | 同上（父 7） | 匹配 | 孤行 | **B-projection（同上）** | 同 201 |
| `charge_zp:203`（子 `'1'`） | 对照 | 规范十进制 | 匹配 | 匹配 | control | 规范写法不受语义切换影响 |

一句话给现场分诊：**大小写变体行查“源键索引的 collation 有没有被目标继承”（A）；零前缀行查“键列有没有被 cast/literal/错列投影改写、两侧类型口径是否被统一”（B），并用保持原类型的对照计划验证。**
本现场 7 个代表行中，3 行纯 A、2 行 B（带 A 面条件）、2 行对照。

## 五、既有封存（sealed artifacts）怎么处理

TenonTrace 的“封存”是把**选定的 passed 凭证**固化为不可变 imprint（字节摘要 + 证书 + 幂等编号，
`tenontrace/imprints.py`），通道指针只在代数与来源前置条件满足时原子切换、回退只追加事件
（`tenontrace/lanes.py:37-67`）。据此分三种对象处置：

1. **源快照封存（cartridge，D1 这类）**：它是事故事实的冻结，按字节 SHA-256 去重保存。
   诊断结论再不利也**不得回改 D1 字节或重新登记同名摘要**；修复产物以**新摘要 D2** 登记，
   并用 `key_crosswalk` 建立 D1→D2 的行级血缘。本次通道演练也证明回退镜像与 D2 摘要一致、
   历史保留 `activate`+`rollback` 两条事件。
2. **本次事故演练的“封存”**：P0/P1/P2 全部 blocked，平台拒绝封存（实测 400 `seal_blocked`），
   也无法作为 `imprint` 进通道。处置就是把 `evidence/receipts/` 三份阻塞凭证作为放行评审材料：
   它们已绑定计划编号、阶段、错误码与 findings，足以支撑“该方案不得放行”的结论。
3. **组织里已存在的旧封存库 / 旧切换镜像**（可能由外部迁移工具或更早流程产生、当年检查通过）：
   - **不就地修改、不覆盖重封、不删除历史**；旧 imprint 与通道事件保持只读证据链。
   - 对旧封存件重跑本包的 SQL 矩阵与投影审计（把旧库当作 `out/artifacts/*.sqlite` 同法分析），
     逐行标 A/B：
     - 若旧目标 DDL **保留了 NOCASE 等排序**或外部运行连接注册了等价排序，旧件在其自有的比较语义
       内仍然自洽——可继续作为历史交接/回退点，但应在交接说明中写明“键相等依赖某 collation/亲和”，
       新方案要么继承该语义（路线二），要么先规范化（路线一），不能用裸 BINARY 新库直接替换。
     - 若旧件的键值确实被投影改写且与源业务键口径不一致（B 类），将旧封存标记为 `superseded`
       （在台账/通道说明中，而非改库），用修正计划产出新 passed 凭证 → 新 imprint 编号 →
       `POST /api/lanes/{name}/activate`（带当前 generation 与新 imprint；来源不匹配返回 409
       `wrong_predecessor`、代数过期返回 409 `stale_generation`，本次均实测）；如需撤回用
       `rollback`（代数 +1、原子恢复上一指针），履历同时保留切换与回退。本包 P3 已把这套
       0→1→2 流程连同 409 分支全部跑通并落盘 `evidence/lane_history.json`。

## 六、新方案（怎么修、怎么放行）

### 路线一（推荐立即采用）：显式键规范化孪生源 + 对照表，完全在现有入口内

已由 P3 + D2 端到端验证，不需要改产品：

1. 在源快照之外增加一个**可审计的键规范化前置步骤**（本包 `scene.py:build_canonical_source`
   就是该步骤的最小实现）：按源端真实同键口径折叠——`NOCASE` 组统一为规范小写（或业务指定的
   规范拼写）；数值亲和/零前缀组统一为规范十进制文本（去前导零）或统一为整数键；父子两侧用
   **同一函数**处理。
2. 产出 `key_crosswalk`（旧键 JSON、新键 JSON、机制、行定位、处置）随孪生源一起成为新快照 D2；
   在工作台 `POST /api/cartridges` 登记 D2（新摘要、新目录）。
3. 对 D2 冻结全 `keep` 计划 P3（本包 `evidence/plans/P3_canonical_plan.json` 可直接作模板），
   演练应 passed（本次五表 2/4/2/3/9 行、指纹齐全）；可再跑一次同计划演练用
   `/api/rehearsals/compare` 证明内容稳定（本次五表全 `equal`、`same_bytes=true`）。
4. 封存 → 开通/选择通道 → activate 切换 → 按窗口需要 rollback；所有身份与代数证据落盘。
5. 业务确认点：大小写折叠与去零会把“源语义上本就同键”的编码合并，这正是忠实迁移；
   但若业务上存在**仅靠显示习惯区分、源 FK 却因某种巧合通过**的键，应在 crosswalk 评审中单独标记，
   不能静默合并。

### 路线二（产品侧根治，建议排期）：让计划契约承载比较语义

目录层已经能读到索引 collation（`catalog_constraints.py:8-13` 的 `pragma_index_xinfo`
返回 `collation`，D1 目录 JSON 已含 `NOCASE`），缺口在计划/DDL：

- 目标列或键定义增加可选 `collation`（白名单至少 `BINARY/NOCASE/RTRIM`），
  `ddl.create_table` 在键列（及 FK 列）输出 `COLLATE ...`；`shapes/blueprints` 校验白名单，
  `target_keys.check_target_graph` 校验 FK 两侧排序兼容。本包 `replica_nocase_fix.sqlite`
  已用直接 SQL 证明：同样的 keep 值、仅恢复父键 `COLLATE NOCASE`，G1 全部行 FK 干净。
- 投影规则增加键规范化能力（如 `text_canonical`：大小写折叠 + 去前导零的明确规则与报错），
  或在影响报告 `impact.py` 中新增“键语义漂移”告警：源父键索引 collation ≠ 目标默认 BINARY、
  源/目标键列亲和不一致、键列投影含 cast/literal 时，在冻结前提示并要求选择处置。
- 不建议把“自定义 collation（如去零排序）”塞进快照契约：SQLite 自定义排序由连接注册、
  不随文件持久化，工作台 `image_connection` 未注册时源检/目录查询可能直接报
  `no such collation sequence`；零前缀更适合在投影/清洗层做值规范化（路线一）。

### 本次现场的放行结论

- D1 + P0/P1/P2：**不放行**（阻塞凭证即证据；P2 还证明内置 cast 不能消化 `'01'`）。
- D2 + P3：**可放行**：通过凭证 #4（rehearsal id 4）→ imprint #1
  `c23c493d…b2d8606`，下载镜像 `out/artifacts/imprint_canonical.sqlite` 与凭证摘要一致、
  `PRAGMA foreign_key_check` 为空、两条复合 FK 未匹配计数均 0；通道 `r051_furnace_key`
  已演示切换到 D3（gen1）并回退到 D2（gen2，镜像摘要核对一致）。
- 若评审选择路线二的 NOCASE 继承，则 G1 行无需孪生库即可迁移（反证库已验证）；
  G2 仍需规范化投影或清洗，因为内置排序没有“去前导零”语义。

## 七、复跑与证据索引

```bash
cd /workspace
python3 -m compileall -q tenontrace examples scenarios/r051_key_drift   # 编译检查
bash scenarios/r051_key_drift/run.sh                                     # 一键复跑（41 断言）
python3 scenarios/r051_key_drift/scene.py                               # 仅重建两份快照
```

- 运行报告（逐项断言）：`scenarios/r051_key_drift/evidence/run_report.md`
- 总摘要（编号/摘要/findings/孤儿 id）：`evidence/summary.json`
- 直接 SQL 对照：`evidence/sql_evidence.md`（+ `sql_evidence.json`）与 `direct_sql_checks.sql`
- 投影改写审计：`evidence/projection_audit.md`（+ `.json`）
- 行级裁定：`evidence/ROW_VERDICTS.md`（+ `row_verdicts.json`）
- 凭证/计划/目录/通道：`evidence/receipts/`、`evidence/plans/`、`evidence/catalog_d1|d2.json`、
  `evidence/imprint_canonical.json`、`evidence/lane_history.json`、`evidence/compare_canonical_runs.json`
- 可直接打开的库：`out/artifacts/` 下 D1/D2 源、登记回读镜像、P0/P1/NOCASE 复制品、D3 封存库、回退镜像

复跑稳定性：源字节由确定性 DDL/DML + `serialize()` 产出，D1/D2 摘要固定；默认使用临时控制库，
记录编号每次从 1 开始；候选字节在两次独立 P3 演练间相同（compare `same_bytes=true`）。
仓库自带的 12 个 `python3 -m examples.walkthrough <flow>` 工作流在本环境全部仍通过，
证明场景包是纯增量、未破坏现有入口。
