"""垂直拆表演练的来源快照。

原料批次表 ``material_batch`` 带复合主键，并携带若干扩展列；
``batch_intake`` 是下游引用批次的表，同样以复合外键指向批次。

样例刻意覆盖三类容易混淆的扩展取值：

* 扩展列全部为 NULL 的行（稀疏落表时该行可省）；
* 扩展列恰为空串 ``''`` 或空 BLOB ``x''`` 的行（不是 NULL，不能省）；
* 同时含有实际文本、二进制与数值扩展值的行。
"""
from .engine import image_connection
from .wire import digest

SPLIT_SOURCE_TITLE = "原料批次垂直拆表快照"

SPLIT_TABLE = "material_batch"
INTAKE_TABLE = "batch_intake"

# 主表保留的键列与基础列；扩展列被垂直拆出。
KEY_COLUMNS = ["plant", "lot"]
CORE_COLUMNS = ["plant", "lot", "grade", "net_kilo"]
EXTENSION_COLUMNS = ["supplier_note", "trace_blob", "extra_ratio"]
ALL_COLUMNS = CORE_COLUMNS + EXTENSION_COLUMNS

# 目标表名称。
MAIN_TARGET = "material_batch_core"
EXT_TARGET = "material_batch_ext"
INTAKE_TARGET = "batch_intake_ref"


def split_example():
    """构造拆表演练来源并返回 (data, digest)。"""
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE material_batch (
                plant TEXT NOT NULL,
                lot TEXT NOT NULL,
                grade TEXT NOT NULL,
                net_kilo INTEGER NOT NULL,
                supplier_note TEXT,
                trace_blob BLOB,
                extra_ratio REAL,
                PRIMARY KEY (plant, lot)
            ) WITHOUT ROWID;
            CREATE TABLE batch_intake (
                plant TEXT NOT NULL,
                lot TEXT NOT NULL,
                intake_seq INTEGER NOT NULL,
                dock TEXT,
                PRIMARY KEY (plant, lot, intake_seq),
                FOREIGN KEY (plant, lot) REFERENCES material_batch(plant, lot)
            ) WITHOUT ROWID;
            CREATE INDEX intake_dock ON batch_intake(dock);
            -- 行 1：扩展列全部为 NULL，稀疏落表时扩展行可省。
            INSERT INTO material_batch VALUES ('p1', 'l01', 'a', 1200, NULL, NULL, NULL);
            -- 行 2：扩展列是空串与空 BLOB（非 NULL），必须保留，拼回后仍为空串/空 BLOB。
            INSERT INTO material_batch VALUES ('p1', 'l02', 'b', 980, '', x'', 0.0);
            -- 行 3：含真实文本、非空 BLOB 与数值扩展值。
            INSERT INTO material_batch VALUES ('p2', 'l01', 'a', 1500, '急件', x'cafe', 1.25);
            -- 行 4：扩展列混合，trace_blob 为 NULL 但 note 非空，整行不可省。
            INSERT INTO material_batch VALUES ('p2', 'l02', 'c', 760, '复检', NULL, 2.0);
            -- 行 5：note 为空串、blob 非空，空串语义需要被保留。
            INSERT INTO material_batch VALUES ('p3', 'l01', 'b', 640, '', x'01ff', NULL);
            INSERT INTO batch_intake VALUES
                ('p1', 'l01', 1, 'east'),
                ('p1', 'l02', 1, 'west'),
                ('p2', 'l01', 1, 'east'),
                ('p2', 'l01', 2, 'west'),
                ('p3', 'l01', 1, 'north');
        ''')
        data = db.serialize()
    return data, digest(data)
