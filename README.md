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
| 双厂合并样例、冻结、演练 | `POST /api/merge/example`，`POST /api/merge/plans`，`POST /api/merge/plans/{编号}/rehearse` |
| 合并引用候选、封存、下载 | `GET /api/merge/rehearsals/{编号}` 及其 `/candidates`，`POST /api/merge/rehearsals/{编号}/seal`，`GET /api/merge/imprints/{编号}` 及其 `/image` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。

## 双厂合并投影

两个厂各带来一份 SQLite 快照时，工作台支持把两份来源并成一个目标库，计划同时绑定两个来源角色（`alpha`、`beta`），各自的 SHA-256 身份随计划、凭证和封存证书一并保留。合成样例里两厂都拥有炉格 `(A,1)`，目标炉格表用 `(mill, cell, slot)` 复合主键让两个 `(A,1)` 以不同 `mill` 共存；铸件表用 `mark` 区分三类引用：

- `local` 本厂引用：`ref_mill` 等于铸件本厂，在合并炉格里直接解析；
- `cross` 跨厂引用：`ref_mill` 指向另一厂，必须在另一厂炉格中命中真实存根，否则演练阻塞为 `missing_stub`；
- `legacy` 旧引用：没有厂标记（`ref_mill` 为空），无法自动判定，演练保持 `ambiguous` 并列出候选炉格，通过 `rehearse` 的 `adjudication`（`{铸件编号: 厂标记}`）裁决或继续留住后才能封存。

`GET /api/merge/rehearsals/{编号}/candidates` 把每条引用实际绑定到哪一行（`bound` 为目标炉格主键）、待裁决条目和缺失存根分开列出。封存门禁与单源演练一致：阻塞凭证（存根缺失、旧引用未裁决、重名目标主键冲突）不可封存，只有通过演练可封存且重复封存保持同一编号。`python3 -m examples.merge_walkthrough` 提供 `register`、`freeze`、`candidates`、`adjudicate`、`reverse`、`collision`、`missing`、`seal` 八个入口，分别演示来源登记与两厂 `(A,1)` 共存、覆盖两源的冻结（含来源顺序颠倒）、跨厂绑定查询、旧引用裁决、颠倒顺序后指纹一致仍可封存、重名目标冲突、跨厂存根缺失阻塞，以及封存门禁和两原库身份留存。
