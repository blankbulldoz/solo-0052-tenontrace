from .errors import require
from .shapes import object_fields

LAYERS = {"cell": "炉格", "plan": "整份计划"}
KINDS = {"field_values": "字段值", "rows": "关系行"}
LAYER_MESSAGE = {"cell": "损失超出炉格层预算。", "plan": "损失超出整份计划预算。"}


def cap(value):
    require(type(value) is int and 0 <= value < (1 << 63), "budget_cap", "预算上限须为非负整数。")
    return value


def layer_for(raw):
    object_fields(raw, ("field_values", "rows"))
    return {"field_values": cap(raw["field_values"]), "rows": cap(raw["rows"])}


def document_for(raw):
    object_fields(raw, ("cell", "plan"))
    return {"cell": layer_for(raw["cell"]), "plan": layer_for(raw["plan"])}


def set_budget(store, raw):
    return store.set_budget(document_for(raw))


def evaluate(document, ledger):
    violations = []
    for cell in ledger["cells"]:
        for kind in ("field_values", "rows"):
            if cell[kind] > document["cell"][kind]:
                violations.append({"layer": "cell", "table": cell["source"], "kind": kind,
                                   "actual": cell[kind], "cap": document["cell"][kind]})
    for kind in ("field_values", "rows"):
        if ledger["totals"][kind] > document["plan"][kind]:
            violations.append({"layer": "plan", "kind": kind,
                               "actual": ledger["totals"][kind], "cap": document["plan"][kind]})
    return {"within": not violations, "violations": violations}
