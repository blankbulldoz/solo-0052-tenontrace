from .cartridges import register
from .engine import image_connection


def raw_example():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                               mass_text TEXT, batch_ref TEXT, unit_label TEXT, coating BLOB,
                               FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX ingot_furnace ON ingot(cell, epoch);
            CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading), FOREIGN KEY (serial) REFERENCES ingot(serial));
            INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
            INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', 'mg', x'00F3'),
                                     (402, 'r04', 4, '1500', 'slate', 'mg', NULL),
                                     (403, 's12', 4, '990', 'opal', 'mg', x'11'),
                                     (404, NULL, 4, '100', NULL, 'mg', NULL);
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


def alias_blueprint(source):
    return {"source": source, "title": "锭样库第二版（显式回填）", "targets": [
        {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
            field("cell", "TEXT"), field("epoch", "INTEGER"), field("note", "TEXT")],
         "indexes": [{"name": "heat_epoch", "columns": ["epoch"]}]},
        {"name": "cast_piece", "source": "ingot", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"), field("epoch", "INTEGER"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"), field("batch_ref", "TEXT"),
            field("coating", "BLOB"), field("unit", "TEXT", "unit_label")],
         "indexes": [{"name": "piece_heat", "columns": ["cell", "epoch"]}],
         "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
        {"name": "assay_log", "source": "assay", "key": ["serial", "reading"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def review_blueprint(source):
    plan = example_blueprint(source)
    plan["title"] = "锭样库第二版（复核留档）"
    return plan


def load_example(store):
    origin = register(store, "炉位与锭样快照", raw_example())
    return {"cartridge": origin, "blueprint": example_blueprint(origin["digest"]),
            "alias": alias_blueprint(origin["digest"]), "review": review_blueprint(origin["digest"])}
