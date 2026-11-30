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
| 离线抽查导出 | `POST /api/imprints/{编号}/spotcheck` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 离线抽查

总部在附件受限的情况下，只需要带走指定炉格的父子行材料。抽查从**封存时固定的证据**出发，不依赖工作台或控制库：

1. 对某个封存编号调用 `POST /api/imprints/{编号}/spotcheck`，请求体给出根表 `root_table` 和根表复合键清单 `keys`，例如 `{"root_table":"heat_cell","keys":[["r04",3],["s12",4]]}`。同一份封存可以在不同日子用不同复合键反复抽查，每次得到独立的 JSON 抽查包。
2. 抽查范围是请求根键沿声明外键可达的全部父子行；外键列为 NULL 的行不可达，因此不会进入范围。包里每张表只携带范围内的完整行（含 BLOB 与部分 NULL 列），但附带该表在封存候选中的**全部行哈希**、范围哈希和表结构定义。
3. 审核端只收到相关父子行，仍可凭封存凭证中的 `content_sha256`、`rows`、`schema_sha256` 重算并证明：每个收到的行都属于原候选（成员性），且该范围没有漏掉检测行（范围完整性 + 外键闭包）。

离线核验只需标准库，读取抽查包文件本身：

```
python3 -m tenontrace.spotcheck_cli verify 抽查包.json
python3 -m tenontrace.spotcheck_cli verify 抽查包.json --json
```

通过时退出码为 0，失败为 1。两类常见破坏会被区分：

- 删掉范围内的子行：核验报 `scope_missing`（范围声明了该行，但审核端收不到对应封存行）。
- 把某个子行换成别的炉格的同类型值或改写取值：核验报 `row_unknown`（重算的行哈希不在封存行哈希集合内），若同时破坏外键闭包还会报 `scope_closure`。

`python3 -m examples.walkthrough spotcheck` 用含多个炉格、部分 NULL 外键和 BLOB 的样例候选，演示同一封存的两次抽查、删除子行与替换取值两种失败，并直接调用离线命令行核验。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`python3 -m examples.walkthrough spotcheck` 演示同一封存两次离线抽查，以及删除子行与替换取值的两类核验失败。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
