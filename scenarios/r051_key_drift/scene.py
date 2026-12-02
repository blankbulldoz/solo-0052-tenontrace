"""r051 最小现场：复合键大小写 / 前导零歧义场景的快照与计划定义。

本模块只负责两件事：
1. 构造两份可被 TenonTrace 现有入口（POST /api/cartridges）接收的 SQLite 快照字节：
   - incident：事故现场源库。两张父子对（4 张表），分别承载两类“源端同键”机制；
   - canonical：按新方案做过显式键规范化并附对照表的孪生源库（新登记、新摘要）。
2. 给出走 POST /api/blueprints + /rehearse 的四份计划 JSON。

所有标识符均为小写 ASCII，数据为合成炉格/装炉记录，不含任何外部数据。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tenontrace.engine import image_connection  # noqa: E402
from tenontrace.wire import digest  # noqa: E402

SCENARIO = "r051-key-drift"
LANE_NAME = "r051_furnace_key"

# ---------------------------------------------------------------------------
# 事故现场源库（D1）
# ---------------------------------------------------------------------------

INCIDENT_DDL = """
PRAGMA foreign_keys=ON;

-- G1 大小写组：父表炉格编码显式使用 NOCASE 排序；复合主键索引携带 NOCASE。
CREATE TABLE grid_nc (
    grid_code TEXT COLLATE NOCASE NOT NULL,
    bay_no    INTEGER NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, bay_no)
) WITHOUT ROWID;

-- 子表装炉记录的外键列是普通 BINARY 文本；源端靠父键索引的 NOCASE 完成匹配。
CREATE TABLE charge_nc (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    bay_no    INTEGER NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, bay_no) REFERENCES grid_nc(grid_code, bay_no)
);
CREATE INDEX charge_nc_key ON charge_nc(grid_code, bay_no);

-- G2 前导零组：父表位号是 INTEGER 亲和（存整数 1/7，前导零在入库亲和转换时消失）。
CREATE TABLE grid_zp (
    grid_code TEXT NOT NULL,
    cell_no   INTEGER NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, cell_no)
) WITHOUT ROWID;

-- 子表位号按文本登记，保留 '01'/'07' 这样的前导零；
-- 源端外键匹配沿父键 INTEGER 亲和做数值归并，故 '01' 与父表整数 1 同键。
CREATE TABLE charge_zp (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    cell_no   TEXT NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, cell_no) REFERENCES grid_zp(grid_code, cell_no)
);
CREATE INDEX charge_zp_key ON charge_zp(grid_code, cell_no);
"""

INCIDENT_ROWS = {
    "grid_nc": [
        ("Grid-A", 1, "大小写组·规范母值 Grid-A / 1号bay"),
        ("Grid-B", 2, "大小写组·规范母值 Grid-B / 2号bay"),
    ],
    "charge_nc": [
        # charge_id, grid_code(子), bay_no, load_ref
        (101, "grid-a", 1, "CASE-小写引用-grid-a"),
        (102, "GRID-A", 1, "CASE-大写引用-GRID-A"),
        (103, "Grid-A", 1, "CASE-逐字一致对照-Grid-A"),
        (104, "grid-b", 2, "CASE-另一炉格小写-grid-b"),
    ],
    "grid_zp": [
        ("ZPLANT", 1, "零组·母位号以整数存储 1"),
        ("ZPLANT", 7, "零组·母位号以整数存储 7"),
    ],
    "charge_zp": [
        # charge_id, grid_code, cell_no(子文本带前导零), load_ref
        (201, "ZPLANT", "01", "ZERO-前导零-01 对应父整数1"),
        (202, "ZPLANT", "07", "ZERO-前导零-07 对应父整数7"),
        (203, "ZPLANT", "1", "ZERO-规范文本对照-1"),
    ],
}


def build_incident_source() -> bytes:
    """构造事故现场快照字节（与工作台样例相同的 serialize 出口，满足入口头校验）。"""
    with image_connection() as db:
        db.executescript(INCIDENT_DDL)
        db.executemany("INSERT INTO grid_nc VALUES (?,?,?)", INCIDENT_ROWS["grid_nc"])
        db.executemany("INSERT INTO charge_nc VALUES (?,?,?,?)", INCIDENT_ROWS["charge_nc"])
        db.executemany("INSERT INTO grid_zp VALUES (?,?,?)", INCIDENT_ROWS["grid_zp"])
        db.executemany("INSERT INTO charge_zp VALUES (?,?,?,?)", INCIDENT_ROWS["charge_zp"])
        # 构造时即按源库自己的口径跑一次外键检查，作为“源端无异常”的第一份证据。
        violations = db.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"事故现场源库自身外键检查不应有违例: {violations}")
        return db.serialize()


# ---------------------------------------------------------------------------
# 新方案：规范化孪生源（D2）+ 键对照表
# ---------------------------------------------------------------------------

CANONICAL_DDL = """
PRAGMA foreign_keys=ON;

-- 规范化后的键一律为规范小写、无前后导零的 TEXT（新方案的目标口径）。
CREATE TABLE grid_nc (
    grid_code TEXT NOT NULL,
    bay_no    INTEGER NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, bay_no)
) WITHOUT ROWID;

CREATE TABLE charge_nc (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    bay_no    INTEGER NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, bay_no) REFERENCES grid_nc(grid_code, bay_no)
);

CREATE TABLE grid_zp (
    grid_code TEXT NOT NULL,
    cell_no   TEXT NOT NULL,
    label     TEXT,
    PRIMARY KEY (grid_code, cell_no)
) WITHOUT ROWID;

CREATE TABLE charge_zp (
    charge_id INTEGER PRIMARY KEY,
    grid_code TEXT NOT NULL,
    cell_no   TEXT NOT NULL,
    load_ref  TEXT,
    FOREIGN KEY (grid_code, cell_no) REFERENCES grid_zp(grid_code, cell_no)
);

-- 显式键对照表：每一个旧写法 -> 新规范键，留存行级处置依据。
CREATE TABLE key_crosswalk (
    crosswalk_id   INTEGER PRIMARY KEY,
    mechanism      TEXT NOT NULL,   -- nocase-collation | numeric-affinity
    object_table   TEXT NOT NULL,   -- 涉及的源表
    row_ref        TEXT NOT NULL,   -- 行定位（父键或子主键）
    source_key_json TEXT NOT NULL,  -- 源端实际键值（含存储类型线索）
    canonical_key_json TEXT NOT NULL,
    disposition    TEXT NOT NULL    -- canonical-twin | keep-control
);
"""

CANONICAL_ROWS = {
    "grid_nc": [
        ("grid-a", 1, "规范化母值 grid-a"),
        ("grid-b", 2, "规范化母值 grid-b"),
    ],
    "charge_nc": [
        (101, "grid-a", 1, "CASE-小写引用-grid-a"),
        (102, "grid-a", 1, "CASE-原大写引用-GRID-A 已折叠"),
        (103, "grid-a", 1, "CASE-逐字一致对照-Grid-A 已折叠"),
        (104, "grid-b", 2, "CASE-另一炉格小写-grid-b"),
    ],
    "grid_zp": [
        ("zplant", "1", "规范化母位号 '1'"),
        ("zplant", "7", "规范化母位号 '7'"),
    ],
    "charge_zp": [
        (201, "zplant", "1", "ZERO-原 '01' 已去前导零"),
        (202, "zplant", "7", "ZERO-原 '07' 已去前导零"),
        (203, "zplant", "1", "ZERO-原 '1' 对照"),
    ],
    "key_crosswalk": [
        # id, mechanism, table, row_ref, source_key_json, canonical_key_json, disposition
        (1, "nocase-collation", "grid_nc", "parent:Grid-A|1",
         '["Grid-A",1]', '["grid-a",1]', "canonical-twin"),
        (2, "nocase-collation", "charge_nc", "charge_id=102",
         '["GRID-A",1]', '["grid-a",1]', "canonical-twin"),
        (3, "nocase-collation", "charge_nc", "charge_id=103",
         '["Grid-A",1]', '["grid-a",1]', "canonical-twin"),
        (4, "nocase-collation", "grid_nc", "parent:Grid-B|2",
         '["Grid-B",2]', '["grid-b",2]', "canonical-twin"),
        (5, "nocase-collation", "charge_nc", "charge_id=104",
         '["grid-b",2]', '["grid-b",2]', "keep-control"),
        (6, "numeric-affinity", "grid_zp", "parent:ZPLANT|1(stored integer)",
         '["ZPLANT",1]', '["zplant","1"]', "canonical-twin"),
        (7, "numeric-affinity", "charge_zp", "charge_id=201",
         '["ZPLANT","01"]', '["zplant","1"]', "canonical-twin"),
        (8, "numeric-affinity", "charge_zp", "charge_id=202",
         '["ZPLANT","07"]', '["zplant","7"]', "canonical-twin"),
        (9, "numeric-affinity", "charge_zp", "charge_id=203",
         '["ZPLANT","1"]', '["zplant","1"]', "keep-control"),
    ],
}


def build_canonical_source() -> bytes:
    """构造规范化孪生源库字节（新方案的登记对象）。"""
    with image_connection() as db:
        db.executescript(CANONICAL_DDL)
        db.executemany("INSERT INTO grid_nc VALUES (?,?,?)", CANONICAL_ROWS["grid_nc"])
        db.executemany("INSERT INTO charge_nc VALUES (?,?,?,?)", CANONICAL_ROWS["charge_nc"])
        db.executemany("INSERT INTO grid_zp VALUES (?,?,?)", CANONICAL_ROWS["grid_zp"])
        db.executemany("INSERT INTO charge_zp VALUES (?,?,?,?)", CANONICAL_ROWS["charge_zp"])
        db.executemany("INSERT INTO key_crosswalk VALUES (?,?,?,?,?,?,?)",
                       CANONICAL_ROWS["key_crosswalk"])
        violations = db.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"规范化源库自身外键检查不应有违例: {violations}")
        return db.serialize()


# ---------------------------------------------------------------------------
# 计划工厂（计划 JSON 与 POST /api/blueprints 契约一致）
# ---------------------------------------------------------------------------

def col(name, kind, source_column=None, *, cast=None, literal=None, required=False):
    if literal is not None:
        origin = {"literal": literal}
    else:
        origin = {"column": source_column or name}
        if cast:
            origin["cast"] = cast
    return {"name": name, "kind": kind, "from": origin, "required": required}


def _case_targets(*, zero_parent_kind, zero_parent_cast, zero_child_kind, zero_child_cast):
    """大小写组在所有计划中保持同构：keep + TEXT/INTEGER，目标默认 BINARY。"""
    return [
        {
            "name": "grid_case", "source": "grid_nc",
            "key": ["grid_code", "bay_no"],
            "columns": [
                col("grid_code", "TEXT"),
                col("bay_no", "INTEGER"),
                col("label", "TEXT"),
            ],
        },
        {
            "name": "charge_case", "source": "charge_nc",
            "key": ["charge_id"],
            "columns": [
                col("charge_id", "INTEGER", required=True),
                col("grid_code", "TEXT"),
                col("bay_no", "INTEGER"),
                col("load_ref", "TEXT"),
            ],
            "indexes": [{"name": "charge_case_fk", "columns": ["grid_code", "bay_no"]}],
            "foreign": [{
                "columns": ["grid_code", "bay_no"],
                "table": "grid_case",
                "references": ["grid_code", "bay_no"],
            }],
        },
        {
            "name": "grid_zero", "source": "grid_zp",
            "key": ["grid_code", "cell_no"],
            "columns": [
                col("grid_code", "TEXT"),
                col("cell_no", zero_parent_kind, cast=zero_parent_cast),
                col("label", "TEXT"),
            ],
        },
        {
            "name": "charge_zero", "source": "charge_zp",
            "key": ["charge_id"],
            "columns": [
                col("charge_id", "INTEGER", required=True),
                col("grid_code", "TEXT"),
                col("cell_no", zero_child_kind, cast=zero_child_cast),
                col("load_ref", "TEXT"),
            ],
            "indexes": [{"name": "charge_zero_fk", "columns": ["grid_code", "cell_no"]}],
            "foreign": [{
                "columns": ["grid_code", "cell_no"],
                "table": "grid_zero",
                "references": ["grid_code", "cell_no"],
            }],
        },
    ]


def plan_naive(source_digest: str) -> dict:
    """P0 朴素忠实迁移：值全部 keep；零组按源存储类型映射（父 INTEGER、子 ANY 保留文本）。

    预期：大小写组在 integrity 阶段报孤行（排序语义丢失）；零组因类型/亲和保持而通过。
    """
    return {
        "source": source_digest,
        "title": "r051-P0-朴素忠实-BINARY默认",
        "targets": _case_targets(
            zero_parent_kind="INTEGER", zero_parent_cast=None,
            zero_child_kind="ANY", zero_child_cast=None,
        ),
        "omit": [],
    }


def plan_text_unify(source_digest: str) -> dict:
    """P1 事故草案：新结构把复合键统一为 TEXT 编码。

    父表 cell_no 是整数，用 integer_text 投影改写成规范文本 '1'/'7'；
    子表 cell_no 用 keep 保留 '01'/'07'。两边在 STRICT+BINARY 下不再同键。
    预期：大小写组 + 零组前导零行全部在 integrity 阶段报孤行。
    """
    return {
        "source": source_digest,
        "title": "r051-P1-键统一TEXT-父integer_text",
        "targets": _case_targets(
            zero_parent_kind="TEXT", zero_parent_cast="integer_text",
            zero_child_kind="TEXT", zero_child_cast=None,
        ),
        "omit": [],
    }


def plan_zero_cast_guard(source_digest: str) -> dict:
    """P2 契约探针：试图用 text_integer 把带前导零的 '01' 规范成整数。

    投影规则只接受规范十进制写法，预期在 copy 阶段被 cast_text 阻塞，
    证明现有投影契约不能直接消化前导零文本键。
    """
    return {
        "source": source_digest,
        "title": "r051-P2-前导零text_integer契约探针",
        "targets": _case_targets(
            zero_parent_kind="INTEGER", zero_parent_cast=None,
            zero_child_kind="INTEGER", zero_child_cast="text_integer",
        ),
        "omit": [],
    }


def plan_canonical(canonical_digest: str) -> dict:
    """P3 新方案：登记规范化孪生源后，全部键 keep 到统一 TEXT/BINARY 目标。

    预期：演练通过、可封存、可走通道切换/回退。
    """
    targets = [
        {
            "name": "grid_case", "source": "grid_nc",
            "key": ["grid_code", "bay_no"],
            "columns": [col("grid_code", "TEXT"), col("bay_no", "INTEGER"), col("label", "TEXT")],
        },
        {
            "name": "charge_case", "source": "charge_nc",
            "key": ["charge_id"],
            "columns": [
                col("charge_id", "INTEGER", required=True), col("grid_code", "TEXT"),
                col("bay_no", "INTEGER"), col("load_ref", "TEXT"),
            ],
            "indexes": [{"name": "charge_case_fk", "columns": ["grid_code", "bay_no"]}],
            "foreign": [{"columns": ["grid_code", "bay_no"], "table": "grid_case",
                         "references": ["grid_code", "bay_no"]}],
        },
        {
            "name": "grid_zero", "source": "grid_zp",
            "key": ["grid_code", "cell_no"],
            "columns": [col("grid_code", "TEXT"), col("cell_no", "TEXT"), col("label", "TEXT")],
        },
        {
            "name": "charge_zero", "source": "charge_zp",
            "key": ["charge_id"],
            "columns": [
                col("charge_id", "INTEGER", required=True), col("grid_code", "TEXT"),
                col("cell_no", "TEXT"), col("load_ref", "TEXT"),
            ],
            "indexes": [{"name": "charge_zero_fk", "columns": ["grid_code", "cell_no"]}],
            "foreign": [{"columns": ["grid_code", "cell_no"], "table": "grid_zero",
                         "references": ["grid_code", "cell_no"]}],
        },
        {
            "name": "key_crosswalk", "source": "key_crosswalk",
            "key": ["crosswalk_id"],
            "columns": [
                col("crosswalk_id", "INTEGER", required=True),
                col("mechanism", "TEXT", required=True),
                col("object_table", "TEXT", required=True),
                col("row_ref", "TEXT", required=True),
                col("source_key_json", "TEXT", required=True),
                col("canonical_key_json", "TEXT", required=True),
                col("disposition", "TEXT", required=True),
            ],
        },
    ]
    return {"source": canonical_digest, "title": "r051-P3-规范孪生源新方案",
            "targets": targets, "omit": []}


def source_digests() -> dict:
    incident = build_incident_source()
    canonical = build_canonical_source()
    return {"incident": digest(incident), "canonical": digest(canonical)}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="构建 r051 场景快照到指定目录")
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent / "out" / "artifacts"))
    args = parser.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, builder in (("source_r051.sqlite", build_incident_source),
                          ("source_canonical.sqlite", build_canonical_source)):
        data = builder()
        path = out / name
        path.write_bytes(data)
        print(f"{name}\t{len(data)} bytes\tsha256={digest(data)}")
