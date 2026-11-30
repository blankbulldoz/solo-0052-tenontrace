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


def raw_example_v2():
    """供应方第二周交付：列名变更、新增毛重列与新表，化验表丢失外键声明。"""
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, remark TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               net_mass_text TEXT, gross_mass_text TEXT, batch_code TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, comment TEXT,
                                PRIMARY KEY (serial, reading));
            CREATE TABLE supplier_note (code TEXT PRIMARY KEY, detail TEXT);
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽'), ('s12', 5, '夜班');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1250', '1250', 'slate', x'00F3'),
                                     (402, 'r04', 4, '1500', '1500', 'slate', NULL),
                                     (403, 's12', 4, '990', '990', 'opal', x'11'),
                                     (404, NULL, 4, '100', '100', NULL, NULL),
                                     (405, 's12', 5, '700', '740', 'opal', x'22'),
                                     (406, NULL, 4, '80', '95', NULL, '透明');
            INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测'),
                                     (405, 1, '首检'), (499, 1, '孤立');
            INSERT INTO supplier_note VALUES ('wk47', '质量列改名并补毛重'), ('wk48', '化验表外键声明待补');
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


def load_example(store, revision=1):
    if revision == 2:
        return {"cartridge": register(store, "炉位与锭样快照（第二周）", raw_example_v2()), "blueprint": None}
    origin = register(store, "炉位与锭样快照", raw_example())
    return {"cartridge": origin, "blueprint": example_blueprint(origin["digest"])}
