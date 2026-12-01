from .cartridges import register
from .engine import image_connection


def raw_example():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               mass_text TEXT, batch_ref TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading), FOREIGN KEY (serial) REFERENCES ingot(serial));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', x'00F3'),
                                     (402, 'r04', 4, '1500', 'slate', NULL),
                                     (403, 's12', 4, '990', 'opal', x'11'),
                                     (404, NULL, 4, '100', NULL, NULL);
            INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');
        ''')
        return db.serialize()


def field(name, kind, column=None, **extra):
    return {"name": name, "kind": kind, "from": {"column": column or name, **extra}}


def example_blueprint(source):
    return {"source": source, "title": "锭样库第二版", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"), field("batch_ref", "TEXT"),
            field("coating", "BLOB"), {"name": "unit", "kind": "TEXT", "from": {"literal": "mg"}}],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def load_example(store):
    origin = register(store, "炉位与锭样快照", raw_example())
    return {"cartridge": origin, "blueprint": example_blueprint(origin["digest"])}


def raw_alias_example():
    """现场旧炉格名与目标炉格的合成来源。

    父表同时保存目标键行和两条旧写法行；两张子表的历史引用混用这些写法。
    """
    with image_connection() as db:
        db.executescript("""
            PRAGMA foreign_keys=OFF;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE charge (slot INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER, mass_text TEXT,
                                 FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE TABLE assay (serial INTEGER, reading INTEGER, cell TEXT, epoch INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading),
                                FOREIGN KEY (serial) REFERENCES charge(slot),
                                FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽'),
                                       ('old-r04', 3, '旧写法'), ('R04', 3, '大写写法'),
                                       ('old-r04', 9, '独立炉格');
            INSERT INTO charge VALUES (501, 'r04', 3, '1250'),
                                      (502, 'old-r04', 3, '400'),
                                      (506, 'R04', 3, '50'),
                                      (503, 'r04', 4, '1500'),
                                      (504, 's12', 4, '990'),
                                      (505, 'old-r04', 9, '100');
            INSERT INTO assay VALUES (501, 1, 'r04', 3, '留痕'),
                                     (501, 2, 'old-r04', 3, NULL),
                                     (506, 1, 'R04', 3, '大写'),
                                     (502, 1, 'r04', 3, '复测'),
                                     (503, 1, 'r04', 4, '窄槽'),
                                     (505, 1, 'old-r04', 9, '独立');
        """)
        return db.serialize()


def alias_blueprint(source):
    return {"source": source, "title": "旧炉格名收敛", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "collapse": True,
         "columns": [field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "charge", "key": ["slot"], "columns": [
            field("slot", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer")],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}],
         "converge": [{"columns": ["cell", "epoch"], "to": "heat_cell"}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("cell", "TEXT"),
            field("epoch", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["slot"]},
                     {"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}],
         "converge": [{"columns": ["cell", "epoch"], "to": "heat_cell"}]},
    ], "aliases": {"entries": [
        {"target": "heat_cell", "fields": ["cell", "epoch"], "value": ["old-r04", 3],
         "same_as": ["r04", 3], "kind": "alias", "reason": "现场确认：旧炉格名 old-r04/3 就是 r04/3"},
        {"target": "heat_cell", "fields": ["cell", "epoch"], "value": ["R04", 3],
         "same_as": ["r04", 3], "kind": "alias", "reason": "现场确认：大写写法 R04/3 也是 r04/3"},
        {"target": "heat_cell", "fields": ["cell", "epoch"], "value": ["old-r04", 9],
         "kind": "distinct", "reason": "现场确认：old-r04/9 看似同义，实际仍是独立炉格"},
    ]}}


def load_alias_example(store):
    origin = register(store, "旧炉格名快照", raw_alias_example())
    return {"cartridge": origin, "blueprint": alias_blueprint(origin["digest"])}
