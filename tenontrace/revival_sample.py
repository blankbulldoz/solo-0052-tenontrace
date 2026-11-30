"""逆向迁移演练场景：在已发布的新形状上继续写入，制造改键、插入、删除三类行。

旧库（留档）沿用 sample_data.raw_example；前向计划把 ingot 的主键列改名
serial -> piece_no（键对照因此不是恒等映射），并把 mass_text 转成 mass_mg、
新增字面值列 unit。发布后业务继续写入本模块构造的新形状镜像：

- cast_piece 401 改键为 501（跨列对照可确定还原），同时 cell 漂移、batch_ref 漂移；
- cast_piece 403 被删除，其化验行级联消失；
- cast_piece 601 为新版插入，旧形状的 mass_text 已被前向投影消耗、需人工补录；
- heat_cell 新增 t09，旧形状 furnace 的炉格备注 note 在前向投影后被下线，需补录。
"""
from .engine import image_connection


def archived_image():
    """留档旧库：炉格备注 note 为 NOT NULL，前向投影一旦舍弃就只能靠补录恢复。"""
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT NOT NULL, epoch INTEGER NOT NULL, note TEXT NOT NULL,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               mass_text TEXT, batch_ref TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading), FOREIGN KEY (serial) REFERENCES ingot(serial));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, '稳态'), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', x'00F3'),
                                     (402, 'r04', 4, '1500', 'slate', NULL),
                                     (403, 's12', 4, '990', 'opal', x'11'),
                                     (404, NULL, 4, '100', NULL, NULL);
            INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');
        ''')
        return db.serialize()


def forward_blueprint(archive_digest):
    """带改键与类型转换的前向计划（键列改名 serial -> piece_no）。"""
    def field(name, kind, column=None, **extra):
        return {"name": name, "kind": kind, "from": {"column": column or name, **extra}}

    return {"source": archive_digest, "title": "锭样库第二版（改键发布）", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["piece_no"], "columns": [
            field("piece_no", "INTEGER", "serial"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"),
            field("batch_ref", "TEXT"), field("coating", "BLOB"),
            {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["piece_no"]}]},
    ]}


def evolved_image():
    """新形状第二版镜像：业务在发布后继续写入、改键并删除了部分老行。"""
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE heat_cell (cell TEXT NOT NULL, epoch INTEGER NOT NULL,
                                    PRIMARY KEY (cell, epoch)) STRICT, WITHOUT ROWID;
            CREATE TABLE cast_piece (piece_no INTEGER NOT NULL, cell TEXT, epoch INTEGER,
                                     mass_mg INTEGER, batch_ref TEXT, coating BLOB, unit TEXT NOT NULL,
                                     PRIMARY KEY (piece_no)) STRICT, WITHOUT ROWID;
            CREATE INDEX piece_heat ON cast_piece(cell, epoch);
            CREATE TABLE assay_log (serial INTEGER NOT NULL, reading INTEGER NOT NULL, memo TEXT,
                                    PRIMARY KEY (serial, reading),
                                    FOREIGN KEY (serial) REFERENCES cast_piece(piece_no)) STRICT, WITHOUT ROWID;
            -- heat_cell：r04/3 被下线；新增 t09（旧 furnace.note 已随版本下线，缺证）。
            INSERT INTO heat_cell VALUES ('r04', 4), ('s12', 4), ('t09', 2);
            -- cast_piece：401 改键 501 且 cell/batch_ref 漂移；403 删除；601 新版插入。
            INSERT INTO cast_piece VALUES
                (501, 'r04', 4, 1250, 'basalt', x'00F3', 'mg'),
                (402, 'r04', 4, 1500, 'slate', NULL, 'mg'),
                (404, NULL, 4, 100, NULL, NULL, 'mg'),
                (601, 't09', 2, 860, 'opal', NULL, 'mg');
            -- assay_log：403 的化验随删除消失；为新锭 601 写入一行化验（外键指向新键）。
            INSERT INTO assay_log VALUES (501, 1, '留痕'), (501, 2, NULL), (601, 1, '新炉');
        ''')
        return db.serialize()


def revival_draft(current_digest, blueprint_id, *, supplied=False):
    """恢复计划草稿。supplied=False 时保留必填缺口用于演示阻塞。

    只有 furnace.note 是真正缺证的必填旧字段；ingot.mass_text 可由
    mass_mg 经 text_integer 逆投影确定性推回，不需要补录。
    """
    tables = []
    if supplied:
        tables = [
            {"target": "heat_cell", "manual": [
                {"new_key": [["text", "t09"], ["integer", "2"]], "column": "note",
                 "value": "新投产炉格", "basis": "车间台账补录 2026-11-30"}]}]
    return {
        "blueprint": blueprint_id,
        "current": current_digest,
        "title": "回退旧炉位结构的恢复演练",
        "policy": "archive",
        "tables": tables,
    }


__all__ = ["archived_image", "forward_blueprint", "evolved_image", "revival_draft"]
