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

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 跨运行时演练矩阵

`examples/matrix.py` 把同一份迁移合同同时放到多个样本和多个运行时上跑。每个
格子（样本 × 运行时）只能是四类结论之一，报告写明是哪一类及原因：

| 结论 | 含义 |
| --- | --- |
| `passed` | 样本满足合同，运行时建得出结构，逐表内容指纹与其他格一致 |
| `sample_blocked` | 样本或冻结计划不满足合同，例如缺列、缺表、来源含生成列 |
| `runtime_blocked` | 运行时不支持计划显式要求的 SQLite 能力（如 `unistr()`） |
| `divergent` | 结构建成、投影成功，但至少一张目标表的内容指纹与其他格不同 |

```sh
python3 -m examples.matrix samples
python3 -m examples.matrix capabilities --python /path/to/other/python
python3 -m examples.matrix matrix --runtime local --runtime /path/to/other/python --out /tmp/matrix
python3 -m examples.matrix inspect --matrix /tmp/matrix/matrix.json
```

每格都由目标解释器在自己的子进程里执行，所以两套 Python 所带的 SQLite 是真正
的并排行。矩阵写出 `matrix.json` 与逐格 `evidence/<样本>@<运行时>.json`，其中
同时保存来源摘要、目录、计划摘要、运行时画像（Python/SQLite 版本、`sqlite_source_id`、
能力探测、编译项）和逐表行数与内容指纹。任何一格都可以单独重跑：

```sh
python3 -m examples.matrix run --sample generated_target --out /tmp/cell
```

单独重跑只写出该格证据；把它的 `content_sha256` 与 `matrix.json` 中同一格的记录
对读，即可确认重跑是否复现。矩阵在任一格与样本声明期望不符时返回非零退出码。

内置样本覆盖：`ingot`（通用通过）、`missing_column`（缺字段）、`generated_source`
（来源含生成列）、`unistr_index`（3.50 起才有的 `unistr()`，旧运行时建表失败）
与 `generated_target`（目标 `round()` 生成列，旧版按十进制近似、新版按最短往返舍入，导致数据分叉）。
期望结论按能力而不是版本号声明，因此换用任意解释器都成立。

计划 JSON 因此多了三个可选项，与原有字段同构、缺省时不改变 DDL：

- 目标列 `check`：列级谓词，如 `"check": "unistr(\"label\") IS NOT NULL"`；
- 目标索引 `expression`：以表达式建索引，如 `"expression": "unistr(\"label\")"`；
- 目标列投影 `{"generated": "round(\"mass_mg\" / 1000.0, 2)"}`：STORED 生成列，
  由 SQLite 在写入时求值，不参与 INSERT，也不能作为目标主键。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。`python3 -m examples.matrix matrix` 跑完整的跨运行时矩阵。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
