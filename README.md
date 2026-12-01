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

计划 JSON 的 `source` 是当前来源摘要，`title` 是标题，`targets` 列出要重建的表，`omit` 显式列出要舍弃的源表。每个目标指定 `name`、`source`、`columns`、有序 `key`，可选 `indexes` 和 `foreign`。目标列指定 `name`、`kind`、`from` 和可选的 `required`。`kind` 支持 `INTEGER`、`REAL`、`TEXT`、`BLOB` 和 `ANY`。投影接受 `{"column":"源列","cast":"规则"}`、`{"column":"源列","cast":"规则","fill":{...}}` 或 `{"literal":值}`。规则为 `keep`、`integer_text`、`text_integer`、`integer_real`。`text_integer` 只接受规范十进制写法，`integer_real` 要求可精确表示。键和必填列分别检查空值。外键按列顺序匹配目标主键或声明的唯一索引。目标表使用 STRICT 和 WITHOUT ROWID，缺省排序为 BINARY，缺省引用动作为 NO ACTION。计划只采用显式声明的目标约束。应用依赖的旧默认值、触发行为或引用动作需在外部另行评估。

### 按炉格回填

计划顶层可带 `references`，把一组参考值按名称登记：

```json
"references": {"old_scale": {"key": ["cell", "epoch"], "entries": [
  {"cell": "r04", "epoch": 4, "value": 1500, "markers": ["   "]}
]}}
```

`key` 是参考值键的源列，`entries` 每项给出该键的 `value` 和可选 `markers`（该炉格旧秤的空读数标记）。同一组内键不得重复，`value` 与键必须是与目标列存储类型相容的非空标量。列的 `fill` 写成 `{"reference":"old_scale","unresolved":"block"}`，可选 `when`：

- `when` 为缺省的 `null_or_marker` 时，源值为 `NULL` 或文本正好等于该炉格某个标记才触发回填；合法零值 `0` 或 `"0"` 照常走 `cast`，不会被当作缺测。
- `when` 为 `null` 时只把 `NULL` 视作缺测，标记文本仍交给 `cast` 判定（通常是阻塞）。
- 命中的炉格采用该键的 `value`，值仍经过存储类型检查。
- 未命中时，`unresolved` 为 `block` 使该行阻塞演练（`fill_missing`，带炉格键）；为 `blank` 则按业务接受留空，写入 `NULL`，并要求该列非 `required`、非键。

演练凭证的每张目标表在存在回填时多出 `fills`：按目标列记录 `kept`（保持原值）、`filled`（按炉格补值）、`blank`（接受留空）的行数，以及按炉格汇总的 `basis`（键、采用的 `value`、补值行数和其中由空读数标记触发的行数）与 `accepted_blank`（缺依据而留空的键）。`GET /api/rehearsals/{编号}/fills` 逐条列出。父子表可引用同一组 `references`，交叉核对时两侧采用同一批补值。回填规则随计划冻结进控制库，重跑与改稿另存新计划后，原冻结方案的候选和封存凭证仍可复查；封存凭证 `certificate.plan` 内嵌冻结时的完整计划。

## 接口

| 操作 | HTTP |
| --- | --- |
| 工作区、样例 | `GET /api/workspace`，`POST /api/example`，`POST /api/example/backfill`（可选 `unresolved`） |
| 上传、目录、样本、原始镜像 | `POST /api/cartridges`，`GET /api/cartridges/{摘要}` 及其 `/rows/{表名}` 和 `/image` |
| 冻结、查询、演练 | `POST /api/blueprints`，`GET /api/blueprints/{编号}`，`POST /api/blueprints/{编号}/rehearse` |
| 凭证、回填依据、对照、封存 | `GET /api/rehearsals/{编号}`，其 `/fills`，`GET /api/rehearsals/compare?left=1&right=2`，`POST /api/rehearsals/{编号}/seal` |
| 封存凭证和候选下载 | `GET /api/imprints/{编号}` 及其 `/image` |
| 通道、切换、回退 | `POST /api/lanes`，`GET /api/lanes/{名称}` 及其 `/image`，`POST /api/lanes/{名称}/activate` 或 `/rollback` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、演练和封存接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough backfill` 用旧铸样库演练回填：明确缺测按炉格补值、合法零值保持不变、旧秤空读数按标记补值、缺少炉格补值的行按 `block` 阻塞或按 `blank` 留空，并核对父子表采用同一批补值、重跑一致、改稿另存新计划后原冻结方案与封存凭证仍可复查。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
