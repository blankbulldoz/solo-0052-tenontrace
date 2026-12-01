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


def raw_feedback():
    """One library exercising every rehearsal finding class at once.

    Deliberately declares no source-side foreign keys: the source is a physical
    export and referential facts are only imposed by the target plan, so both
    the contingent child and the genuine orphan pass registration.

    * heat cells: cell ``k09`` carries a non-numeric epoch text (bad integer);
    * pieces 5101/5102 share batch_ref ``dup`` (unique-key collision);
    * piece 5103 points at the rejected heat cell (suspected orphan, contingent
      on the parent row failing to load — not a source data fault by itself);
    * piece 5104 points at heat cell ``z77/7`` which exists nowhere in the
      source image (a genuine orphan, independently confirmable).
    """
    with image_connection() as db:
        db.executescript('''
            CREATE TABLE heat_cell_src (cell TEXT PRIMARY KEY, epoch_text TEXT, note TEXT) WITHOUT ROWID;
            CREATE TABLE piece_src (serial INTEGER PRIMARY KEY, cell TEXT, mass_text TEXT, batch_ref TEXT);
            CREATE TABLE assay_src (serial INTEGER PRIMARY KEY, reading INTEGER, memo TEXT);
            INSERT INTO heat_cell_src VALUES ('a10', '3', '稳'), ('k09', 'N/A', '坏整数父行');
            INSERT INTO piece_src VALUES (5101, 'a10', '1200', 'dup'),
                                         (5102, 'a10', '1300', 'dup'),
                                         (5103, 'k09', '900', 'opal'),
                                         (5104, 'z77', '700', 'jade'),
                                         (5105, 'a10', '500', 'slate');
            INSERT INTO assay_src VALUES (5101, 1, '留痕'), (5105, 1, '复测');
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


def feedback_blueprint(source):
    return {"source": source, "title": "反馈库问题分类演练", "targets": [
        {"name": "heat_cell", "source": "heat_cell_src", "key": ["cell"], "columns": [
            field("cell", "TEXT"),
            field("epoch", "INTEGER", "epoch_text", cast="text_integer"),
            field("note", "TEXT")]},
        {"name": "cast_piece", "source": "piece_src", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("cell", "TEXT"),
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"), field("batch_ref", "TEXT")],
         "indexes": [{"name": "piece_batch_uq", "columns": ["batch_ref"], "unique": True}],
         "foreign": [{"columns": ["cell"], "table": "heat_cell", "references": ["cell"]}]},
        {"name": "assay_log", "source": "assay_src", "key": ["serial"], "columns": [
            field("serial", "INTEGER"), field("reading", "INTEGER"), field("memo", "TEXT")],
         "foreign": [{"columns": ["serial"], "table": "cast_piece", "references": ["serial"]}]},
    ]}


def load_example(store):
    origin = register(store, "炉位与锭样快照", raw_example())
    return {"cartridge": origin, "blueprint": example_blueprint(origin["digest"])}


def load_feedback(store):
    origin = register(store, "反馈库：坏整数、唯一碰撞与孤立行", raw_feedback())
    return {"cartridge": origin, "blueprint": feedback_blueprint(origin["digest"])}
