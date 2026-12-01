"""SQLite 运行时与格子结论的事实层。

一次演练矩阵要回答三个彼此独立的问题，任何一格都必须落在这四类之一：

* 样本是否满足合同（``sample_blocked``，例如缺列、缺表、唯一性冲突）；
* 运行时是否具备建出目标结构、执行计划所需的能力（``runtime_blocked``）；
* 结构建成、数据也投影成功之后，结果是否与其他运行时逐表一致（``divergent``）。

能力不写成版本号常量：同一个版本号可能启用或关闭不同编译选项，因此矩阵按
「实际执行这条 SQL 能否成功」来探测。探测只读、在内存库内进行，不接触控制库。
"""
import sqlite3

from .engine import image_connection

# 每个能力给出一条与真实迁移计划同形的探测语句。``probe`` 接收连接，返回布尔。
CAPABILITIES = {
    # 3.50.0 起的字符串函数；旧版本在建带此类 CHECK 或表达式索引的表时立即报错。
    "unistr": lambda db: db.execute("SELECT unistr('\\u0041')").fetchone()[0] == "A",
    # 3.43.0 起；常被当作字节长度检查。
    "octet_length": lambda db: db.execute("SELECT octet_length('é')").fetchone()[0] == 2,
    # 3.44.0 起；NULL 会被跳过。
    "concat": lambda db: db.execute("SELECT concat('a', NULL, 'b')").fetchone()[0] == "ab",
    # round() 的浮点舍入并非各版本一致（旧版按十进制近似、新版按最短往返）；
    # 取一个在该分界上可观察的输入。
    "round_half_even": lambda db: db.execute("SELECT round(585 * 0.001, 2)").fetchone()[0] == 0.58,
}

_RUNTIME_CACHE = None


class RuntimeCapability:
    """本进程所绑定 SQLite 的运行时画像：版本、来源标识、已探测能力。"""

    def __init__(self):
        with image_connection() as connection:
            self.version = sqlite3.sqlite_version
            self.version_info = sqlite3.sqlite_version_info
            self.source_id = connection.execute("SELECT sqlite_source_id()").fetchone()[0]
            self.capabilities = {}
            for name, probe in CAPABILITIES.items():
                try:
                    self.capabilities[name] = bool(probe(connection))
                except sqlite3.DatabaseError:
                    self.capabilities[name] = False
            self.compile_options = sorted(
                row[0] for row in connection.execute("PRAGMA compile_options")
                if row[0].startswith(("ENABLE_", "OMIT_")))

    def has(self, capability):
        return self.capabilities.get(capability, False)

    def as_json(self):
        return {"sqlite": self.version, "sqlite_version_info": list(self.version_info),
                "sqlite_source_id": self.source_id, "capabilities": dict(self.capabilities),
                "compile_options": list(self.compile_options)}


def runtime():
    """进程内只探测一次；探测语句都是纯函数，结果对整次矩阵运行稳定。"""
    global _RUNTIME_CACHE
    if _RUNTIME_CACHE is None:
        _RUNTIME_CACHE = RuntimeCapability()
    return _RUNTIME_CACHE


# 演练错误码 → 结论。``runtime_feature`` 由 DDL 层在「引擎不认识该函数/语法」时给出。
RUNTIME_CODES = {"runtime_feature", "sqlite_capability", "sqlite_image", "sqlite_budget"}


def classify(exc):
    """把演练阶段的 DomainError 映射成 passed/sample_blocked/runtime_blocked。

    只有错误码表明「SQLite 引擎拒绝或无法完成」时才算运行时不足；其余
    （唯一性、类型不符、必填为空、引用缺失）都是样本或计划自身的问题。
    """
    return "runtime_blocked" if exc.code in RUNTIME_CODES else "sample_blocked"
