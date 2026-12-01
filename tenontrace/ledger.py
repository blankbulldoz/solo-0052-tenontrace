"""通道台账：lane 与 lane_event 两张表。

lane 行的 active/generation/head 会被 UPDATE，lane_event 只追加，且两者
必须互相印证（head 指向最后一条事件，active 等于其 after），因此事务
归属规则是：

- 每条通道命令（开通、切换、回退）整体放进同一个 write() 事务：读取
  当前指针、校验代数、追加事件、移动指针，四者同生共死。BEGIN
  IMMEDIATE 让并发命令在进入事务时就排队，杜绝两笔同代命令各自读到
  旧指针后分叉历史；任一校验失败即整体回滚，不留半截事件。
- 命令依赖的制品事实（封存凭证、镜像摘要）由用例层在事务外从
  Artifacts 读取：制品只增不改，读到即永远有效，无需纳入通道写事务，
  写事务因此保持最短。
- 履历查询是只读快照，自成一个 read() 事务。

模块级函数以 db 为第一参数，只能在调用方已持有的事务内调用，自身不
决定事务边界。
"""
from .bounds import MAX_LIST
from .errors import DomainError, require
from .records import wanted


def lane_record(db, lane):
    """读取通道当前指针；须在调用方持有的事务内调用。"""
    return wanted(db, "SELECT * FROM lane WHERE name=?", (lane,))


def check_generation(current, expected):
    if current["generation"] != expected:
        raise DomainError("stale_generation", "通道代数已变化，请重新核对指针。", status=409,
                          details={"current": current["generation"], "active": current["active"]})


def append_event(db, current, action, after, imprint):
    """追加通道事件；须在调用方持有的写事务内调用。"""
    return db.execute(
        "INSERT INTO lane_event(lane,generation,action,before,after,imprint,previous_head) VALUES (?,?,?,?,?,?,?)",
        (current["name"], current["generation"] + 1, action, current["active"], after, imprint, current["head"]),
    ).lastrowid


def lane_list(db):
    """工作台总览的通道清单；须在调用方持有的只读事务内调用。"""
    return [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))]


class LaneLedger:
    """通道命令的唯一写入口；每个公开方法即一个完整事务。"""

    def __init__(self, control):
        self.control = control

    def open_lane(self, lane, origin):
        with self.control.write() as db:
            inserted = db.execute("INSERT OR IGNORE INTO lane(name,origin,active) VALUES (?,?,?)", (lane, origin, origin))
            if not inserted.rowcount:
                raise DomainError("lane_exists", "通道已经存在。", status=409)
            return lane_record(db, lane)

    def activate(self, lane, expected, imprint, source, candidate):
        with self.control.write() as db:
            current = lane_record(db, lane)
            check_generation(current, expected)
            if current["active"] != source:
                raise DomainError("wrong_predecessor", "候选的来源与通道当前指针不同。", status=409,
                                  details={"active": current["active"], "source": source})
            require(current["active"] != candidate, "unchanged", "候选与当前镜像相同，无需切换。")
            head = append_event(db, current, "activate", candidate, imprint)
            db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?", (candidate, head, lane))
            return lane_record(db, lane)

    def rollback(self, lane, expected):
        with self.control.write() as db:
            current = lane_record(db, lane)
            check_generation(current, expected)
            if current["head"] is None:
                raise DomainError("no_predecessor", "通道已经处于原始镜像。", status=409)
            head = wanted(db, "SELECT * FROM lane_event WHERE id=? AND lane=?", (current["head"], lane))
            append_event(db, current, "rollback", head["before"], head["imprint"])
            db.execute("UPDATE lane SET active=?,generation=generation+1,head=? WHERE name=?",
                       (head["before"], head["previous_head"], lane))
            return lane_record(db, lane)

    def history(self, lane):
        with self.control.read() as db:
            current = lane_record(db, lane)
            events = [dict(row) for row in db.execute("SELECT * FROM lane_event WHERE lane=? ORDER BY generation DESC LIMIT ?",
                                                      (lane, MAX_LIST))]
            return {"lane": current, "events": events, "truncated": current["generation"] > MAX_LIST}
