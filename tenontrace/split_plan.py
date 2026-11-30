"""垂直拆表计划：声明主表、扩展表与稀疏策略。

计划把一张带复合主键的来源表拆成两张目标表：

* ``material_batch_core`` 保留主键和基础列；
* ``material_batch_ext`` 以同一组键列作为主键，并以复合外键回指主表；
* 下游 ``batch_intake`` 投影为引用主表的新表。

拆表计划独立于普通 1:1 蓝图，避免破坏来源覆盖规则。
"""
from .errors import require
from .names import name
from .shapes import choice, unique_names
from .split_cartridge import (ALL_COLUMNS, CORE_COLUMNS, EXTENSION_COLUMNS,
                              EXT_TARGET, INTAKE_TABLE, INTAKE_TARGET,
                              KEY_COLUMNS, MAIN_TARGET, SPLIT_TABLE)

DENSE = "dense"   # 保留所有扩展行（含全 NULL 行）
SPARSE = "sparse"  # 仅落至少一个扩展列非 NULL 的行
MODES = (DENSE, SPARSE)

# 目标列的 SQLite 存储类型，与来源声明保持一致。
KINDS = {
    "plant": "TEXT", "lot": "TEXT", "grade": "TEXT", "net_kilo": "INTEGER",
    "supplier_note": "TEXT", "trace_blob": "BLOB", "extra_ratio": "REAL",
    "intake_seq": "INTEGER", "dock": "TEXT",
}


def split_plan(source_digest, *, mode=DENSE):
    """构造一份垂直拆表计划。"""
    mode = choice(mode, MODES)
    main_columns = [{"name": c, "kind": KINDS[c], "from": {"column": c, "cast": "keep"},
                     "required": c in KEY_COLUMNS or c == "grade" or c == "net_kilo"}
                    for c in CORE_COLUMNS]
    ext_columns = [{"name": c, "kind": KINDS[c], "from": {"column": c, "cast": "keep"},
                    "required": False} for c in KEY_COLUMNS + EXTENSION_COLUMNS]
    intake_columns = [{"name": c, "kind": KINDS[c], "from": {"column": c, "cast": "keep"},
                       "required": c != "dock"}
                      for c in ("plant", "lot", "intake_seq", "dock")]
    return {
        "kind": "vertical_split",
        "source": source_digest,
        "source_table": SPLIT_TABLE,
        "mode": mode,
        "key": list(KEY_COLUMNS),
        "core_columns": list(CORE_COLUMNS),
        "extension_columns": list(EXTENSION_COLUMNS),
        "targets": [
            {"name": MAIN_TARGET, "source": SPLIT_TABLE, "key": list(KEY_COLUMNS),
             "columns": main_columns, "indexes": [], "foreign": []},
            {"name": EXT_TARGET, "source": SPLIT_TABLE, "key": list(KEY_COLUMNS),
             "columns": ext_columns, "indexes": [],
             "foreign": [{"columns": list(KEY_COLUMNS), "table": MAIN_TARGET,
                          "references": list(KEY_COLUMNS)}]},
            {"name": INTAKE_TARGET, "source": INTAKE_TABLE,
             "key": ["plant", "lot", "intake_seq"], "columns": intake_columns,
             "indexes": [{"name": "intake_dock_ref", "columns": ["dock"], "unique": False}],
             "foreign": [{"columns": list(KEY_COLUMNS), "table": MAIN_TARGET,
                          "references": list(KEY_COLUMNS)}]},
        ],
    }


def validate_plan(plan, catalog):
    """用来源目录事实核对计划的列与键，返回三张目标表的描述。"""
    require(plan.get("kind") == "vertical_split", "split_plan", "需要垂直拆表计划。")
    tables = {t["name"]: t for t in catalog["tables"]}
    require(plan["source_table"] in tables, "source_table", "拆表来源表不存在。")
    origin = tables[plan["source_table"]]
    available = [c["name"] for c in origin["columns"]]
    require(available == ALL_COLUMNS, "split_shape", "来源列与拆表契约不一致。", columns=available)
    require(origin["primary_key"] == plan["key"], "split_key", "来源主键与计划键不一致。")
    require(INTAKE_TABLE in tables, "source_table", "下游引用表不存在。")
    intake = tables[INTAKE_TABLE]
    refs = [fk for fk in intake["foreign_keys"]
            if fk["parent"] == SPLIT_TABLE and fk["columns"] == list(KEY_COLUMNS)]
    require(refs, "split_reference", "下游表缺少指向批次的复合外键。")
    for target in plan["targets"]:
        name(target["name"])
        unique_names(target["key"], 1, len(target["columns"]) + 1)
        for field in target["columns"]:
            require(field["from"]["column"] in available or target["source"] == INTAKE_TABLE,
                    "source_column", "投影引用不存在的源列。", column=field["from"]["column"])
    return plan["targets"]


def explain_sparsity(rows):
    """区分可省扩展行与不可省扩展行。

    ``rows`` 为来源批次行（按 ALL_COLUMNS 排序的元组序列）。
    返回每个源键的判定，空串与空 BLOB 视为非 NULL，因而不可省。
    """
    ext_positions = [ALL_COLUMNS.index(c) for c in EXTENSION_COLUMNS]
    key_positions = [ALL_COLUMNS.index(c) for c in KEY_COLUMNS]
    verdicts = []
    for row in rows:
        key = [row[i] for i in key_positions]
        values = [row[i] for i in ext_positions]
        non_null = [EXTENSION_COLUMNS[i] for i, value in enumerate(values) if value is not None]
        verdicts.append({
            "key": key,
            "all_null": not non_null,
            "present_extension_columns": non_null,
            # 全 NULL 行在稀疏模式下可省；只要有一个非 NULL（含空串/空 BLOB）就不可省。
            "sparse_omittable": not non_null,
        })
    return verdicts
