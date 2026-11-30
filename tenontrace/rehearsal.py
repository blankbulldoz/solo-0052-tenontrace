import sqlite3

from .bounds import MAX_LIST
from .copy_rows import copy_table
from .ddl import create_indexes, create_table
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .integrity import verify_integrity
from .receipts import receipt
from .rows import read_rows
from .wire import decode_key, row_key

POLICY = ("编号与自然键永久绑定：持续登记的键必须保持原编号；不再出现的键编号保留，"
          "仅同名键重新登记时重发原编号，绝不改发给其他键；新键按高水位依次发新号。"
          "映射升版与演练凭证在同一控制库事务提交，中断重跑从已提交状态重算，编号结果一致。")


def explain(entries):
    return {"count": len(entries), "sample": [{"surrogate": surrogate, "key": decode_key(canonical)}
                                              for canonical, surrogate in entries[:MAX_LIST]]}


def plan_surrogates(source, plan, origins, registry):
    upgrade, maps, decisions = {}, {}, []
    for spec in plan.get("surrogates", []):
        namespace, table, key_columns = spec["namespace"], spec["source"], spec["key"]
        state = registry[namespace]
        mappings = dict(state["mappings"])
        current = [row_key(row) for row in read_rows(source, table, key_columns, origins[table]["primary_key"])]
        present = set(current)
        kept, assigned, reissued, retired = [], [], [], []
        high = state["high_water"]
        for canonical in current:
            found = mappings.get(canonical)
            if found is None:
                high += 1
                assigned.append((canonical, high))
                mappings[canonical] = [high, "active"]
            elif found[1] == "retired":
                reissued.append((canonical, found[0]))
                mappings[canonical] = [found[0], "active"]
            else:
                kept.append((canonical, found[0]))
        for canonical in sorted(mappings):
            surrogate, status = mappings[canonical]
            if status == "active" and canonical not in present:
                retired.append((canonical, surrogate))
                mappings[canonical] = [surrogate, "retired"]
        maps[namespace] = {canonical: surrogate for canonical, (surrogate, status) in mappings.items()
                           if status == "active"}
        changed = bool(assigned or reissued or retired)
        upgrade[namespace] = {"revision": state["revision"], "high_water": high, "assigned": assigned,
                              "reactivated": [canonical for canonical, _ in reissued],
                              "retired": [canonical for canonical, _ in retired]}
        decisions.append({"namespace": namespace, "source": table, "key": key_columns,
                          "kept": explain(kept), "assigned": explain(assigned),
                          "reissued": explain(reissued), "retired": explain(retired),
                          "high_water": high, "revision": state["revision"] + (1 if changed else 0)})
    return upgrade, maps, decisions


def execute(store, blueprint):
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    origins = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    namespaces = plan.get("surrogates", [])
    registry = store.key_registry([spec["namespace"] for spec in namespaces]) if namespaces else {}
    evidence = []
    stage = "open"
    try:
        with image_connection(store.image(plan["source"])) as source, image_connection() as target:
            target.execute("BEGIN")
            for table in plan["targets"]:
                stage = "schema"
                create_table(target, table)
            stage = "keys"
            upgrade, surrogate_maps, decisions = plan_surrogates(source, plan, origins, registry)
            expected = {}
            for table in plan["targets"]:
                stage = "copy"
                expected[table["name"]] = copy_table(source, target, table, origins[table["source"]], surrogate_maps)
                require(expected[table["name"]]["rows"] == origins[table["source"]]["row_count"],
                        "source_rows", "来源行数与登记事实不符。")
            for table in plan["targets"]:
                stage = "index"
                try:
                    create_indexes(target, table)
                except sqlite3.IntegrityError as exc:
                    raise DomainError("target_unique", "目标唯一索引冲突。", details={"table": table["name"], "sqlite": str(exc)}) from exc
            stage = "integrity"
            verify_integrity(target)
            target.execute("COMMIT")
            data = target.serialize()
        stage = "readback"
        with image_connection(data) as verified:
            for table in plan["targets"]:
                name = table["name"]
                actual = readback(verified, table)
                require(actual == expected[name], "readback", "重读数据与预期投影不符。", table=name)
                evidence.append({"table": name, **actual, "schema_sha256": schema_digest(table)})
    except DomainError as exc:
        return store.add_rehearsal(blueprint, receipt(plan, evidence, error={"stage": stage, **exc.payload()}), None)
    result = receipt(plan, evidence, image=data)
    if namespaces:
        result["surrogates"] = {"policy": POLICY, "namespaces": decisions}
    return store.add_rehearsal(blueprint, result, data, upgrade if namespaces else None)
