# 榫谱 TenonTrace

榫谱是一个在浏览器里演练 SQLite 模式迁移的工作台。它把目标结构和列投影绑定到冻结的来源镜像，重建独立候选，校验数据与约束，再生成可下载的封存库和可回退的通道履历。

## 启动

在项目根目录运行 `python3 -m tenontrace`，浏览器访问 `http://127.0.0.1:8736`。需要 Python 3.11 以上、SQLite 3.37 以上和 Python `sqlite3` 的序列化接口。运行使用标准库，零外部服务。`--port` 指定本机端口，`--state /绝对路径/control.sqlite` 指定控制库路径，默认位置为 `.tenon-state/control.sqlite`。控制库使用 SQLite WAL，保存目录、计划、制品和通道履历。备份运行中的控制库请使用 SQLite 备份接口，停机时先完成检查点。

## 从样例完成一次切换

1. 点击「载入锭样示例」。工作台登记 3 张关联源表和 10 行数据，填入迁移计划。展开来源表可查看复合主键、外键和样本行，也可下载原始快照。
2. 点击「冻结计划」并查看影响，再点「运行演练」。样例把 `mass_text` 转为 `mass_mg`，保留复合外键、部分空引用和二进制涂层值。通过凭证列出 3 张目标表的行数和指纹。
3. 选择通过凭证并点击「封存此候选」。下载结果为独立 SQLite 数据库，`cast_piece` 表的 `mass_mg` 合计应为 3840。重跑同一计划或修改草稿后冻结另一份计划，可比较两份通过凭证。
4. 输入 `pilot` 开通通道，选择封存候选并切换。页面从第 0 代更新到第 1 代，当前镜像变为候选。点击「回退前驱」，第 2 代恢复来源，历史保留两条变化。
5. 点击「核对下载」按封存凭证核对字节、结构和重读指纹；若隔离了损坏件，可点「从计划重建」从冻结计划恢复，页面显示旧引用与通道的处置意见。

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
| 审计、重建与修复 | `POST /api/imprints/{编号}/repair`（可选 `page_size`），`GET /api/imprints/{编号}/repair/image` 及 `/repair/history` |
| 通道、切换、回退 | `POST /api/lanes`，`GET /api/lanes/{名称}` 及其 `/image`，`POST /api/lanes/{名称}/activate` 或 `/rollback` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 审计封存制品

封存候选的下载不再直接送出存储字节。每次 `GET /api/imprints/{编号}/image` 都会在计划、来源和封存凭证的约束下核对：字节摘要、页长度与文件头声明的页数、结构（列、键、索引、外键是否与计划一致）以及逐表重读内容指纹。任一不符即按损坏件隔离，返回 409 并在 `details` 内给出实际读回的摘要、字节数、`readable`、逐条 `findings` 和处置意见，同时在控制库的 `audit_event` 留痕。

损坏形态可区分：被截短的文件长度不是整页整数倍且通常无法解析；能打开但内容被替换的文件可读且常在 `readback_mismatch` 暴露。`POST /api/imprints/{编号}/repair` 从冻结计划与已登记来源重建候选，重读并与封存凭证逐表对照：

- 重建字节与封存摘要相同：`status` 为 `restored`，写回原摘要并标记原下载引用 `usable`。
- 语义相同但字节不同（例如以 `page_size` 重建）：`status` 为 `repaired`，`outcome` 为 `equivalent_new_bytes`，修复摘要单独保存，旧封存摘要的下载引用标为 `void`，说明文字指出改用修复摘要交付。
- 内容与凭证不符：`repair_diverged` 拒绝替换。
- 来源或计划损坏导致重建失败：`rebuild_failed`，保留失败阶段与错误 `evidence`，原引用作废。

`disposition.lanes` 按通道当前状态给出处置：当前指针指向损坏件时先回退前驱再以修复件重新切换；损坏件只出现在历史事件时保留历史且不回拨代数；未引用时无需处置。`GET /api/imprints/{编号}/repair/history` 返回每一次核对、隔离、重建和修复及其实际读回摘要。

`python3 -m examples.audit` 在隔离控制库副本中演示上述全部路径：截短镜像、可打开但内容变过的镜像、重建得到相同字节、重建得到不同字节，以及因来源损坏而重建失败的情形。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`python3 -m examples.audit` 在隔离控制库副本中审计损坏的封存制品并演示重建成功与失败路径。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
