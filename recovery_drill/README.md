# 榫谱 TenonTrace · 按通道恢复演习与值班接收办法

> 任务背景：夜班把一条铸样通道 `cast_night` 切到了后来决定撤销的候选；另一条通道
> `cast_day` 一直在当前工位继续交付。两份时间点明确的控制库副本分别是
> **恢复点副本 R**（夜班切换之后）与**当前副本 C**（演习前）。两通道共用过同一来源镜像，
> 之后分别封存、切换；当前库早年从更早快照开过分支，R 与 C 各自从 1 开始编号、
> 用**同一编号封存过不同制品**。因此不能整库恢复，只能按通道把 `cast_night` 在恢复点的
> 候选链与可下载制品接回当前工位，同时原样保住 `cast_day` 到当前的交付与回退能力。

本目录交付三样东西：

1. `build_scenario.py` —— 用真实 TenonTrace HTTP 链路构造上述两份（加一份分支快照）时间点明确的控制库副本；
2. **`receive_lane.py` —— 值班员可执行的通道级接收工具（核心交付物，通用，不绑定本次剧本）**；
3. `accept_drill.py` —— 独立部署实跑验收：起一个全新 TenonTrace 进程加载接收后的库，
   逐项核对可读指针、编号对应、字节摘要，并沿恢复链执行一次回退。

一键重演：`bash recovery_drill/run_drill.sh`（约 10 秒，可重复运行）。

---

## 1. 本次演习的时间线与事实（时间点均为显式标注，时区 +08:00）

| 时间点 | 制品/事件 | 位置 | 摘要（SHA-256，前缀） |
| --- | --- | --- | --- |
| 2026-11-28 08:00 | 两通道共用来源镜像 D0（炉位/锭样/化验快照，24576 B）登记 | 全部副本 | `c88b89d21046838b…da0c710` |
| 2026-11-29 09:30 | 当前库从更早快照开分支：`cast_night`、`cast_day` 均在第 0 代指向 D0 | `copies/branch-base-20261129T0930.sqlite` | db `8cf2069cb8f94918…` |
| 2026-12-01 02:40 | **恢复点副本 R** 封存/切换 | `copies/recovery-point-20261201T0240.sqlite` | db `83d612b5273135d6…` |
| 2026-12-01 02:15–02:25 | R 第 1 号封存 **VR**＝后来撤销的候选（计划《夜班铸样候选-撤销批次R053》，`cast_piece` 带常量列 `revoke_tag='NIGHT-REVOKE-R053'`）；夜班把 `cast_night` 以 generation 0→1 切到 VR（事件 #1） | R：imprint#1 / blueprint#1 / rehearsal#1 / lane_event#1 | VR `e097b785df6c8a55…7e5e642b6` |
| 2026-12-01 02:33–02:36 | R 第 2 号封存 DR2＝`cast_day` 当时的候选，`cast_day` 切到 DR2（事件 #2） | R：imprint#2 | DR2 `9165cc3c5c39621a…611d24c7` |
| 2026-11-30 10:15–10:25 | 当前副本 C 上 `cast_day` 第 1 号封存 **VC1**（标准转换 v1，`mass_text→mass_mg`，含 `unit='mg'`，合计 3840）；切换（事件#1，gen1）后回退（事件#2，gen2 回 D0） | C：imprint#1 | VC1 `5e29ffadbadf9d63…c440607a2` |
| 2026-12-01 14:15–14:20 | C 第 2 号封存 **VC2**（白班 v2，`mass_text` 文本保留）；`cast_day` 以 generation=2 切换（事件#3，gen3，当前指针＝VC2） | C：imprint#2 | VC2 `0623fdff4a3c4104…028f069e` |
| 2026-12-02 04:30 | **当前副本 C** 封版；`cast_night` 在 C 中仍停在分支点第 0 代、无事件（夜班履历只存在于 R） | `copies/current-20261202T0430.sqlite` | db `c40d815d98a654c0…` |

**同一编号、不同制品（本次恢复的核心陷阱）：**

| 编号 | 恢复点 R 中的制品 | 当前库 C 中的制品 | 字节是否相同 |
| --- | --- | --- | --- |
| imprint / blueprint / rehearsal **#1** | VR `e097b785…`（撤销候选） | VC1 `5e29ffad…`（白班 v1，`cast_day` 交付） | ❌ 不同 |
| imprint / blueprint / rehearsal **#2** | DR2 `9165cc3c…`（R 上白班候选） | VC2 `0623fdff…`（C 当前交付） | ❌ 不同 |

每个副本旁都有 `<副本名>.manifest.json`，记录显式时间点、角色、父快照、控制库文件 SHA-256 与库存清单；副本文件 mtime 也对齐到标注时间。`copies/scenario.json` 是机器可读的全量事实索引。

---

## 2. 为什么必须按通道接收，而不能整库恢复

- **整库用 R 覆盖 C** 会丢失 `cast_day` 在分支之后到 2026-12-02 的全部交付（VC1 回退履历、VC2 当前第 3 代指针与三条事件）。
- **按编号直接搬运** 会把 R#1（VR）写进 C 的 #1 位置，而 C#1 本是 VC1；外键、证书、通道事件都会错指，应用的切换前置条件（当前指针必须等于候选证书来源 D0）与回退前驱链随之失效。
- TenonTrace 控制库中所有制品字节都在 `image(digest PK, bytes BLOB)`，通道指针 `lane.active/origin` 与事件 `before/after` 用的都是 **SHA-256 摘要（自然键，跨库稳定）**；只有 `blueprint/rehearsal/imprint/lane_event` 的自增整数编号是各库局部的。

因此接收工具的合并策略是：

1. R 以 **只读 URI** 打开，逐字节校验每条 `image` 的 SHA-256 与主键一致；
2. 只收集**指定通道 `cast_night` 事件链闭包**：`lane → lane_event → imprint → rehearsal → blueprint → cartridge → image`（即 D0 来源镜像 + VR 候选制品及其计划/凭证）；**不读取、不复制 R 上 `cast_day` 的链**；
3. `image`/`cartridge` 按摘要复制，目标已存在且字节一致就复用（D0 在 C 分支时已存在，直接复用）；
4. 自增编号在目标库重新分配（本次 R#1 链在 C 中落为 **blueprint#3 / rehearsal#3 / imprint#3 / lane_event#4**），并重写全部外键与 `previous_head`、`lane.head`；
5. 导入的 imprint 证书按新编号重铸 `rehearsal/blueprint` 并用与 `tenontrace.imprints.seal` 相同的规范编码重算 `certificate_sha256`；原始证书哈希与新旧编号对照全部写入 `received/numbering-map.json`；
6. 目标库中的 `cast_day` 行及其 3 条事件**不出现在任何写入语句中**；
7. 写入前用 SQLite 备份接口做一致性备份；整个合并在单个 `BEGIN IMMEDIATE` 事务内提交，提交后跑 `integrity_check` 与 `foreign_key_check`。

安全守卫：恢复副本与目标同一文件拒绝；目标通道已存在且带演进履历拒绝（防止覆盖在途通道）；任一字节摘要不符即中止并回滚事务；重复执行会被第 4 节的守卫拦下，需用备份恢复后重来。

---

## 3. 交付物清单

```
recovery_drill/
├── README.md                 # 本手册（值班接收办法 + 验收结果）
├── run_drill.sh              # 一键：构建副本 → 接收 → 独立部署验收
├── drill_lib.py              # 公共常量/时间点/HTTP/SQLite 工具
├── build_scenario.py         # 用真实工作台链路构造两份时间点副本（演习夹具）
├── receive_lane.py           # ★ 通道级接收工具（生产可直接复用，参数化 --recovery-copy/--state/--lane）
├── accept_drill.py           # ★ 独立部署验收 harness（14 项核对 + 沿链回退）
├── last-run.log              # 最近一次一键重演的完整控制台记录
├── copies/                   # 时间点明确的控制库副本（演习输入/证据）
│   ├── branch-base-20261129T0930.sqlite(+.manifest.json)
│   ├── recovery-point-20261201T0240.sqlite(+.manifest.json)   # R（只读来源）
│   ├── current-20261202T0430.sqlite(+.manifest.json)         # C（当前副本）
│   └── scenario.json         # 时间线/摘要/预期状态索引
├── workstation/
│   └── control.sqlite        # 值班员当前工位库（C 的工作副本，接收目标；接收后 cast_night=gen1/VR）
├── received/
│   ├── numbering-map.json    # ★ 编号对应台账（R 编号 ↔ C 新编号 + 摘要 + 碰撞记录 + 证书哈希）
│   ├── reception-report.json # 接收报告（计数、前后库摘要、备份路径、接收后通道状态）
│   └── backup/
│       └── control.pre-receive.<时间戳>.sqlite  # 写入前自动备份（撤销接收用）
└── acceptance/
    ├── ACCEPTANCE_REPORT.md  # 验收报告（14/14 表格与关键摘要）
    ├── evidence.json         # 机器可读全部核对项、请求结果、下载摘要
    ├── server.log            # 独立部署进程访问日志
    ├── deploy/control.sqlite  # 验收用独立部署库（接收后工位库的备份，回退发生在这里）
    └── downloads/            # 经 HTTP 下载的全部制品（用于字节三方/四方核对）
```

---

## 4. 值班员正式接收 SOP（可执行）

> 以下命令以本演习目录为例。真实事件中把 `--recovery-copy` 换成值班保存的恢复点副本路径，
> 把 `--state` 换成当前工位正在使用的控制库（默认 `.tenon-state/control.sqlite`）即可；
> `receive_lane.py` 不依赖演习夹具，只认 TenonTrace 控制库 schema。

### 步骤 0 · 准备与核对副本时间点

```bash
cd /path/to/TenonTrace            # 项目根（含 tenontrace/ 包）
python3 --version                 # 需要 3.11+
python3 -c "import sqlite3;print(sqlite3.sqlite_version)"   # 需要 3.37+

# 核对两份副本的文件摘要与随附 manifest 一致（时间点、角色、db_sha256）
sha256sum recovery_drill/copies/recovery-point-20261201T0240.sqlite \
          recovery_drill/copies/current-20261202T0430.sqlite
python3 -m json.tool recovery_drill/copies/recovery-point-20261201T0240.manifest.json | head -20
```

确认 `manifest.declared_captured_at` 分别是恢复点与当前时间；若副本来自备份流程，
应优先用 SQLite 备份接口或停机检查点后的单文件，避免带 `-wal` 未合并。

### 步骤 1 · 先做只读预检（不写任何数据）

```bash
python3 recovery_drill/receive_lane.py \
  --recovery-copy recovery_drill/copies/recovery-point-20261201T0240.sqlite \
  --state        recovery_drill/workstation/control.sqlite \
  --lane         cast_night \
  --plan-only
```

预检输出要确认三件事：

- 闭包只含 `cast_night` 的 1 条 activate 事件及其 R#1 链（blueprint/rehearsal/imprint 各 1）；
- 碰撞区明确显示 `imprint#1: R=e097b785… C=5e29ffad… → ★不同制品（保留目标原编号，新链重编号）`；
- 制品字节只有 D0（目标已存在）与 VR（待复制），摘要全部自洽；目标模式为
  `adopt-dormant`（目标通道在分支点休眠）或 `insert`（目标尚无该通道）。

真实工位若 `cast_night` 已带履历，工具会拒绝——这是预期保护；此时先与值班负责人确认
应改用新通道名（如 `cast_night_recv`）接收，或从备份恢复目标库后再按本 SOP 执行。

### 步骤 2 · 执行接收（自动备份 + 单事务合并）

```bash
python3 recovery_drill/receive_lane.py \
  --recovery-copy recovery_drill/copies/recovery-point-20261201T0240.sqlite \
  --state        recovery_drill/workstation/control.sqlite \
  --lane         cast_night \
  --map          recovery_drill/received/numbering-map.json \
  --report       recovery_drill/received/reception-report.json \
  --backup-dir   recovery_drill/received/backup
```

成功输出（本次实跑）：

```
已在写入前一致性备份目标库 -> …/received/backup/control.pre-receive.20261202T050952.sqlite
== 接收完成 ==
通道 cast_night 以模式 adopt-dormant 接回：generation=1, active=e097b785df6c8a55…, head_event=C#4
新编号：imprint R#1 -> C#3；台账 …/received/numbering-map.json
目标库摘要：d27bab87b104048c… -> b8c90e32b108979d…
```

- 工具退出码 0 即事务已提交；退出码 2 是业务守卫拒绝（未写入）；其他异常时事务已回滚。
- 工具用 `BEGIN IMMEDIATE` + 30s 忙等待，与正在运行的工作台可共存（工作台每请求新开连接、
  5s 超时）；正式接收建议选低峰窗口，或先停工作台再执行、随后重启。

### 步骤 3 · 启动/重启工位工作台并做人工核对

```bash
python3 -m tenontrace --state recovery_drill/workstation/control.sqlite --port 8736
# 浏览器访问 http://127.0.0.1:8736 ；或用下面的 curl 核对
```

工作台每个请求都从控制库新读，接收后无需迁移；若接收期间服务在运行，新请求即可见新链。

### 步骤 4 · 按四类证据逐项核对（命令见第 5 节，自动化见第 6 节）

核对顺序：**可读指针 → 编号对应 → 字节摘要 → 沿恢复链回退**，并确认保留通道状态不变。

### 步骤 5 · 需要业务回退时，沿恢复链执行一次回退

接收后的 `cast_night` 处于恢复点指针（第 1 代＝VR）。按 TenonTrace 既有状态机，
回退必须携带**当前代数**：

```bash
curl -s -X POST http://127.0.0.1:8736/api/lanes/cast_night/rollback \
  -H 'Content-Type: application/json' -d '{"generation":1}'
# 期望：generation=2，active 恢复为来源 D0，head=null；GET /api/lanes/cast_night
# 可见两条履历：gen2 rollback(VR→D0) 与 gen1 activate(D0→VR)
```

回退只移动指针并单调增加代数，**不删除候选链与履历**；VR 制品与 C#3 封存仍可随时下载、
可再次从 D0 切换回 VR（`POST /api/lanes/cast_night/activate {"generation":2,"imprint":3}`）。
若在已回原点后再次以 `generation=2` 回退，服务返回 409 `no_predecessor`；代数过期返回
409 `stale_generation`——这正是“回退能力沿链有效”的证据。

### 步骤 6 · 撤销本次接收（兜底）

若接收结果不符合预期，用步骤 2 自动生成的写入前备份恢复工位库即可（备份是 SQLite
备份接口产出的一致性单文件）：

```bash
# 先停掉占用该库的工作台
cp recovery_drill/received/backup/control.pre-receive.<时间戳>.sqlite \
   recovery_drill/workstation/control.sqlite
rm -f recovery_drill/workstation/control.sqlite-wal \
      recovery_drill/workstation/control.sqlite-shm
# 重启工作台即回到接收前状态（cast_night 第0代休眠、cast_day 第3代 VC2）
```

---

## 5. 值班员手工核对命令（已在独立部署上实跑通过）

对任意加载接收后库的工作台（下例端口 8747 来自一次临时独立部署）：

```bash
BASE=http://127.0.0.1:8747

# (1) 恢复后可读指针：cast_night 第1代 -> VR；事件指向新封存 #3
curl -s $BASE/api/lanes/cast_night | python3 -c \
 "import json,sys;d=json.load(sys.stdin);l=d['lane'];print(l['name'],l['generation'],l['active']);print([(e['id'],e['generation'],e['action'],e['imprint']) for e in d['events']])"
# 期望：cast_night 1 e097b785…；[(4, 1, 'activate', 3)]

# (2) 编号对应：新链 C#3=VR 且证书编号重铸；原 C#1 仍是 VC1
curl -s $BASE/api/imprints/3 | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['id'],d['checksum'],d['rehearsal'],d['certificate']['rehearsal'],d['certificate']['blueprint'])"
# 期望：3 e097b785… 3 3 3
curl -s $BASE/api/imprints/1 | python3 -c "import json,sys;d=json.load(sys.stdin);print(d['id'],d['checksum'])"
# 期望：1 5e29ffadbadf9d63…（VC1，未被 R#1 覆盖）

# (3) 字节摘要：下载当前指针制品并比对
curl -s $BASE/api/lanes/cast_night/image -o /tmp/recovered-pointer.sqlite
sha256sum /tmp/recovered-pointer.sqlite
# 期望：e097b785df6c8a5585c40ea28ee876e4c4825049ab6c93ae603221a7e5e642b6

# 保留通道到当前的交付与链
curl -s $BASE/api/lanes/cast_day | python3 -c "import json,sys;d=json.load(sys.stdin);l=d['lane'];print(l['generation'],l['active']);print([(e['generation'],e['action']) for e in d['events']])"
# 期望：3 0623fdff…；[(3,'activate'),(2,'rollback'),(1,'activate')]
```

本次手工实跑的完整转录见会话记录；自动化证据见 `acceptance/evidence.json` 与
`acceptance/downloads/`（8 份下载制品，ETag 与 SHA-256 全部一致）。

---

## 6. 独立部署验收（自动化，14 项全部通过）

```bash
python3 recovery_drill/accept_drill.py            # 端口自动选择；也可 --port 8749
```

该脚本：把**接收后的工位库**用 SQLite 备份接口复制到 `acceptance/deploy/control.sqlite`
（独立部署库），以**独立子进程**运行 `python3 -m tenontrace --port <port> --state <deploy>`
（独立进程、独立端口、独立状态文件，日志落 `acceptance/server.log`），等待就绪后经真实
HTTP 跑全部核对与回退，最后停服并直接对部署库做完整性/外键/持久化核对，写出
`acceptance/evidence.json` 与 `acceptance/ACCEPTANCE_REPORT.md`。验收在**部署副本**上执行
回退与再切换，不改变 `workstation/control.sqlite` 的接收后取证状态。

| 核对组 | 覆盖的验收要求 | 结果 |
| --- | --- | --- |
| A1 | 独立部署工作区可读，两通道与三条封存俱在 | ✅ |
| B1 | **恢复后可读的指针**：`cast_night` gen1→VR、head=C#4、activate 事件前后摘要/新 imprint/前驱完整 | ✅ |
| C1 | **编号对应**：台账 R#1→C#3（blueprint/rehearsal 同→#3，event→#4）；重铸证书 id 与哈希自洽；计划标题为撤销候选链 | ✅ |
| C2 | **同号碰撞**：C#1 仍是 VC1、C#blueprint#1 仍是《锭样库第二版》；台账记录 `same_artifact=false` | ✅ |
| D1–D2 | **字节摘要**：通道指针下载与 `/api/imprints/3/image` 下载均＝VR；HTTP 下载、R 副本 image BLOB、接收库 BLOB、部署库 BLOB **四方字节一致**；ETag 一致 | ✅ |
| D3 | 共用来源 D0 下载与 R/C 两份副本 BLOB 一致 | ✅ |
| D4 | 保留通道 VC1/VC2 下载摘要与当前副本 C 的 BLOB 一致 | ✅ |
| D5 | 恢复候选 VR 与保留候选 VC2 均能用应用引擎 `image_connection` 打开、`integrity_check=ok`；VR 含 `revoke_tag=NIGHT-REVOKE-R053` 共 4 行；VC2 的 `mass_text` 为 `['1250','1500','990','100']` | ✅ |
| E0 | 保留通道链未受接收影响：`cast_day` gen3→VC2，三条事件与前驱链接完整 | ✅ |
| F1 | **沿恢复链回退**：`cast_night` `{generation:1}` 回退→gen2 恢复 D0、head=null；履历含 rollback(gen2) 与 activate(gen1)；回退后指针下载＝D0；重复回退 409 `no_predecessor`、过期代数 409 `stale_generation` | ✅ |
| F2 | **另一通道回退能力保住**：`cast_day` gen3 回退→gen4 回 D0（最新切换的前驱），再以 gen4 激活 C#2→gen5 恢复当前交付 VC2，下载摘要正确 | ✅ |
| G1 | 接收库与独立部署库 `integrity_check=ok`、`foreign_key_check` 0 行；回退后最终指针持久化正确 | ✅ |
| G2 | 独立部署服务日志无 Traceback / 未处理 500 | ✅ |

最近一次干净重跑（`bash run_drill.sh` 全流程）结果：**14/14 PASS，退出码 0**
（见 `last-run.log`、`acceptance/evidence.json`）。跨两次独立干净构建，接收后工位库
文件 SHA-256 均为 `b8c90e32b108979d8974d0b246cd54a47b95082a676ac9686c4d618f55a76057`，
四个制品摘要稳定，证明演习与接收可复现。

---

## 7. 真实事件复用说明

- `receive_lane.py` 是通用工具：任意两份 TenonTrace 控制库、任意通道名均可使用；
  它只依赖标准库 `sqlite3` 与项目内 `tenontrace.wire` 的规范 JSON 编码（用于证书重铸，
  与封存逻辑同算法），在项目根运行即可。
- 若值班现场拿到的副本是运行中 WAL 库的文件拷贝，请先用 SQLite 备份接口或
  `PRAGMA wal_checkpoint(TRUNCATE)` 产出单文件副本，再作为 `--recovery-copy`。
- 本目录的 `build_scenario.py` 是**演习夹具**：在没有真实事故副本时，用应用自身 API
  构造题目所述拓扑（共用镜像→分支→两副本分别封存切换→同号异制品）。真实恢复时
  跳过它，直接从第 4 节步骤 0 开始。
- 职责边界与应用语义遵循 `PROJECT_SPEC.md` / `README.md`：通道代数单调、切换要求当前
  指针等于候选证书来源、回退原子恢复上一切换前状态并保留全部历史；接收工具产出的库
  不经任何特殊通道，直接由原生 `python3 -m tenontrace` 服务与全部 HTTP 接口消费。
