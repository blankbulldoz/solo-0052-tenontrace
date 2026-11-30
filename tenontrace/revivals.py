"""逆向迁移服务入口：登记恢复计划、执行恢复、读取凭证与制品。"""
from .errors import DomainError
from .revival_engine import execute_revival
from .revival_plan import prepare_revival
from .wire import digest, encode


def register_revival(store, payload):
    plan, revival = prepare_revival(store, payload)
    return store.add_revival(revival)


def run_revival(store, identity):
    spec = store.revival(identity)
    if spec["receipt"] is not None:
        return spec  # 恢复计划不可变，重复执行返回同一凭证。
    try:
        return execute_revival(store, identity)
    except DomainError as exc:
        receipt = {"status": "blocked", "archive": spec["plan"]["archive"],
                   "current": spec["plan"]["current"], "blueprint": spec["plan"]["blueprint"],
                   "policy": spec["plan"]["policy"],
                   "plan_sha256": digest(encode(spec["plan"]).encode()),
                   "image": None, "error": {"stage": "revive", **exc.payload()}}
        return store.block_revival(identity, receipt)


def view(store, identity):
    return store.revival(identity)


def image_of(store, identity):
    spec = store.revival(identity)
    require_passed(spec)
    return spec["image"], store.image(spec["image"])


def require_passed(spec):
    if spec["receipt"] is None or spec["receipt"]["status"] != "passed":
        raise DomainError("revival_blocked", "恢复演练尚未通过，没有可下载的旧形状制品。", status=409)
