"""目标主键碰撞演练：可外发的最小复现件构造。

背景：生产库一次目标主键碰撞牵连了多张子表，但生产镜像不可共享。本模块在
工作台自带的合成数据上复刻同一形态——两张转换后撞到同一目标主键的父行、
两层复合外键子表以及与碰撞无关的伴随行——并能按调用方指定的保留边界逐步
删行，导出尽量小的 SQLite 复现件与冻结投影。

设计事实（与 tenontrace 工作台的校验口径一致）：
- 来源每张表都有显式非空主键，普通表、普通索引与外键，无视图/触发器。
- 父表 track 的目标主键列 bucket 由整数标签经 text_integer 转换得到，
  两条来源行 (11, '10') 与 (12, '10') 转换后 bucket 同为 10，必然在
  copy 阶段触发 tenontrace.copy_rows 登记的 target_key 阻塞（第一类）。
- 子表 sample 以复合外键 (track_id, lane) 引用 track；孙表 reading 再以
  复合外键 (sample_id, track_id) 引用 sample，构成两层复合外键。
- 每个层级都带一条不引用碰撞父行的无关行，用于分辨子行究竟是复现所必需
  还是历史伴随。
"""
from __future__ import annotations

from pathlib import Path

from tenontrace.engine import image_connection

# ---- 完整演练镜像的行定义 -------------------------------------------------
# track: 父表。bucket_label 为文本，投影时 text_integer -> bucket。
TRACK_ROWS = [
    # track_id, lane,       bucket_label, note（碰撞对 + 无关行）
    (11, "lane_a", "10", "碰撞父行 A"),
    (12, "lane_a", "10", "碰撞父行 B"),
    (13, "lane_b", "20", "无关父行"),
]
# sample: 第一层子表，复合外键 (track_id, lane) -> track。
SAMPLE_ROWS = [
    # sample_id, track_id, lane,        mass_text
    (301, 11, "lane_a", "120"),   # 挂在碰撞父行 A
    (302, 12, "lane_a", "150"),   # 挂在碰撞父行 B
    (303, 13, "lane_b", "90"),    # 无关子行
]
# reading: 第二层子表，复合外键 (sample_id, track_id) -> sample。
READING_ROWS = [
    # reading_id, sample_id, track_id, reading_text
    (701, 301, 11, "5"),   # 孙行，挂碰撞链 A
    (702, 302, 12, "7"),   # 孙行，挂碰撞链 B
    (703, 303, 13, "9"),   # 无关孙行
]

TABLES = ("track", "sample", "reading")
# 每张表的主键列，缩减时按这些列定位行。
KEY_COLUMNS = {
    "track": ("track_id", "lane"),
    "sample": ("sample_id",),
    "reading": ("reading_id",),
}

# 碰撞核：去掉其中任何一条，转换后就只剩一个 bucket=10，target_key 不再发生。
COLLISION_CORE = {"track": [11, 12]}

SCHEMA = """
CREATE TABLE track (
    track_id INTEGER NOT NULL,
    lane TEXT NOT NULL,
    bucket_label TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (track_id, lane)
) WITHOUT ROWID;
CREATE TABLE sample (
    sample_id INTEGER PRIMARY KEY,
    track_id INTEGER NOT NULL,
    lane TEXT NOT NULL,
    mass_text TEXT,
    FOREIGN KEY (track_id, lane) REFERENCES track(track_id, lane)
);
CREATE INDEX sample_track ON sample(track_id, lane);
-- 孙表按 (sample_id, track_id) 复合引用，来源侧需要对应的唯一键。
CREATE UNIQUE INDEX sample_pair_uq ON sample(sample_id, track_id);
CREATE TABLE reading (
    reading_id INTEGER PRIMARY KEY,
    sample_id INTEGER NOT NULL,
    track_id INTEGER NOT NULL,
    reading_text TEXT,
    FOREIGN KEY (sample_id, track_id) REFERENCES sample(sample_id, track_id)
);
CREATE INDEX reading_sample ON reading(sample_id, track_id);
"""


def build_full_image() -> bytes:
    """构造完整演练镜像（含全部碰撞行、两层子表和无关行）。"""
    with image_connection() as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO track VALUES (?,?,?,?)", TRACK_ROWS)
        db.executemany("INSERT INTO sample VALUES (?,?,?,?)", SAMPLE_ROWS)
        db.executemany("INSERT INTO reading VALUES (?,?,?,?)", READING_ROWS)
        return db.serialize()


def _key_index(rows, key_columns):
    index = {}
    for row in rows:
        key = row[0] if len(key_columns) == 1 else tuple(row[i] for i in range(len(key_columns)))
        index[key] = row
    return index


def normalize_keep(keep: dict | None) -> dict:
    """把调用方给的保留边界规范化为 {表: set(主键值)}。

    None 表示保留全部行。未列出的表默认不保留任何行（但碰撞核会被强制保留，
    见 reduce_image）。单列表用标量主键，复合键 track 用 (track_id, lane)。
    """
    keep = keep or {}
    normalized = {}
    for table in TABLES:
        raw = keep.get(table, [])
        if table == "track":
            values = {tuple(item) if isinstance(item, (list, tuple)) else (item, "lane_a")
                      for item in raw}
        else:
            values = set(raw)
        normalized[table] = values
    return normalized


def reduce_image(keep: dict | None, *, force_core: bool = True,
                 cascade: bool = True) -> tuple[bytes, dict]:
    """从完整演练行集按保留边界导出缩减后的独立 SQLite 镜像。

    强制规则：
    - force_core=True 时碰撞核（track 11、12）永远保留，否则不再复现
      target_key；边界分析需要刻意破坏碰撞核时显式传 False。
    - cascade=True 时显式保留的子行所需父行会被级联补回，保证来源引用完整性；
      传 False 可刻意构造悬空引用，用于展示工作台在登记阶段如何拒绝。
    返回 (镜像字节, 实际保留行号清单)。
    """
    kept = normalize_keep(keep)
    # 1) 强制保留碰撞核两条父行（除非调用方刻意关闭，用于反事实分析）。
    if force_core:
        forced_track = {tuple(KEY_COLUMNS["track"] and (tid, "lane_a"))
                        for tid in COLLISION_CORE["track"]}
        kept["track"] |= forced_track

    # 2) 级联补回：reading 依赖 sample，sample 依赖 track（可关闭以制造悬空）。
    if cascade:
        sample_index = _key_index(SAMPLE_ROWS, KEY_COLUMNS["sample"])
        reading_index = _key_index(READING_ROWS, KEY_COLUMNS["reading"])
        for reading_key in kept["reading"]:
            row = reading_index[reading_key]
            kept["sample"].add(row[1])          # sample_id
        for sample_key in kept["sample"]:
            row = sample_index[sample_key]
            kept["track"].add((row[1], row[2]))  # (track_id, lane)

    # 3) 依据最终边界过滤行。
    track_rows = [r for r in TRACK_ROWS if (r[0], r[1]) in kept["track"]]
    sample_rows = [r for r in SAMPLE_ROWS if r[0] in kept["sample"]]
    reading_rows = [r for r in READING_ROWS if r[0] in kept["reading"]]

    with image_connection() as db:
        # 刻意制造悬空引用时关闭外键强制，才能把坏行写进镜像；
        # 工作台登记时仍会用 foreign_key_check 拒绝它。
        db.execute("PRAGMA foreign_keys=OFF")
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO track VALUES (?,?,?,?)", track_rows)
        db.executemany("INSERT INTO sample VALUES (?,?,?,?)", sample_rows)
        db.executemany("INSERT INTO reading VALUES (?,?,?,?)", reading_rows)
        violations = db.execute("PRAGMA foreign_key_check").fetchall()
        # 正常缩减（级联开启）后来源必须自洽；刻意制造悬空时由调用方负责解释。
        if cascade:
            assert violations == []
        data = db.serialize()

    retained = {
        "track": sorted(r[0] for r in track_rows),
        "sample": sorted(r[0] for r in sample_rows),
        "reading": sorted(r[0] for r in reading_rows),
    }
    return data, retained


# ---- 冻结投影（计划） -----------------------------------------------------
def field(name, kind, column=None, **extra):
    return {"name": name, "kind": kind, "from": {"column": column or name, **extra}}


def build_blueprint(source_digest: str, active_tables=TABLES) -> dict:
    """构造冻结投影。被整体删去的表显式进入 omit 清单。"""
    active = set(active_tables)
    targets = [
        # 目标主键只取转换后的 bucket：track 11 与 12 转换后 bucket 同为 10，
        # 两条来源行塌缩到同一目标主键，copy 阶段即触发 target_key 第一类阻塞。
        {"name": "track_t", "source": "track", "key": ["bucket"], "columns": [
            field("track_id", "INTEGER"),
            field("lane", "TEXT"),
            # 转换点：文本 bucket_label -> 整数 bucket，11 与 12 都得 10。
            field("bucket", "INTEGER", "bucket_label", cast="text_integer"),
            field("note", "TEXT")],
         # 子表按 (track_id, lane) 复合引用父行，目标侧须显式声明该唯一键；
         # 目标主键则是发生碰撞的单列 bucket。
         "indexes": [{"name": "track_bucket_idx", "columns": ["bucket"]},
                     {"name": "track_pair_uq", "columns": ["track_id", "lane"], "unique": True}]},
    ]
    if "sample" in active:
        targets.append({
            "name": "sample_t", "source": "sample", "key": ["sample_id"], "columns": [
                field("sample_id", "INTEGER"),
                field("track_id", "INTEGER"),
                field("lane", "TEXT"),
                field("mass_mg", "INTEGER", "mass_text", cast="text_integer")],
            "indexes": [{"name": "sample_track_idx", "columns": ["track_id", "lane"]},
                        {"name": "sample_pair_uq", "columns": ["sample_id", "track_id"], "unique": True}],
            # 第一层复合外键。
            "foreign": [{"columns": ["track_id", "lane"], "table": "track_t",
                         "references": ["track_id", "lane"]}],
        })
    if "reading" in active:
        targets.append({
            "name": "reading_t", "source": "reading", "key": ["reading_id"], "columns": [
                field("reading_id", "INTEGER"),
                field("sample_id", "INTEGER"),
                field("track_id", "INTEGER"),
                field("reading_value", "INTEGER", "reading_text", cast="text_integer")],
            # 第二层复合外键。
            "foreign": [{"columns": ["sample_id", "track_id"], "table": "sample_t",
                         "references": ["sample_id", "track_id"]}],
        })
    omit = [table for table in TABLES if table not in active]
    return {"source": source_digest, "title": "目标主键碰撞复现计划", "targets": targets, "omit": omit}


def write_image(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
