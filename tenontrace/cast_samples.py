"""两份结构相同的铸样库，用于从样本提出冻结计划草案并跨批复核。

两份库的目录结构（表、列、主键、外键、索引）完全一致，差异只在数据：

* 首批 ``foundry_a``：grade 全部为规范十进制文本、非键列无空值、batch_ref 取值唯一。
* 次批 ``foundry_b``：补上首批没有的前导零（``'07'`` 非规范整数文本）、混合存储类型
  （无类型声明列同时存放文本和整数）以及复合键成员空值（复合外键的一部分为空）。

两库都仍满足接入资格：显式主键且主键无空值，复合外键的部分空值是 SQLite 允许的稀疏引用。
"""
from .engine import image_connection

SCHEMA = '''
    PRAGMA foreign_keys=ON;
    CREATE TABLE furnace (
        cell TEXT NOT NULL, epoch INTEGER NOT NULL, note TEXT,
        PRIMARY KEY (cell, epoch)
    ) STRICT, WITHOUT ROWID;
    CREATE TABLE ingot (
        serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
        mass_text TEXT, batch_ref TEXT, heat_code TEXT, grade, coating BLOB,
        FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch)
    );
    CREATE INDEX ingot_furnace ON ingot(cell, epoch);
    CREATE TABLE assay (
        serial INTEGER NOT NULL, reading INTEGER NOT NULL, memo TEXT,
        PRIMARY KEY (serial, reading),
        FOREIGN KEY (serial) REFERENCES ingot(serial)
    ) WITHOUT ROWID;
'''


def foundry_first():
    """首批：干净批次，所有归纳建议暂时都成立。"""
    with image_connection() as db:
        db.executescript(SCHEMA)
        db.executescript('''
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES
                (401, 'r04', 3, '1250', 'slate', 'h001', 'A', x'00F3'),
                (402, 'r04', 4, '1500', 'slate', 'h002', 'B', NULL),
                (403, 's12', 4, '990',  'opal',  'h003', 'A', x'11'),
                (404, 'r04', 3, '100',  'jade',  'h004', 'C', NULL);
            INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');
        ''')
        return db.serialize()


def foundry_second():
    """次批：前导零、混合存储类型、复合键成员空值在此出现。"""
    with image_connection() as db:
        db.executescript(SCHEMA)
        db.executescript('''
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES
                (501, 'r04', 3, '1250', 'slate', 'h101', 'A',  x'00F3'),
                (502, 'r04', 4, '07',   'opal',  'h102', 7,    NULL),
                (503, 's12', 4, '990',  'opal',  'h103', 'A', x'11'),
                (504, NULL,  4, '100',  'slate', 'h104', 'C',  NULL),
                (505, 'r04', NULL, '88', 'jade', 'h104', 'B', x'22');
            INSERT INTO assay VALUES (501, 1, '留痕'), (501, 2, NULL), (503, 1, '复测');
        ''')
        return db.serialize()
