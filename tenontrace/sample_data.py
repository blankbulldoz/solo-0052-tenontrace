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


def raw_risk_example():
    """前 6 行正常、后 4 行集中异常：尾部分布用于演示读取预算耗尽时的下界/上界。

    来源表不带外键，因此复合引用风险完全由计划新引入；来源登记的完整性校验不会拒绝它。
    """
    with image_connection() as db:
        db.executescript('''
            CREATE TABLE zone (zone_code TEXT, zone_name TEXT, label TEXT,
                               PRIMARY KEY (zone_code)) STRICT, WITHOUT ROWID;
            CREATE UNIQUE INDEX zone_label_uq ON zone(label);
            CREATE TABLE asset (sku TEXT, zone_code TEXT, spec TEXT,
                                PRIMARY KEY (sku, zone_code)) STRICT, WITHOUT ROWID;
            CREATE UNIQUE INDEX asset_rev_uq ON asset(zone_code, sku);
            CREATE TABLE meter (meter_id TEXT, mark TEXT, reading TEXT, zone_code TEXT,
                                sku TEXT, area TEXT, seq INTEGER, note TEXT,
                                PRIMARY KEY (meter_id)) STRICT, WITHOUT ROWID;
            INSERT INTO zone VALUES ('z1', '北线', 'lab-north'), ('z2', '南线', 'lab-south'),
                                    ('z3', '备用', 'lab-spare');
            INSERT INTO asset VALUES ('a1', 'z1', '厚板'), ('a2', 'z1', '薄板'),
                                     ('a3', 'z2', '型材');
            INSERT INTO meter VALUES
                ('m1', '11', '101', 'z1', 'a1', '北线', 1, '正常'),
                ('m2', '12', '102', 'z1', 'a1', '北线', 2, NULL),
                ('m3', '13', '103', 'z1', 'a2', '北线', 3, '正常'),
                ('m4', '14', '104', 'z2', 'a3', '南线', 4, '正常'),
                ('m5', '15', '105', 'z2', 'a3', '南线', 5, NULL),
                ('m6', '16', '106', 'z1', 'a2', '北线', 6, '正常'),
                ('m7', '17', 'bad', 'z1', 'a1', '北线', 7, '文本无法转整数'),
                ('m8', '18x', '108', 'z1', 'a2', '北线', 8, '标记不是整数'),
                ('m9', '19', '109', 'z9', 'a9', '未知区', 9, '复合引用与区域均不存在'),
                ('m10', '20', '110', 'z2', 'a1', '废区', 10, '同区无此资产且区域名无效');
        ''')
        return db.serialize()


def risk_blueprint(source):
    return {"source": source, "title": "表计库风险预算版", "targets": [
        {"name": "zone_t", "source": "zone", "key": ["zone_code"], "columns": [
            field("zone_code", "TEXT"), field("zone_name", "TEXT"), field("label", "TEXT")],
         "indexes": [
             {"name": "zone_label_t_uq", "columns": ["label"], "unique": True},
             {"name": "zone_name_t_uq", "columns": ["zone_name"], "unique": True}]},
        {"name": "asset_t", "source": "asset", "key": ["sku", "zone_code"], "columns": [
            field("sku", "TEXT"), field("zone_code", "TEXT"), field("spec", "TEXT")],
         "indexes": [
             {"name": "asset_rev_t_uq", "columns": ["zone_code", "sku"], "unique": True},
             {"name": "asset_pair_t_uq", "columns": ["sku", "zone_code"], "unique": True}]},
        {"name": "meter_t", "source": "meter", "key": ["meter_id"], "columns": [
            field("meter_id", "TEXT"),
            {"name": "mark", "kind": "INTEGER", "from": {"column": "mark", "cast": "text_integer"}},
            {"name": "reading", "kind": "INTEGER", "from": {"column": "reading", "cast": "text_integer"}},
            field("zone_code", "TEXT"), field("sku", "TEXT"), field("area", "TEXT"),
            field("note", "TEXT"),
            {"name": "seq_text", "kind": "TEXT", "from": {"column": "seq", "cast": "integer_text"}},
            {"name": "raw_note", "kind": "ANY", "from": {"column": "note", "cast": "keep"}},
            {"name": "tag", "kind": "TEXT", "from": {"literal": "v2"}}],
         "foreign": [
             {"columns": ["zone_code", "sku"], "table": "asset_t", "references": ["zone_code", "sku"]},
             {"columns": ["zone_code"], "table": "zone_t", "references": ["zone_code"]},
             {"columns": ["area"], "table": "zone_t", "references": ["zone_name"]}]},
    ]}
