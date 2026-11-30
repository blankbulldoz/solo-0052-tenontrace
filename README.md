# 榫谱 TenonTrace

榫谱是一个在浏览器里演练 SQLite 模式迁移的工作台。它把目标结构和列投影绑定到冻结的来源镜像，重建独立候选，校验数据与约束，再生成可下载的封存库和可回退的通道履历。

## 启动

在项目根目录运行 `python3 -m tenontrace`，浏览器访问 `http://127.0.0.1:8736`。需要 Python 3.11 以上、SQLite 3.37 以上和 Python `sqlite3` 的序列化接口。运行使用标准库，零外部服务。`--port` 指定本机端口，`--state /绝对路径/control.sqlite` 指定控制库路径，默认位置为 `.tenon-state/control.sqlite`。控制库使用 SQLite WAL，保存目录、计划、制品和通道履历。备份运行中的控制库请使用 SQLite 备份接口，停机时先完成检查点。

## 从样例完成一次切换

1. 点击「载入锭样示例」。工作台登记 3 张关联源表和 10 行数据，填入迁移计划。展开来源表可查看复合主键、外键和样本行，也可下载原始快照。
2. 点击「冻结计划」并查看影响，再点「运行演练」。样例把 `mass_text` 转为 `mass_mg`，保留复合外键、部分空引用和二进制涂层值。通过凭证列出 3 张目标表的行数和指纹。
3. 选择通过凭证并点击「封存此候选」。下载结果为独立 SQLite 数据库，`cast_piece` 表的 `mass_mg` 合计应为 3840。重跑同一计划或修改草稿后冻结另一份计划，可比较两份通过凭证。
4. 输入 `pilot` 开通通道，选择封存候选并切换。页面从第 0 代更新到第 1 代，当前镜像变为候选。点击「回退前驱」，第 2 代恢复来源，历史保留两条变化。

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
| 兼容窗口 | `POST /api/windows`，`GET /api/windows/{名称}` 及其 `/image?kind=working\|clean\|audit`，`POST /api/windows/{名称}/legacy`、`/new` 或 `/close` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 两天切换期的兼容窗口

旧收料程序按文本写重量（源列 `mass_text`），新程序按整数写重量（目标列 `mass_mg`）。兼容窗口把两套写接口接到同一份工作镜像上，用于两天切换窗口内的并行运行。

1. **开启**：先冻结合同、演练并封存，再 `POST /api/windows`，提交 `name`、`blueprint` 和该蓝图自己的通过 `imprint`。窗口在封存镜像的工作副本上追加账本表（`window_row_state`、`window_ledger`、`window_quarantine`）和两个读法视图：`cast_piece_new_view` 读整数列，`cast_piece_legacy_view` 把同一整数列投影回文本重量。
2. **试写**：`POST /api/windows/{名称}/legacy` 与 `/new` 接收同一契约 `{"action":"upsert|delete","table":"cast_piece","key":{...},"fields":{...},"expected_generation":N}`。旧侧在 `fields.mass_text` 写文本，对译为整数落库；新侧在 `fields.mass_mg` 写整数，反向对译为文本。每次提交返回带前后镜像摘要的凭证，解释关系（外键）与金额（整数/文本对译）的一致性；同代并发以 `expected_generation` 乐观锁裁决，冲突返回 409。
3. **冲突与归宿**：双方先后改同一行按提交序号后写覆盖，`window_row_state` 记录最后写入侧与双方重量；一方删除另一方再写会复活墓碑行。违反目标外键或唯一约束的提交整体回滚（409）。无法对译的值（如 `"12.5"`、非规范写法）不进目标表，写入控制库与审计镜像的隔离表并返回 `quarantined` 凭证。
4. **关闭与复验**：`POST /api/windows/{名称}/close` 重建只含合同目标表的干净镜像，逐行复验 STRICT 存储类型、必填非空、整数↔文本重量往返对译，并执行 `integrity_check` 与 `foreign_key_check`。干净镜像没有账本表和视图，可直接作为退出后的目标库；带完整账本的审计镜像仍可通过 `kind=audit` 下载。关闭后所有写接口返回 409。

`python3 -m examples.walkthrough open_window_flow` 演示开启与起点一致性，`window_write_flow` 演示两套写法、并发裁决、删除/复活、外键回滚与隔离归宿，`window_close_flow` 证明关闭后的干净库满足外键和已批准的投影合同。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`open_window_flow`、`window_write_flow`、`window_close_flow` 覆盖兼容窗口的开启、双写与关闭复验。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
