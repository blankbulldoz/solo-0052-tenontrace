"""封存用例编排：校验演练凭证后把证书登记进制品库。

本层不直接打开控制库连接。演练与镜像的读取各自独立（Artifacts 方法
自含事务，制品只增不改，读到即有效）；证书写入是 Artifacts 的单个
写事务，重复封存幂等汇合。
"""
from .errors import require
from .wire import digest, encode


def seal(store, rehearsal):
    entry = store.artifacts.rehearsal(rehearsal)
    receipt = entry["receipt"]
    require(receipt["status"] == "passed" and entry["candidate"] == receipt["candidate"],
            "seal_blocked", "只有通过的演练可以封存。")
    candidate = receipt["candidate"]
    store.artifacts.image(candidate)
    certificate = {"format": 1, "rehearsal": rehearsal, "blueprint": entry["blueprint"], **receipt}
    certificate["certificate_sha256"] = digest(encode(certificate).encode())
    return store.artifacts.add_imprint(rehearsal, candidate, certificate)
