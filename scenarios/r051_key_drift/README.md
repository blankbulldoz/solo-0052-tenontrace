# r051 键语义漂移现场（TenonTrace 可复跑诊断包）

针对事故现象——**源库自己跑外键检查无异常，迁到 TenonTrace 目标后，同一个炉格复合键被报成孤行**——
构造的最小现场与证据链。复合键故意包含两类“看起来不等、源端却判同”的值：

- **G1 大小写组**：父表 `grid_nc.grid_code TEXT COLLATE NOCASE`，父值 `Grid-A/Grid-B`，
  子表 `charge_nc.grid_code` 为普通 BINARY 文本，引用 `grid-a`、`GRID-A`、`grid-b`。
  源端靠**父键索引的 NOCASE 排序序列**判同（SQLite 外键匹配以父键索引的排序/亲和为准）。
- **G2 前导零组**：父表 `grid_zp.cell_no INTEGER`（存整数 `1/7`），
  子表 `charge_zp.cell_no TEXT` 保留 `'01'/'07'`。源端靠**父键 INTEGER 亲和的数值归并**判同；
  而把两侧统一成 `TEXT` 且按 BINARY 比较时，`'01' ≠ '1'`。

所有流程都走 TenonTrace **现有 HTTP 入口**（与 `examples/walkthrough.py` 同一个 `make_server` +
urllib 入口，临时控制库），没有修改 `tenontrace/` 任何核心代码。

## 一条命令复跑

```bash
cd /workspace
bash scenarios/r051_key_drift/run.sh
# 等价于：
python3 scenarios/r051_key_drift/run_diagnosis.py
# 想保留控制库以便用 `python3 -m tenontrace --state <dir>/control.sqlite` 打开界面：
python3 scenarios/r051_key_drift/run_diagnosis.py --keep-state /tmp/r051-control
# 只重新生成两份快照字节：
python3 scenarios/r051_key_drift/scene.py --out-dir /tmp/r051-artifacts
```

脚本会启动真实工作台（随机本机端口），完成登记 → 冻结 4 份计划 → 5 次演练 → 凭证对照 →
封存（含重复封存幂等、阻塞封存 400）→ 通道开通/切换/代数冲突/回退/历史/镜像核对，
再用同一套 `tenontrace.ddl/copy/projection` 模块做投影审计与目标同构复制品、执行直接 SQL，
最后把全部证据写入 `evidence/`，并以 **41 项断言** 自检，全部通过才退出 0。

最近一次运行（SQLite 3.40.1 / Python 3.11.2）的固定身份：

| 制品 | SHA-256 / 编号 |
| --- | --- |
| 事故源 D1 `source_r051.sqlite` | `11f0d23a7fae47b099f7bab0fb3414f96db4e1054ea9d2c7ebefb5da340da991` |
| 规范化孪生源 D2 `source_canonical.sqlite` | `3667e1c6fde9c8271df6616affc119f6e76820d8d9fbc8e2594254995c5b8d37` |
| 新方案封存候选 D3（imprint #1） | `c23c493d96f73d511f329a84fba43aaff36cdb24fa8ed6a3724a33968b2d8606` |
| 计划/演练编号（每次临时库从 1 开始） | 计划 P0/P1/P2/P3 = 1/2/3/4；演练 = 1/2/3/4/5；封存 = 1；通道 `r051_furnace_key` 0→1→2 |

两份独立的 P3 演练产出**相同候选字节**（compare `same_bytes=true`、五表内容指纹全 `equal`），
说明证据可稳定复现。

## 四份计划与预期（脚本内断言）

| 计划 | 对 G1 大小写键 | 对 G2 零前缀键 | 演练结果 |
| --- | --- | --- | --- |
| `P0_naive` 朴素忠实（全部 keep；零组父 `INTEGER`、子 `ANY` 保文本） | 目标 BINARY 丢 NOCASE → 孤行 101/102/104 | 类型/亲和保持 → **全部匹配** | blocked `foreign_key@integrity`，findings `charge_case×3` |
| `P1_text_unify` 键统一 TEXT（父 `cell_no` 走 `integer_text`） | 同上 → 101/102/104 孤行 | 父 1/7 被改写成 `'1'/'7'`，子保留 `'01'/'07'` → 201/202 孤行 | blocked `foreign_key@integrity`，findings `charge_case×3 + charge_zero×2` |
| `P2_cast_guard` 探针：零文本用 `text_integer` | 同 P0 | `'01'/'07'` 非规范十进制 → 首行 201 即被拒 | blocked `cast_text@copy`，details 指名列 `cell_no`、源行键 `[["integer","201"]]` |
| `P3_canonical` 登记规范化孪生源 D2（大小写折叠、零前缀剥离、附 `key_crosswalk`）后 keep | 键字节一致 | 键字节一致 | **passed**（2/4/2/3/9 行）→ 封存 imprint #1 → 通道切换 gen1、回退 gen2 恢复 D2 |

另有 `replica_nocase_fix.sqlite` 反证：目标父键 DDL 仅恢复 `COLLATE NOCASE`、投影值不变，
`PRAGMA foreign_key_check` 立即为空（4 行全匹配；显式 BINARY 仍区分大小写变体）。

## 证据地图

| 文件 | 内容 |
| --- | --- |
| `FINDINGS.md` | **主报告**：A/B 两类解释的判别、行级适用范围、既有封存与新方案处置 |
| `evidence/run_report.md` | 41 项断言逐项 PASS/FAIL 与细节 |
| `evidence/summary.json` | 本次运行全部编号、摘要、findings、SQL 孤行 id、检查结果 |
| `evidence/catalog_d1.json` / `catalog_d2.json` | 工作台登记到的目录事实（含索引 xinfo 的 collation=NOCASE、复合 FK） |
| `evidence/plans/*_plan.json`、`*_blueprint.json` | 提交的计划原文与服务端冻结规范化计划 |
| `evidence/receipts/*_rehearsal.json` | 五份完整演练凭证（阻塞凭证含 `error.details.findings`） |
| `evidence/sql_evidence.md` / `.json` | 直接 SQL 对照：DDL/排序序列、源端矩阵、P0/P1 目标矩阵、NOCASE 修复反证、封存库核对 |
| `evidence/direct_sql_checks.sql`、`direct_sql_checks.sql` | 可手工对各 `out/artifacts/*.sqlite` 分段执行的 SQL |
| `evidence/projection_audit.md` / `.json` | 逐行键投影前后值与 `value_changed` 标记（B 类直接证据） |
| `evidence/row_verdicts.json`、`ROW_VERDICTS.md` | 7 个代表行的 A/B/对照裁定全文 |
| `evidence/imprint_canonical.json`、`lane_history.json`、`compare_canonical_runs.json`、`workspace.json` | 封存证书、通道履历、凭证对照、工作区总览 |
| `out/artifacts/*.sqlite` | D1/D2 快照、经入口回读的登记镜像、P0/P1/NOCASE 同构复制品、P3 封存库、回退镜像（`out/` 不入库） |

## 手工直接 SQL 复跑

本容器没有 `sqlite3` CLI，证据由 Python `sqlite3`（库 3.40.1）执行 `direct_sql_checks.sql`
中的同一批语句并渲染进 `evidence/sql_evidence.md`。也可以直接用 Python 抽查：

```bash
cd /workspace
python3 - <<'PY'
import sqlite3
src = sqlite3.connect("scenarios/r051_key_drift/out/artifacts/source_r051.sqlite")
print("源 D1 foreign_key_check =", src.execute("PRAGMA foreign_key_check").fetchall())  # []
print("G1 源端列默认排序(NOCASE)匹配数 =", src.execute("""
  SELECT count(*) FROM charge_nc c JOIN grid_nc p
  ON p.grid_code = c.grid_code AND p.bay_no = c.bay_no""").fetchone()[0])  # 4
print("G2 源端亲和归并匹配数 =", src.execute("""
  SELECT count(*) FROM charge_zp c JOIN grid_zp p
  ON p.grid_code = c.grid_code AND p.cell_no = c.cell_no""").fetchone()[0])  # 3

p1 = sqlite3.connect("scenarios/r051_key_drift/out/artifacts/replica_text_unify.sqlite")
print("P1 目标 foreign_key_check =", p1.execute("PRAGMA foreign_key_check").fetchall())
fix = sqlite3.connect("scenarios/r051_key_drift/out/artifacts/replica_nocase_fix.sqlite")
print("NOCASE 修复目标 foreign_key_check =", fix.execute("PRAGMA foreign_key_check").fetchall())  # []
ok = sqlite3.connect("scenarios/r051_key_drift/out/artifacts/imprint_canonical.sqlite")
print("P3 封存库 foreign_key_check =", ok.execute("PRAGMA foreign_key_check").fetchall())  # []
PY
```

装有 `sqlite3` CLI 时，可按 `direct_sql_checks.sql` 每节标题标注的目标库逐节执行
（第 1–2 节对 `source_r051.sqlite`，第 3–4 节对 `replica_naive.sqlite`，
第 5 节对 `replica_text_unify.sqlite`，第 6 节对 `replica_nocase_fix.sqlite`，
第 7–9 节对 `imprint_canonical.sqlite`）。

## 边界

- 本包只新增 `scenarios/r051_key_drift/`，未改动 `tenontrace/` 与 `examples/`；
  仓库自带 12 个 `examples.walkthrough` 工作流在本环境全部仍通过。
- 场景数据为合成炉格/装炉记录；快照均由工作台同款 `image_connection().serialize()` 产出，
  满足 8 MiB、回滚日志头 `\x01\x01`、小写 ASCII 标识符、显式非空主键等接入约束。
- 结论针对 SQLite 3.40.1 的外键匹配行为（父键索引排序/亲和主导键比较）；
  工作台目标固定为 STRICT + WITHOUT ROWID + 默认 BINARY，且计划契约当前没有 collation/规范化投影槽位。
