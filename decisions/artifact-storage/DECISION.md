# 技术决策说明：候选 BLOB 留在控制库 vs 迁至库外制品存储

- 状态：建议有条件采纳「库外内容寻址制品存储」（设计 B），但必须补齐跨系统一致性约束
- 日期：2026-12-02
- 范围：榫谱 TenonTrace 中来源快照与候选镜像（最大 8 MiB/份，见 `tenontrace/bounds.py:1` 的 `IMAGE_BYTES`）的存放方式
- 证据目录：`decisions/artifact-storage/evidence/`，复现实验台：`decisions/artifact-storage/sim/`
- 实验所用候选与生产代码同一份：候选 SHA-256 `5e29ffad…07a2`、来源 SHA-256 `c88b89d2…0c710`，与 `python3 -m examples.walkthrough download/rollback` 输出一致

## 1. 两种保存方式

| 维度 | 设计 A：库内 BLOB（现状） | 设计 B：库外内容寻址制品库（候选） |
| --- | --- | --- |
| 字节位置 | 控制库 `image(digest, bytes BLOB)` 表，`tenontrace/control.sql:1` | 库外目录 `artifacts/<前2位>/<其余62位>`，控制库只留 digest 指针 |
| 写顺序 | BLOB 与元数据行在**同一个 SQLite 事务**（`store.put_image` + `INSERT rehearsal`，`tenontrace/store.py:51`） | 先 `tmp → fsync → 原子 rename → 目录 fsync` 落盘，**后**提交指针事务 |
| 标识 | SHA-256 内容寻址，`INSERT OR IGNORE` 天然去重 | 同一套 SHA-256 内容寻址；文件名即摘要，重复写入零成本命中 |
| 指针完整性 | 全部由 SQLite 外键强制（`rehearsal.candidate → image.digest`、`lane_event.before/after → image.digest` 等） | 控制库内外键只约束 `artifact_ref`；**文件系统与数据库之间没有跨系统约束** |
| 读取校验 | `Store.image()` 取出后重算摘要，不符抛 409（`tenontrace/store.py:19`） | 同样重算摘要，不符即报错；额外保证「放回同一 digest 的文件即同一镜像」 |

两设计的通道代数、前驱校验、回退语义完全不变，仍由 `tenontrace/lanes.py:37`（activate）与 `tenontrace/lanes.py:55`（rollback）承载；变化的只是 `store.image(identity)` 这一个取字节的边界。

## 2. 沿真实顺序推演：封存 → 下载 → 切换 → 回退

下方每一步都对应 `evidence/timeline-*.jsonl` 中的一条带 UTC 时间戳与相对毫秒的记录。

### 现场一：「制品已写但元数据还没提交」

在同一物理点注入崩溃（异常在 commit 前抛出，连接随进程消失）。证据：`timeline-A_in_db_blob-crash-after-blob.jsonl`、`timeline-B_external_artifact_store-crash-after-blob.jsonl`，汇总于 `summary.json` 的 `scenario1_crash_after_blob_write`。

> 说明：下文毫秒数为本机同一次运行的量级（小库、24 KiB 镜像），重复运行会有抖动；跨运行逐字节稳定的是指针、代数、成功/失败、孤儿与否等**结构结论**（复现校验见第 7 节）。

| 观察项（崩溃后、恢复前） | A 库内 BLOB | B 库外制品 |
| --- | --- | --- |
| 候选字节是否残留 | **否**：事务整体回滚，`image` 行连同 BLOB 一起消失 | **是**：文件已 fsync 落盘，`stored_count=2`，出现 1 个孤儿对象 |
| 候选指针是否已提交 | 否 | 否 |
| 是否产生悬空指针（有指针无字节） | 否 | **否**（顺序保证了指针不可能先于字节提交） |
| 是否产生孤儿制品（有字节无指针） | 否 | **是**，`orphan_artifact=true` |
| 恢复方式 | 重放整条流水线（事务原子性，`replay_full_pipeline_tx_atomic`） | 只补元数据事务；重放时内容寻址命中已落盘对象（`replay_metadata_only_blob_dedup_hit`） |
| 实测恢复耗时（本机量级） | 约 35–40 ms | 约 18–20 ms（约为 A 的一半） |
| 恢复后代数/当前指针 | gen=1，active=候选，摘要校验通过 | 同左 |

结论：

- A 靠**单事务原子性**保证「指针与字节要么都在、要么都不在」，崩溃后状态最干净，没有任何垃圾，但恢复必须重做候选构建（演练本身要重建整个 SQLite、重读指纹，是这条链路上最贵的一步）。
- B 靠**写入顺序（先字节后指针）**保证永不出现悬空指针；代价是崩溃会留下孤儿对象。该孤儿不危害正确性——没有任何指针指向它，下一次重放因内容寻址自动复用，最终由 GC 按引用集合清扫。
- 关键不变量在两设计下都成立：**任何已提交的指针，其指向的字节必然已经持久化**，因此「可回退指针始终能找到同一份镜像」在现场一不被破坏。区别只在失败后的残留形态（无残留 vs 孤儿文件）。

### 现场二：「旧候选仍可回退却被清理」

先封存并切换到 gen=1，此时回退目标是来源镜像 `c88b89d2…`，被 `lane.origin` 与 `lane_event.before` 同时引用。证据：`timeline-*-gc-rollback.jsonl`、`probes.json` 的 `guard_probe`、`summary.json` 的 `scenario2_gc_while_rollbackable`。

**第一层：正确实现的回收器在两设计下都不会误删**（`safe_gc_run` 均 `removed=0`）。

**第二层：正常删除路径的结构性保护不对称**（`probes.json → guard_probe`）：

- A：不关闭外键直接 `DELETE FROM image`，被 SQLite **外键结构性拒绝**（`blocked_by_foreign_key: IntegrityError`），来源镜像仍可解析。这是数据库免费提供的、无法被应用代码绕过的防线。
- B：文件系统上没有任何数据库约束，`unlink` 一个仍被指针引用的对象不会被内核拦截；唯一防线是 GC 代码里的「引用集合检查」（`protection_mechanism: application_side_reference_set_check_only`）。一旦该检查有 bug、被人工运维操作绕过、或对象存储生命周期策略独立生效，就会产生**悬空指针**。

**第三层：强行注入错误回收后**（实验用独立连接关外键 / 直接 unlink 模拟绕过）：

| 观察项 | A 库内 BLOB | B 库外制品 |
| --- | --- | --- |
| 误删动作耗时（本机量级） | 约 6 ms（含事务/外键检查路径） | 约 0.03 ms（一次 unlink） |
| 回退尝试结果 | 失败，`IntegrityError: FOREIGN KEY constraint failed`（写 `lane_event.before` 时即被拦） | 失败，`FileNotFoundError: <digest>`（解析字节时才发现） |
| 失败被发现的时机 | **写入回退事件时**（指针层，前置） | **读取镜像时**（数据层，滞后） |
| 恢复动作 | 只能从整库备份 attach 回缺失 `image` 行 | 按内容地址放回单个对象文件，控制库指针全程未坏 |
| 恢复需读取的备份体量 | 102400 B（**整个控制库**，含全部镜像） | 24576 B（**仅那一个对象**） |
| 实测恢复耗时（本机量级） | 约 5–7 ms | 约 0.06–0.08 ms（快约两个数量级） |
| 恢复后回退 | gen=2，active=来源，`bytes_match_digest=true` | 同左 |

两设计在恢复后都重新满足「回退指针找到同一份镜像」，因为内容寻址 + 摘要自检意味着：只要把摘要为 `c88b89d2…` 的字节放回，就必然是原来那份镜像，不可能悄悄换成别的内容。差异在于**恢复窗口与备份粒度**：A 必须维护并读取与数据库等大的整库备份；B 的控制库备份不含字节，可按对象粒度从制品快照取回。

## 3. 可回退指针如何始终绑定同一份镜像

两个设计共用同一条三重保证，区别只在每重保证的执行者：

1. **内容寻址**：镜像以自身 SHA-256 命名（`wire.digest`，`tenontrace/wire.py:22`）。摘要相等 ⇔ 字节相等，因此「找回同一摘要」在数学上等价于「找回同一份镜像」，不存在同名不同内容的可能。
2. **读取期摘要自检**：`Store.image` 在返回字节前重算摘要（`tenontrace/store.py:19`），B 设计的 `image()` 保留同一检查。即使存储位损坏或被替换，错误会在下载/切换前暴露为 409，而不会把错的镜像交给通道。
3. **指针链不可变 + 前驱校验**：`lane_event` 只追加、`previous_head` 串链，回退取的是事件里固定的 `before` digest（`tenontrace/lanes.py:63`），代数校验（409 `stale_generation`）防止并发覆盖。指针一旦写入就不改写，所以「回退指针要找哪个 digest」是确定的。

设计 A 额外有第 4 重：外键让「被引用的字节行」在数据库内不可删除，悬空指针在结构上无法成立。设计 B 必须用工程手段补上这一重——见第 6 节的采纳条件。

## 4. 恢复窗口、备份与回收成本（实测）

### 4.1 控制库膨胀与备份放大（`probes.json → growth_probe`，12 轮共 14 份镜像、逻辑字节 393264 B）

| 指标 | A 库内 BLOB | B 库外制品 |
| --- | --- | --- |
| 控制库磁盘体积 | **454656 B**（随镜像线性膨胀） | **53248 B**（与镜像数量无关，恒定） |
| 库外制品体积 | 0 | 393264 B |
| 控制库备份体积 | 454656 B | 53248 B（约为 A 的 1/8.5） |
| 制品备份体积 | — | 393264 B |
| 备份对总体积 | 454656 B（单一文件） | 446512 B（控制库 + 制品快照，需配对管理） |

含义：A 每做一次演练，控制库就长大一次，且 `PRAGMA synchronous=FULL` 下每个 8 MiB BLOB 的写入都压在 WAL 主库上，备份接口（README 要求的在线 backup）不得不搬运全部历史字节；B 的控制库备份恒为小文件，字节走独立快照，备份时长与库大小解耦。注意总量两者相近——B 省的不是原始字节，而是**控制库这一关键事务路径的体积、写放大和备份时长**。

### 4.2 回收成本（`reclamation.json`，6 份孤儿镜像）

| 指标 | A 库内 BLOB | B 库外制品 |
| --- | --- | --- |
| GC 动作 | 事务内 `DELETE` 行（全表扫描 + 外键检查） | `unlink` 对象文件 |
| DELETE 后文件是否缩小 | **否**，339968 B → 339968 B，`space_returned_by_delete=0` | 立即归还 172056 B |
| 归还空间所需操作 | 必须 `VACUUM`，整库重写（页数 83 → 39） | 不需要 |
| VACUUM 代价 | 重写整个数据库，期间占用翻倍空间、与写事务互斥 | 无 |

### 4.3 成本小结

- **恢复窗口**：现场一 B 更快（约 18–20 ms vs 35–40 ms，且省掉候选重建这一最重步骤）；现场二 B 的单对象恢复比 A 的整库备份恢复快约两个数量级（约 0.07 ms vs 5–7 ms），备份读取量小 4 倍（24 KiB vs 100 KiB；真实 8 MiB 镜像下该比例会放大到「单对象 vs 整个控制库」）。
- **备份**：A 一份备份自洽但持续膨胀；B 控制库备份恒定，但必须保证「控制库快照 + 制品快照」配对、同代，否则恢复时会缺对象。
- **回收**：A 的删除不还空间、依赖 VACUUM；B 即时归还、无重写，但回收正确性完全由应用层引用检查负责。

## 5. 风险对照

| 风险 | A 库内 BLOB | B 库外制品 |
| --- | --- | --- |
| 悬空指针 | 外键结构性禁止 | 可能（误删/独立生命周期策略/引用检查 bug），需工程防线 |
| 崩溃残留 | 无 | 孤儿对象，仅占空间，由 GC 兜底 |
| 大 BLOB 拖垮控制库 | 是：WAL 写放大、备份搬运、VACUUM 昂贵 | 否：控制库只存小指针 |
| 备份一致性 | 单文件天然一致 | 需保证控制库与制品目录快照配对（建议先制品快照后控制库快照，顺序与写路径相反以闭合窗口） |
| 运维误操作面 | 集中在一个库内 | 多一个文件系统/对象存储面，目录权限与生命周期策略须纳入管控 |
| 原子性边界 | 单数据库事务 | 跨两系统，无分布式事务；靠「先写后提交 + 内容寻址 + 幂等重放」达成最终一致 |

## 6. 决策

**建议采纳设计 B（库外内容寻址制品库），前提是同时落地以下约束；任一约束无法保证，则维持现状 A。**

采纳 B 的理由（均有本地证据）：控制库体积与镜像数量解耦（`growth_probe`：454656 B → 53248 B）、备份与 VACUUM 成本显著下降（`reclamation.json`）、两个故障现场下恢复窗口更短且永不产生悬空指针（现场一靠写顺序、现场二靠内容寻址单对象恢复）。

必须配套的不变量（用来赎回 A 原本由外键免费提供的那重保证）：

1. **写顺序强制**：任何候选/来源写入必须「tmp → fsync → 原子 rename → 目录 fsync」完成后，才允许开启指针事务；指针事务内不得再写字节。封装在唯一的 `write_blob()` 入口，禁止旁路。
2. **GC 引用集合兜底**：回收器只能删除「不在 `artifact_ref` 且不被 `cartridge/rehearsal/imprint/lane/lane_event` 任一指针引用」的对象；删除前在同一只读事务里快照引用集合。回退链（`lane_event.before/after`、`lane.origin`）必须显式纳入引用集合——本实验的安全 GC 据此做到 `removed=0`。
3. **读取期摘要自检保留**：`image()` 返回前重算 SHA-256，不符即按 409 处理，与现状 `store.py:19` 行为一致。
4. **配对备份与恢复演练**：备份顺序为「先制品目录快照，后控制库 backup」；恢复剧本按对象粒度回填（已验证 `restore_single_object_by_content_address` 可行），并把「从备份恢复单个回退目标」纳入定期演练。
5. **孤儿清扫**：提供定期 GC 清理无指针对象（现场一的残留），清扫结果与 `artifact_ref` 对账并留痕。

若团队当前没有能力保障文件系统/对象存储的生命周期策略不会独立删除对象、或无法落实配对备份，则 A 的单库原子性与外键保护是更安全的选择——它用膨胀和 VACUUM 成本换取了结构上不可悬空的指针。

## 7. 如何复查本说明的证据

```bash
# 1. 生产流水线（确认实验候选就是真实候选，摘要应等于 5e29ffad…）
python3 -m examples.walkthrough download
python3 -m examples.walkthrough rollback

# 2. 两个故障现场（生成 evidence/summary.json 与 4 条 timeline-*.jsonl）
python3 -I decisions/artifact-storage/sim/run_scenarios.py

# 3. 外键保护探针 + 12 轮膨胀/备份探针（evidence/probes.json）
python3 -I decisions/artifact-storage/sim/run_probes.py

# 4. 回收/VACUUM 成本探针（evidence/reclamation.json）
python3 -I decisions/artifact-storage/sim/run_reclamation.py
```

- 每条 `timeline-*.jsonl` 是一行一个 JSON 的时间序列，含 `wall_utc`、`elapsed_ms`、`action` 与当时的控制库/制品目录体积、指针集合、孤儿集合，可直接 `jq` 或逐行阅读。
- 结构性结论（指针、代数、成功/失败、恢复后摘要匹配）在重复运行间逐字节一致；仅 `*_ms` 计时字段随机器抖动，已在复现校验中排除。
- 仿真只复用标准库；候选字节由 `tenontrace` 自身的登记/冻结/演练代码产出，仿真层只替换存放后端，未改动任何生产代码。
