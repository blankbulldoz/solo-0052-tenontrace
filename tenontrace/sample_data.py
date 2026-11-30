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


LOT_ROWS_V1 = [("a", 1, "p-101", "主窑"), ("a", 2, "p-102", None), ("b", 1, None, "备用")]
PIECE_ROWS_V1 = [("p-101", "a", 1, "640", b"\x01"), ("p-102", "a", 2, "655", None),
                 ("p-103", "b", 1, "610", b"\x02"), ("p-104", "a", 2, "625", b"\x03")]
# 第二版：加一行 p-105；窑位 (a,2) 删行后以同名键重新登记（改挂头件、补备注）。
LOT_ROWS_V2 = [("a", 1, "p-101", "主窑"), ("a", 2, "p-104", "改挂"), ("b", 1, None, "备用")]
PIECE_ROWS_V2 = PIECE_ROWS_V1 + [("p-105", "b", 1, "600", b"\x04")]
# 第三版：删除 p-102（无引用，编号应退休保留）。第四版：同名键 p-102 重新登记（属性已变，重发原编号）。
LOT_ROWS_V3 = LOT_ROWS_V2
PIECE_ROWS_V3 = [row for row in PIECE_ROWS_V2 if row[0] != "p-102"]
LOT_ROWS_V4 = LOT_ROWS_V3
PIECE_ROWS_V4 = PIECE_ROWS_V3 + [("p-102", "a", 2, "657", b"\x09")]


def raw_surrogate(lots, pieces):
    with image_connection() as db:
        db.executescript('''
            CREATE TABLE lot (line TEXT, batch INTEGER, head TEXT, note TEXT,
                              PRIMARY KEY (line, batch),
                              FOREIGN KEY (head) REFERENCES piece(serial)) WITHOUT ROWID;
            CREATE TABLE piece (serial TEXT PRIMARY KEY, line TEXT, batch INTEGER,
                                mass_text TEXT, stamp BLOB,
                                FOREIGN KEY (line, batch) REFERENCES lot(line, batch)) WITHOUT ROWID;
        ''')
        db.executemany("INSERT INTO lot VALUES (?,?,?,?)", lots)
        db.executemany("INSERT INTO piece VALUES (?,?,?,?,?)", pieces)
        return db.serialize()


def raw_surrogate_v1():
    return raw_surrogate(LOT_ROWS_V1, PIECE_ROWS_V1)


def raw_surrogate_v2():
    return raw_surrogate(LOT_ROWS_V2, PIECE_ROWS_V2)


def raw_surrogate_v3():
    return raw_surrogate(LOT_ROWS_V3, PIECE_ROWS_V3)


def raw_surrogate_v4():
    return raw_surrogate(LOT_ROWS_V4, PIECE_ROWS_V4)


def surrogate_blueprint(source):
    return {"source": source, "title": "窑位与陶件代理键版", "targets": [
        {"name": "lot_cell", "source": "lot", "key": ["lot_id"], "columns": [
            {"name": "lot_id", "kind": "INTEGER", "from": {"surrogate": "lot"}},
            field("line", "TEXT"), field("batch", "INTEGER"),
            {"name": "head_piece", "kind": "INTEGER", "from": {"surrogate": "piece", "columns": ["head"]}},
            field("note", "TEXT")],
         "indexes": [{"name": "lot_natural", "columns": ["line", "batch"], "unique": True}],
         "foreign": [{"columns": ["head_piece"], "table": "piece_unit", "references": ["piece_id"]}]},
        {"name": "piece_unit", "source": "piece", "key": ["piece_id"], "columns": [
            {"name": "piece_id", "kind": "INTEGER", "from": {"surrogate": "piece"}},
            field("serial", "TEXT"),
            {"name": "lot_id", "kind": "INTEGER", "required": True,
             "from": {"surrogate": "lot", "columns": ["line", "batch"]}},
            field("mass_mg", "INTEGER", "mass_text", cast="text_integer"),
            field("stamp", "BLOB")],
         "indexes": [{"name": "piece_natural", "columns": ["serial"], "unique": True}],
         "foreign": [{"columns": ["lot_id"], "table": "lot_cell", "references": ["lot_id"]}]},
    ]}
