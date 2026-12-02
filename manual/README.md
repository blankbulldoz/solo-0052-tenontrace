# SQLite 接入维护手册（榫谱 TenonTrace）

> 面向接手导入的同事。本手册用三个小文件走一遍工作台的**真实接入入口**
> （HTTP `POST /api/cartridges`，与网页上传同一条代码路径），说明每类旧库：
> ① 能否直接接入；② 能否先做**有证据的等价整理**再接入；③ 整理会不会丢失原写入语义。
> 所有结论都可以用本目录里的脚本和纯标准库 `sqlite3` 复查，不依赖 sqlite3 命令行。

## 0. 目录与一分钟复现

```
manual/
├── README.md                  # 本手册
├── build_fixtures.py          # 构造三个样例快照及其整理产物（可重复执行）
├── verify_fixtures.py         # 现场核对：文件头/结构/NULL 键/完整性/指纹/视图比对/触发器语义
├── intake_demo.py             # 启动真实工作台 HTTP 服务，走 /api/cartridges 验证三类结论
└── fixtures/                  # 构造产物（由 build_fixtures.py 生成）
    ├── case1_clean_composite.sqlite        # 案例 1：正常复合键库
    ├── case2_null_key.sqlite               # 案例 2：主键分量允许 NULL 的旧行表（原库）
    ├── case2_null_key_fixed.sqlite         # 案例 2：有证据整理后的库
    ├── case3_views_triggers.sqlite         # 案例 3：含视图与触发器的旧库（原库）
    ├── case3_views_triggers_flat.sqlite    # 案例 3：视图物化、触发器移除后的库
    └── wal_demo.sqlite                     # 附：WAL 文件头快照（演示入口拒绝，不属三个正式样例）
```

```bash
# 在仓库根目录执行；-I 是隔离模式，不加载现场目录里的同名 .py
python3 -I manual/build_fixtures.py     # 重建六个快照
python3 -I manual/verify_fixtures.py all   # 18 项现场核对，全部通过退出码 0
python3 -I manual/intake_demo.py           # 真实 HTTP 入口三类断言，全部通过退出码 0
```

环境要求与工作台一致：Python 3.11+、SQLite 3.37+（本现场实测 Python 3.11.2 / SQLite 3.40.1）。

## 1. 接入入口与判定规则（代码事实）

上传原始字节：`POST /api/cartridges`，`Content-Type: application/vnd.sqlite3`。
登记前依次执行 `cartridges.inspect_image → catalog → verify_integrity`，任一不满足即返回
400 且**不留任何来源记录**。规则与对应错误码如下（括号内为实现位置）：

| # | 规则 | 不满足时错误码 | 实现位置 |
| --- | --- | --- | --- |
| 1 | 100 B ≤ 文件 ≤ 8 MiB，魔数 `SQLite format 3\0` | `sqlite_header` | `engine.py:validate_header` |
| 2 | 文件头偏移 18–19 为 `01 01`（回滚日志格式）；`02 02` 是 WAL | `sqlite_journal` | `engine.py:validate_header` |
| 3 | 页尺寸 512–65536 的 2 次幂，文件长度是页尺寸整数倍 | `sqlite_pages` | `engine.py:validate_header` |
| 4 | `sqlite_schema` 只允许 `table`/`index`；视图、触发器直接拒绝 | `schema_object` | `catalog.py:catalog` |
| 5 | 可见表数 1–24，总行数 ≤ 30,000，每表列数 ≤ 32 | `table_budget`/`row_budget`/`column_budget` | `bounds.py`、`catalog*.py` |
| 6 | 表/列名须匹配 `[a-z][a-z0-9_]{0,39}`，且不以 `sqlite_` 开头 | `identifier` | `names.py:name` |
| 7 | 每张表必须有**显式主键**（rowid 不算） | `source_key` | `catalog_columns.py:columns_for` |
| 8 | 主键每一分量的实际行值不得为 NULL | `source_null_key` | `rows.py:check_primary_rows` |
| 9 | 不允许生成列/隐藏列（`pragma_table_xinfo.hidden=1`） | `generated_column` | `catalog_columns.py` |
| 10 | `PRAGMA integrity_check` 为 ok 且 `foreign_key_check` 无违例 | `integrity`/`foreign_key` | `integrity.py` |

支持的来源事实：普通表、显式主键（含复合键）、普通/表达式/部分/唯一索引、外键。
**视图、触发器、虚拟表、生成列、WAL 格式快照不在接入范围**（见 `PROJECT_SPEC.md`、`README.md`）。
另外注意：来源在内存里以 `PRAGMA query_only=ON` 打开（`engine.py:33`），接入过程对来源只读，
任何“整理”都必须在工作台之外先产出一份新快照。

### 两个容易踩的 SQLite 行为（已实测，脚本里可复现）

1. **rowid 表的 `PRIMARY KEY(a,b)` 并不阻止 NULL。** 它只是建了一个唯一索引，
   而 SQLite 的唯一性比较里 NULL 互不相等，所以复合名义主键的分量可以为 NULL，
   甚至可重复插入。工作台规则 8 会在登记时拦下。
   反之 `WITHOUT ROWID` 表的主键列隐式 NOT NULL，插入 NULL 直接报
   `NOT NULL constraint failed`——本手册整理产物统一采用 WITHOUT ROWID。
2. **WAL 与回滚格式写在文件头里。** 偏移 18–19：`01 01` 回滚（入口接受），
   `02 02` WAL（入口 `sqlite_journal` 拒绝）。即使 WAL 已检查点、库已正常关闭，
   只要头部仍是 `02 02` 就会被拒。现场整理命令见第 6 节。

## 2. 案例 1：正常的复合键表 —— 结论：可直接接入

`fixtures/case1_clean_composite.sqlite`（28 KiB，12 行）模拟烧成线/窑位/质检读数：

- `production_line(line_code, site_code, line_name)`，复合主键 `(line_code, site_code)`，WITHOUT ROWID；
- `kiln_chamber(..., inner_temp_c)`，三列复合主键，复合外键引用 `production_line`，
  带普通索引、**表达式索引**（`line_code||':'||site_code`）和**部分索引**（`WHERE inner_temp_c >= 900`）；
- `quality_reading`，四列复合主键，复合外键引用 `kiln_chamber`，含一个 NULL 质检值（非键列，允许）。

**接入结论：直接登记成功，无需整理。** `intake_demo.py` 断言返回 200，目录事实含
3 张表、4 个窑位索引、复合外键；随后用 keep 投影冻结计划并演练，凭证 `status=passed`。

### 等价性证据（指纹可独立复算）

工作台在演练后会重读候选库，对每张表给出 `{rows, content_sha256}`（`fingerprints.py`）。
`verify_fixtures.py fingerprint` 用同一套标量线格式独立复算，两边一致：

| 表 | 行数 | content_sha256（工作台凭证 = 本地复算） |
| --- | --- | --- |
| production_line | 3 | `ee3a73e773bd3dca89159ed61ef77a8a70d4b51cc16706bfb2db680eed1b3abc` |
| kiln_chamber | 4 | `227e6fc2004e3b25c83cab3963cdf07219b7e8cb9237d2f2c74d01074c10db09` |
| quality_reading | 5 | `d1d5e36375eaac663ccff62849f3e0a74ce5d4496b1c179949f2c1d797b7c565` |

指纹算法（与 `wire.py`/`fingerprints.py` 对齐，跨工具可核对）：
逐行把每列编码为 `["null",null]`/`["integer","十进制"]`/`["real",十六进制浮点]`/
`["text",字符串]`/`["blob",base64]`，紧凑 JSON 后取 sha256；把所有行哈希**排序**后再整体 sha256。
排序使指纹与物理存储顺序无关，只认证内容集合。

复查命令：

```bash
python3 -I manual/verify_fixtures.py header manual/fixtures/case1_clean_composite.sqlite
python3 -I manual/verify_fixtures.py schema manual/fixtures/case1_clean_composite.sqlite
python3 -I manual/verify_fixtures.py nullkeys manual/fixtures/case1_clean_composite.sqlite \
    production_line kiln_chamber quality_reading
python3 -I manual/verify_fixtures.py integrity manual/fixtures/case1_clean_composite.sqlite
python3 -I manual/verify_fixtures.py fingerprint manual/fixtures/case1_clean_composite.sqlite kiln_chamber
```

## 3. 案例 2：主键分量为 NULL 的旧行表 —— 结论：原库被拒，可做有证据的等价整理

`fixtures/case2_null_key.sqlite`（16 KiB，4 行）是一张 rowid 旧表
`legacy_batch(line_code, batch_no, grade)`，名义复合主键 `(line_code, batch_no)`，但有两行坏数据：

| rowid | line_code | batch_no | grade |
| --- | --- | --- | --- |
| 1 | l1 | 10 | 甲级 |
| 2 | l1 | **NULL** | 待补批号 |
| 3 | **NULL** | 12 | 待补线号 |
| 4 | l2 | 10 | 乙级 |

**接入结论：入口在规则 8 拒绝，错误码 `source_null_key`，details 指出表名 `legacy_batch`。**
文件头、结构对象、完整性都没问题——阻塞点只在键空值。

### 为什么不能“直接忽略”

目标表统一是 `STRICT, WITHOUT ROWID`（`ddl.py:17`），其主键隐式 NOT NULL；
且工作台的键空值检查在登记阶段就发生，坏行进不了控制库。
必须在工作台之外先整理出一份新快照，并把整理依据留证。

### 有证据的等价整理（脚本已实现，产物 `case2_null_key_fixed.sqlite`）

`build_fixtures.py: build_case2_fixed` 的步骤，可直接套用到现场：

1. **先量化缺陷**（留证）：统计 NULL 键行数、检查补键后是否有重复键。
   本样例 NULL 键 2 行、重复键组 0；
2. **确定补键约定并写入交接说明**：NULL 的 `line_code` 补为哨兵值 `'line_unknown'`，
   NULL 的 `batch_no` 补为 `-1`（哨兵取值必须与业务确认，不能由导入侧发明后不声明）；
3. **建新表**：`legacy_batch_fixed` 用同样两列、显式 `NOT NULL` 主键、`WITHOUT ROWID`，
   按原 rowid 顺序逐行搬迁；附属表 `batch_defect` 同步改为 WITHOUT ROWID；
4. **等价性核对**：非键列 `grade` 的四行内容指纹，整理前后必须相同
   （`verify_fixtures.py all` 已断言，指纹 `71a04e7f…` 两边一致）；
5. 新库重新过 header/nullkeys/integrity，全部通过后再上传。

整理库实测可登记（200），目录显示两张表均为显式非空主键。

> 备选方案：若业务无法接受哨兵值，可新增代理键列（如 `batch_id INTEGER PRIMARY KEY`），
> 原两列降级为普通列。这同样可接入，但属于**模式变更**而非纯补值，
> 需要在计划里显式投影，并在影响报告中说明下游引用方的键变化——证据要求不变。

复查命令：

```bash
# 原库：预期报告 source_null_key，退出码 1
python3 -I manual/verify_fixtures.py nullkeys manual/fixtures/case2_null_key.sqlite legacy_batch
# 整理库：预期无 NULL 键、完整性通过，退出码 0
python3 -I manual/verify_fixtures.py schema   manual/fixtures/case2_null_key_fixed.sqlite
python3 -I manual/verify_fixtures.py nullkeys manual/fixtures/case2_null_key_fixed.sqlite \
    legacy_batch_fixed batch_defect_fixed
python3 -I manual/verify_fixtures.py integrity manual/fixtures/case2_null_key_fixed.sqlite
```

## 4. 案例 3：含视图或触发器的旧库 —— 结论：结构被拒；视图可等价物化，触发器会丢写入语义

`fixtures/case3_views_triggers.sqlite`（16 KiB）含 3 张基表、1 个视图、2 个触发器、1 张审计表：

- 视图 `kiln_run_summary`：按窑次 `LEFT JOIN` 汇总称量点数与总重
  （`count(point_no)`、`coalesce(sum(weight_g),0)`）；
- 触发器 `trg_kiln_run_ai/au`：对 `kiln_run` 的插入/更新向 `run_audit_log` 追加审计行。

**接入结论：入口在规则 4 拒绝，错误码 `schema_object`，details 列出全部未支持对象
（视图名 + 两个触发器名）。** 注意此时基表本身完全合规，阻塞点仅是 schema 里存在 view/trigger。

### 4.1 视图：可以等价物化，但要守住“读取合同”

视图不是数据，是一段存储的 SELECT。把它物化为普通表（`case3_views_triggers_flat.sqlite`
中的 `kiln_run_summary_flat`）在**冻结时点**可以做到完全等价，但物化表不会随基表自动刷新。
要保证读取合同，按下面四条执行并留证：

1. **固定合同文本**：以视图在 `sqlite_schema.sql` 里的 SELECT 为准，明确列名、列序、
   聚合口径（含 `coalesce` 这类 NULL 处理）和排序预期；
2. **冻结时点抽取**：在同一只读事务里从旧库视图取全量行，写入新库普通表，
   给物化表显式非空主键（本样例以 `run_id` 为主键，WITHOUT ROWID）；
3. **双向集合比对**：对“视图结果集”和“物化表”做双向 `EXCEPT`，并比较行数与内容指纹，
   两者必须完全相等。本样例比对结果：3 行，指纹均为
   `14f024caa332cb63cfa1732c572ebae431b142663c8ec247f9afc37cf9304044`，双向差集为空；
4. **声明保鲜边界**：物化表只代表抽取瞬间。快照本身是冻结制品，接入后基表不再变化，
   因此读取合同成立；若未来在候选库上恢复写入，必须由外部调度重新物化，
   并重新跑第 3 步比对，否则物化表会陈旧——这一条要写进交接说明。

复查命令（跨库双向 EXCEPT + 指纹，全部在内存里完成，不改样例）：

```bash
python3 -I manual/verify_fixtures.py compare-views \
    manual/fixtures/case3_views_triggers.sqlite \
    manual/fixtures/case3_views_triggers_flat.sqlite
```

### 4.2 触发器：物化保存不了写入语义，必须显式判定为“语义丢失、外部重建”

触发器的合同是**写入副作用**，不是查询结果；删掉触发器后，表结构和数据可以原样搬迁，
但“写 `kiln_run` 自动写 `run_audit_log`”这条语义不存在了，也无法用投影表达。
`verify_fixtures.py trigger-semantics` 在旧库副本上实测：

- 插入 1 行 + 更新 1 行温度后，`run_audit_log` 从 3 行变 5 行，新增 2 行由触发器写入
  （事件 `insert`/`update`，记录新旧温度）；
- 整理库（无触发器）执行同样写入，审计表不会有任何变化。

因此案例 3 的完整结论是：

- **读取侧（视图）**：有证据的等价整理可行，合同靠“SELECT 文本 + 双向 EXCEPT + 指纹 + 保鲜声明”保证；
- **写入侧（触发器）**：整理必然失去原写入语义。审计/级联/派生写入需要在接入后的应用层
  或外部任务里重建，并补专门的写入测试；工作台计划只采用显式声明的目标约束，
  不会模拟触发行为（见 `README.md`：旧默认值、触发行为、引用动作需外部另行评估）。
- 审计表 `run_audit_log` 若仍有合规保留价值，应作为普通表一并投影搬迁（保留历史行），
  只是新写入不再自动产生记录，这一点必须在影响报告和交接说明里写明。

```bash
python3 -I manual/verify_fixtures.py trigger-semantics manual/fixtures/case3_views_triggers.sqlite
python3 -I manual/verify_fixtures.py schema manual/fixtures/case3_views_triggers_flat.sqlite
python3 -I manual/verify_fixtures.py integrity manual/fixtures/case3_views_triggers_flat.sqlite
```

## 5. 三类结论速查

| 样例 | 入口结论 | 错误码 | 可否有证据等价整理 | 写入语义是否保留 |
| --- | --- | --- | --- | --- |
| case1 复合键库 | 直接接入（200） | — | 不需要；keep 投影指纹逐表可核 | 目标为只读候选，不涉及旧写入行为 |
| case2 NULL 键旧表 | 拒绝（400） | `source_null_key` | 可以：补哨兵键 + 非空 WITHOUT ROWID 新表，非键列指纹前后一致 | 仅补键不改写规则；代理键方案属模式变更需声明 |
| case3 视图/触发器旧库 | 拒绝（400） | `schema_object` | 视图可物化（双向 EXCEPT+指纹）；基表原样搬迁 | **触发器语义丢失**，审计副作用须外部重建 |
| 附 wal_demo | 拒绝（400） | `sqlite_journal` | 转回滚日志格式后即可重测 | 不涉及 |

## 6. 现场核对命令清单（只用 Python 标准库 sqlite3）

无 sqlite3 CLI 的机器上，下列命令与工作台使用同一套 PRAGMA。
`verify_fixtures.py` 每个子命令都可对任意现场库使用：

```bash
python3 -I manual/verify_fixtures.py header <db>                 # 规则 1–3：魔数/ WAL 头/页尺寸
python3 -I manual/verify_fixtures.py schema <db>                 # 规则 4、7、9：对象类型/显式主键/隐藏列
python3 -I manual/verify_fixtures.py nullkeys <db> <表>...       # 规则 8：逐表主键 NULL 与重复键
python3 -I manual/verify_fixtures.py integrity <db>              # 规则 10：integrity_check + foreign_key_check
python3 -I manual/verify_fixtures.py fingerprint <db> <表>       # 复算工作台式内容指纹
python3 -I manual/verify_fixtures.py compare-views <旧库> <整理库>  # 视图物化读取合同
python3 -I manual/verify_fixtures.py trigger-semantics <旧库>    # 触发器写入语义演示（在副本上）
python3 -I manual/verify_fixtures.py all                         # 对 fixtures 全量核对
```

WAL 快照转回滚日志格式（在副本上操作，整理后用 `header` 子命令复查应显示 `0101`）：

```bash
python3 -I - <<'EOF'
import sqlite3, sys
p = sys.argv[1]
db = sqlite3.connect(p)
db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
db.execute("PRAGMA journal_mode=DELETE")
db.execute("VACUUM")
db.commit(); db.close()
EOF
# 调用方式：把上面代码存成 /tmp/to_rollback.py 后
python3 -I /tmp/to_rollback.py /path/to/copy.sqlite
python3 -I manual/verify_fixtures.py header /path/to/copy.sqlite
```

单条 ad-hoc 核对也可以直接用内联 Python，例如查名义主键里的 NULL 行：

```bash
python3 -I - <<'EOF'
import sqlite3
db = sqlite3.connect("file:manual/fixtures/case2_null_key.sqlite?mode=ro", uri=True)
print(db.execute("SELECT rowid,* FROM legacy_batch "
                 "WHERE line_code IS NULL OR batch_no IS NULL").fetchall())
EOF
```

## 7. 真实入口联调（与网页上传同路径）

`intake_demo.py` 在临时目录起一个真实工作台 HTTP 服务（零持久污染），
用 `application/vnd.sqlite3` 上传六个快照并断言：

- 案例 1：200 登记 → 样本行接口可读 → keep 计划冻结 → 演练 `passed`，
  凭证三表指纹与第 2 节一致；同字节重复上传返回同一 SHA-256（来源按摘要去重）；
- 案例 2：原库 400 `source_null_key`；整理库 200；
- 案例 3：原库 400 `schema_object`（details 列出视图与两个触发器）；整理库 200 且演练 `passed`；
- wal_demo：400 `sqlite_journal`。

手工联调等价命令（先在另一终端 `python3 -m tenontrace --state /tmp/manual-control.sqlite`）：

```bash
curl -sS -X POST http://127.0.0.1:8736/api/cartridges \
     -H 'Content-Type: application/vnd.sqlite3' \
     -H 'X-Tenon-Title: 案例1复合键' \
     --data-binary @manual/fixtures/case1_clean_composite.sqlite | python3 -m json.tool
```

## 8. 接入操作流程建议（交接清单）

1. 收快照先验字节：大小、魔数、偏移 18–19、页尺寸（`header`）；WAL 先按第 6 节转换；
2. 验结构：对象类型、标识符命名、显式主键、隐藏/生成列（`schema`）；
3. 验数据：逐表 NULL 键与重复键（`nullkeys`）、完整性与外键（`integrity`）；
4. 任何被拒库**不在原文件上动手**；复制到工作副本，按案例 2/3 的整理模式产出新快照；
5. 整理必须留证：缺陷统计、补键/物化口径、双向 EXCEPT、整理前后指纹、触发器语义影响面；
6. 新快照重跑 1–3 步全绿后再走 `/api/cartridges`，登记摘要（SHA-256）写入交接记录；
7. 计划冻结后核对影响报告（被舍列、转换规则、行数），演练以凭证 `status=passed`
   且每表指纹可独立复算为准；阻塞凭证 `candidate` 为空，不得封存。
