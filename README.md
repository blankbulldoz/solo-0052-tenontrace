# 榫谱 TenonTrace

榫谱是一个在浏览器里演练 SQLite 模式迁移的工作台。它把目标结构和列投影绑定到冻结的来源镜像，重建独立候选，校验数据与约束，再生成可下载的封存库和可回退的通道履历。

## 启动

在项目根目录运行 `python3 -m tenontrace`，浏览器访问 `http://127.0.0.1:8736`。需要 Python 3.11 以上、SQLite 3.37 以上和 Python `sqlite3` 的序列化接口。运行使用标准库，零外部服务。`--port` 指定本机端口，`--state /绝对路径/control.sqlite` 指定控制库路径，默认位置为 `.tenon-state/control.sqlite`。控制库使用 SQLite WAL，保存目录、计划、制品和通道履历。备份运行中的控制库请使用 SQLite 备份接口，停机时先完成检查点。

## 从样例完成一次切换

1. 点击「载入锭样示例」。工作台登记 3 张关联源表和 10 行数据，填入迁移计划。展开来源表可查看复合主键、外键和样本行，也可下载原始快照。
2. 点击「冻结计划」并查看影响，再点「运行演练」。样例把 `mass_text` 转为 `mass_mg`，保留复合外键、部分空引用和二进制涂层值。通过凭证列出 3 张目标表的行数和指纹。
3. 选择通过凭证并点击「封存此候选」。下载结果为独立 SQLite 数据库，`cast_piece` 表的 `mass_mg` 合计应为 3840。重跑同一计划或修改草稿后冻结另一份计划，可比较两份通过凭证。
4. 输入 `pilot` 开通通道，选择封存候选并切换。页面从第 0 代更新到第 1 代，当前镜像变为候选。点击「回退前驱」，第 2 代恢复来源，历史保留两条变化。

## 按范围拆片交付

封存之后可以按目标主键前缀把候选切成若干独立 SQLite 文件，值班同事每次只装载其中一片。在「分片交付」面板填入范围键（例如 `cell`），点「按范围发片」；也可以调用 `POST /api/shard-sets`，正文为 `{"imprint": 编号, "key": ["cell"]}`，`width` 可选，用来只取键的前几列。

- 每片是独立可查的 SQLite 文件：目标表结构和索引照候选重建，另带 `_tenon_shard`（说明）、`_tenon_row`（逐行归属）和 `_tenon_reference`（引用依据）。省略 `key` 时取计划中第一张目标表的主键首列。
- 归属规则：主键以范围键开头的表按自身键值归片；其余表沿声明的外键跟随父行。找不到父行的行（例如复合外键含空值）进入无范围兜底片，在清单里显示为 `null`。
- 跨片仍被引用的父行会复制进引用它的片，`_tenon_row.role` 为 `copy` 并写明 `origin_shard`；主记录留在归属片，`role` 为 `owned`。清单的 `primary_index` 逐条列出「同一父键出现在多片」的主记录所在片与复制去向。
- `_tenon_reference.evidence` 逐条给出依据：`local` 表示父键就在本片，`external` 表示依据来自另一片的 `parent_shard`。
- 发片只读封存候选，不读通道；同一封存重复发片得到同一批字节和同一个交付编号。

核对有两层，都会给出 `status`（`complete` / `incomplete` / `extra` / `mismatch`）与逐项 `problems`：

- `GET /api/shard-sets/{编号}/verify` 用控制库里的原批核对整批，并重新从封存候选重算分片逐行比对。缺片时 `gap` 列出缺失分片、该片正本行数与内容指纹、其余片里靠它作证的复制行和外部引用，以及每张表的行数缺口。
- `POST /api/shard-sets/verify` 做离线核对，正文为 `{"manifest": {...}, "files": {"shard-000": "base64…"}}`，可选 `"candidate": "base64…"`。不接触控制库，适合交付人只拿清单和文件复核；给出候选字节时会重算归属，能发现清单本身被重签的情况。`GET /api/shard-sets/{编号}/package` 直接导出这种核对包。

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
| 通道、切换、回退 | `POST /api/lanes`，`GET /api/lanes/{名称}` 及其 `/image`，`POST /api/lanes/{名称}/activate` 或 `/rollback` |
| 分片交付 | `POST /api/shard-sets`，`GET /api/shard-sets/{编号}` 及其 `/verify`、`/package`、`/shards/{分片名}` |
| 离线核对 | `POST /api/shard-sets/verify` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`；离线核对包允许更大的请求体。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查；`node --check tenontrace/static/*.js` 检查前端模块语法。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`python3 -m examples.walkthrough shards` 按 `serial` 发片，复用同一交付批、整批核对、离线核对，并演示缺一片时的具体缺口；`python3 -m examples.walkthrough shards_cross` 按 `serial` 分片，展示同一父键在多片出现时哪片是主记录，以及 `_tenon_reference` 里的本地/外部依据。`shards` 和 `shards_cross` 也都登记在 `.project-runtime.json` 的工作流检查里。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
