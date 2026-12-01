# 榫谱 TenonTrace

榫谱是一个在浏览器里演练 SQLite 模式迁移的工作台。它把目标结构和列投影绑定到冻结的来源镜像，重建独立候选，校验数据与约束，再生成可下载的封存库和可回退的通道履历。

## 启动

在项目根目录运行 `python3 -m tenontrace`，浏览器访问 `http://127.0.0.1:8736`。需要 Python 3.11 以上、SQLite 3.37 以上和 Python `sqlite3` 的序列化接口。运行使用标准库，零外部服务。`--port` 指定本机端口，`--state /绝对路径/control.sqlite` 指定控制库路径，默认位置为 `.tenon-state/control.sqlite`。控制库使用 SQLite WAL，保存目录、计划、制品和通道履历。备份运行中的控制库请使用 SQLite 备份接口，停机时先完成检查点。

## 从样例完成一次切换

1. 点击「载入锭样示例」。工作台登记 3 张关联源表和 10 行数据，填入迁移计划。展开来源表可查看复合主键、外键和样本行，也可下载原始快照。
2. 点击「冻结计划」并查看影响，再点「运行演练」。样例把 `mass_text` 转为 `mass_mg`，保留复合外键、部分空引用和二进制涂层值。通过凭证列出 3 张目标表的行数和指纹。
3. 选择通过凭证并点击「封存此候选」。下载结果为独立 SQLite 数据库，`cast_piece` 表的 `mass_mg` 合计应为 3840。重跑同一计划或修改草稿后冻结另一份计划，可比较两份通过凭证。
4. 输入 `pilot` 开通通道，选择封存候选并切换。页面从第 0 代更新到第 1 代，当前镜像变为候选。点击「回退前驱」，第 2 代恢复来源，历史保留两条变化。通道面板还可配置跨代恢复窗口的代数与候选口径，在「跨代恢复预览」里选择更早的目标代执行恢复，履历表会显示每次恢复跨越了哪些代。

## 自带 SQLite 快照

使用已经独立导出的回滚日志格式文件，单份至多 8 MiB、24 张表、每表 32 列和总计 30,000 行。表与列使用小写 ASCII 标识符，每张表有显式且无空值的主键。允许普通索引、表达式索引和部分索引作为源目录事实。工作台拒绝视图、触发器、虚拟表、生成列和带 WAL 文件头的快照。单个参与投影或样本展示的文本或二进制值限 256 KiB。目标候选限 8 MiB。数据库操作有 SQLite 指令预算。

计划 JSON 的 `source` 是当前来源摘要，`title` 是标题，`targets` 列出要重建的表，`omit` 显式列出要舍弃的源表。每个目标指定 `name`、`source`、`columns`、有序 `key`，可选 `indexes` 和 `foreign`。目标列指定 `name`、`kind`、`from` 和可选的 `required`。`kind` 支持 `INTEGER`、`REAL`、`TEXT`、`BLOB` 和 `ANY`。投影接受 `{"column":"源列","cast":"规则"}` 或 `{"literal":值}`。规则为 `keep`、`integer_text`、`text_integer`、`integer_real`。`text_integer` 只接受规范十进制写法，`integer_real` 要求可精确表示。键和必填列分别检查空值。外键按列顺序匹配目标主键或声明的唯一索引。目标表使用 STRICT 和 WITHOUT ROWID，缺省排序为 BINARY，缺省引用动作为 NO ACTION。计划只采用显式声明的目标约束。应用依赖的旧默认值、触发行为或引用动作需在外部另行评估。

## 接口

| 操作 | HTTP |
| --- | --- |
| 工作区、样例 | `GET /api/workspace`，`POST /api/example` |
| 上传、目录、样本、原始镜像 | `POST /api/cartridges`，`GET /api/cartridges/{摘要}` 及其 `/rows/{表名}` 和 `/image` |
| 冻结、查询、演练 | `POST /api/blueprints`，`GET /api/blueprints/{编号}`，`POST /api/blueprints/{编号}/rehearse` |
| 凭证、对照、封存 | `GET /api/rehearsals/{编号}`，`GET /api/rehearsals/compare?left=1&right=2`，`POST /api/rehearsals/{编号}/seal` |
| 封存凭证和候选下载 | `GET /api/imprints/{编号}` 及其 `/image` |
| 通道、切换、回退、跨代恢复 | `POST /api/lanes`，`GET /api/lanes/{名称}` 及其 `/image`，`POST /api/lanes/{名称}/activate`、`/rollback`、`/rebase`、`/restore` 或 `/window` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，可选 `window_depth`（1 到 100，默认 4）与 `window_policy`（`lineage` 或 `history`，默认 `lineage`）；切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

### 可配置的跨代恢复窗口

通道的每次切换、回退、换来源和恢复都作为一个不可变事件代保存。跨代恢复不再只能退回最近前驱，而是按通道自己的窗口配置挑选更早的目标：

- `window_depth` 限定只考虑最近 N 个事件代，窗口外的目标一律拒绝（`outside_window`，409）。
- `window_policy=lineage`（已批准的同源范围，默认）：只放行来源批次等于通道当前 `origin` 的目标；来自另一批库的旧候选即使曾在本通道生效，也会在预览里标为 `outside_lineage`，执行时返回 409。
- `window_policy=history`（曾经生效的顺序）：按事件代由近及远放行窗口内全部目标，包括后来换来源之前的旧批次镜像。
- `POST /api/lanes/{名称}/window` 接收 `window_depth` 和/或 `window_policy` 调整配置；`POST /api/lanes/{名称}/restore` 接收当前 `generation` 与 `target_generation`。恢复在写入事务内重新计算窗口与同源资格，代数过期返回 `stale_generation`（409），因此切换、回退交错时无法凭过期历史视图越权恢复。
- `POST /api/lanes/{名称}/rebase` 仅在通道处于原始镜像（`active == origin`）时允许，把通道改挂另一批来源库，事件记录旧来源摘要 `origin_snapshot`；回退前驱仍沿保存的前驱链工作。
- 恢复事件的 `note` 记录所选口径、目标代、本次跨越的代数 `crossed_generations` 与目标来源批次，通道页面的履历表直接展示跨越了哪些代。`GET /api/lanes/{名称}` 的 `window` 字段给出当前预览（窗口代数、可用目标、被口径拒绝的候选）。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`python3 -m examples.walkthrough recovery` 在四代以上的履历上演练跨代恢复：覆盖同源旧候选、回到原始镜像后换来源批次、同源口径拒绝另一批库候选、切换为生效顺序口径后恢复旧批次，以及窗口外与过期代数的拒绝。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
