"""工作台状态库门面：组合制品登记处与通道台账。

事务归属一览（规则详述见 artifacts.py 与 ledger.py 的模块说明）：
- store.artifacts.*  制品读写；每个方法自成一个事务（制品只增不改）。
- store.ledger.*     通道命令；每条命令一个写事务（读-改-写同生共死）。
- store.overview()   跨域总览；在单个只读事务内拼装两域清单。
"""
from .artifacts import Artifacts, artifact_lists
from .ledger import LaneLedger, lane_list


class Store:
    def __init__(self, control):
        self.control = control
        self.artifacts = Artifacts(control)
        self.ledger = LaneLedger(control)

    def overview(self):
        with self.control.read() as db:
            return {**artifact_lists(db), "lanes": lane_list(db)}
