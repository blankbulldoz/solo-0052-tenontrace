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
| 演练前容量估算 | `POST /api/blueprints/{编号}/preflight`，演练接口可带 `disk_bytes` |
| 校准源库与试建 | `GET /api/capacity`，`POST /api/capacity/load`，`POST /api/capacity/calibrate` |
| 凭证、对照、封存 | `GET /api/rehearsals/{编号}`，`GET /api/rehearsals/compare?left=1&right=2`，`POST /api/rehearsals/{编号}/seal` |
| 封存凭证和候选下载 | `GET /api/imprints/{编号}` 及其 `/image` |
| 通道、切换、回退 | `POST /api/lanes`，`GET /api/lanes/{名称}` 及其 `/image`，`POST /api/lanes/{名称}/activate` 或 `/rollback` |

上传用 `application/vnd.sqlite3` 原始文件字节，其余写接口用 `application/json`。样例、封存与容量列表接受 `{}`。创建通道接收 `name` 和 `source`，切换接收 `generation` 和 `imprint`，回退接收 `generation`。通道代数冲突返回 409。演练阻塞也返回已保存的凭证，其 `receipt.status` 为 `blocked`，且 `candidate` 为空。历史、目录列表保留最近 100 条供工作台检索，记录编号及摘要的直接入口仍可访问。

## 盘上建库前的容量估算

演练前可选用临时盘预算（`disk_bytes`，整数字节）做一次容量检查。估算只读冻结来源和计划，不写候选：逐行按 SQLite 记录格式计算载荷，按页尺寸、局部载荷和溢出页规则推导 B 树页数，分别给出四项占用——来源副本、候选库、索引构建、写入日志。每项都有“按来源实际分布”的期望值和一个“每行都取最宽值”的上界；来源逐行投影不可用时只给上界，并标明依据不足的原因，不会给出看似精确的数字。

结果同时列出候选建库策略：页尺寸 4096/512、排序驻内存或落临时文件、DELETE/WAL 日志、索引先建或后建。判定分三级：`safe` 表示连上界也在盘内；`likely` 表示仅期望峰值留出 10% 余量；`none` 表示估算盘内跑不完。带 `disk_bytes` 调用演练时，容量检查在投影前执行；判为 `none` 或依据不足只登记 `stage` 为 `capacity` 的阻塞凭证，不写候选。

`POST /api/capacity/load` 用两种合成源库冻结计划：`blob` 为 BLOB 多而键少，`text` 为源体积相近但目标复合索引更多、文本更宽。`POST /api/capacity/calibrate` 在这两份源库上做实测校准：在受盘量约束的临时目录里真正建一次库，逐毫秒扫描目录并从进程临时文件取峰值。每个源库跑四个场景——宽裕盘、贴着上界的紧凑盘、缩小排序缓存逼出索引构建临时文件的小缓存盘、必然失败的不足盘——报告期望值与上界的误差、上界是否成立，以及盘不足时是否确实失败。

校准的观察值：期望峰值与实测偏差通常在 3% 以内，上界在全部场景成立；盘不足的场景全部按预期失败。估算的已知边界：页利用率系数来自本机小体量试建，不同 SQLite 构建或文件系统可能有几个百分点偏差；排序临时文件存活很短，1 毫秒采样可能只捕到写入中的大小，所以只校验“实测不超过上界”；WAL 峰值取决于检查点时机，表中给出的是不检查点的上界；来源只读挂载时可省去来源副本一项。

## 复现与边界

`python3 -m compileall -q tenontrace examples` 编译检查。运行 `python3 -m examples.walkthrough rehearse` 可观察通过结果、转换错误、目标唯一性冲突和实际外键失败。`python3 -m examples.walkthrough history` 驱动两次并发切换请求、回退并重启服务查看持久化履历。其他演示入口见 `.project-runtime.json`。这些操作都在临时控制库中运行。自动化测试套件延后。
