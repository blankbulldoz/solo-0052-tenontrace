"""旧结构样例：部分唯一索引的行表与含生成列的表。

同一批数据刻意让部分唯一索引谓词分别取到真、假和 NULL 三种求值结果，并让
生成列在插入与更新后都应重算。样例蓝图演示三条适配路径：
- preserved：能被 STRICT DDL 保住的谓词与生成列原样重建；
- waived：主动放弃的保证写入演练凭证，并在封存前拦截；
- blocked：谓词超出可移植子集且未显式接受时，演练直接阻塞。
"""
from .cartridges import register
from .engine import image_connection


def raw_legacy_example():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE slot_tag (
                id INTEGER PRIMARY KEY,
                code TEXT,
                state TEXT,
                note TEXT
            );
            CREATE UNIQUE INDEX slot_live_uq ON slot_tag(code) WHERE state = 'live';
            CREATE UNIQUE INDEX slot_note_like_uq ON slot_tag(code) WHERE note LIKE '谓词%';
            CREATE TABLE meter_reading (
                id INTEGER PRIMARY KEY,
                qty INTEGER,
                price INTEGER,
                total INTEGER GENERATED ALWAYS AS (qty * price) VIRTUAL,
                label TEXT GENERATED ALWAYS AS (printf('x%d', qty)) STORED
            );
            CREATE TABLE probe_log (
                id INTEGER PRIMARY KEY,
                sensor TEXT,
                reading INTEGER
            );
            CREATE UNIQUE INDEX probe_open_uq ON probe_log(sensor) WHERE reading > 0;
            INSERT INTO slot_tag (id, code, state, note) VALUES
                (1, 'alpha', 'live', '谓词为真：参与唯一约束'),
                (2, 'alpha', 'dead', '普通备注：允许同码重复'),
                (3, 'alpha', NULL,   '空值备注：同样不参与约束'),
                (4, 'bravo', 'live', '另一个真值码'),
                (5, 'bravo', 'dead', '假值重复码');
            INSERT INTO meter_reading (id, qty, price) VALUES
                (1, 3, 4),
                (2, 5, 7);
            INSERT INTO probe_log (id, sensor, reading) VALUES
                (1, 'temp', 100),
                (2, 'temp', 0);
        ''')
        return db.serialize()


def keep_field(name, kind, column=None):
    return {"name": name, "kind": kind, "from": {"column": column or name}}


def slot_target(*, drop_like_index, accept=()):
    indexes = [
        {"name": "slot_live_uq", "columns": ["code"], "unique": True,
         "where": {"all": [{"column": "state", "op": "=", "value": "live"}]}},
    ]
    if not drop_like_index:
        indexes.append({"name": "slot_note_like_uq", "columns": ["code"], "unique": True,
                        "where": {"all": [{"column": "note", "op": "=", "value": "谓词"}]}})
    target = {"name": "slot_tag_v2", "source": "slot_tag", "key": ["id"], "columns": [
        keep_field("id", "INTEGER"), keep_field("code", "TEXT"),
        keep_field("state", "TEXT"), keep_field("note", "TEXT")], "indexes": indexes}
    return target, list(accept)


def meter_target(*, materialized):
    columns = [keep_field("id", "INTEGER"), keep_field("qty", "INTEGER"), keep_field("price", "INTEGER")]
    if materialized:
        columns += [keep_field("total", "INTEGER"), keep_field("label", "TEXT")]
    else:
        columns += [
            {"name": "total", "kind": "INTEGER", "from": {"column": "total"},
             "generated": {"strategy": "preserve", "mode": "virtual", "expression": "qty * price"}},
            {"name": "label", "kind": "TEXT", "from": {"column": "label"},
             "generated": {"strategy": "preserve", "mode": "stored",
                           "expression": "printf('x%d', qty)"}}]
    return {"name": "meter_reading_v2", "source": "meter_reading", "key": ["id"], "columns": columns}


def probe_target():
    return {"name": "probe_log_v2", "source": "probe_log", "key": ["id"], "columns": [
        keep_field("id", "INTEGER"), keep_field("sensor", "TEXT"), keep_field("reading", "INTEGER")],
        "indexes": [
            {"name": "probe_open_uq", "columns": ["sensor"], "unique": True,
             "where": {"all": [{"column": "reading", "op": ">", "value": 0}]}}]}


def preserved_blueprint(source):
    """可移植谓词与生成列原样重建；LIKE 谓词索引无法迁移，显式舍弃并接受。"""
    slot, accept = slot_target(drop_like_index=True,
                               accept=["partial_predicate_untranslatable"])
    return {"source": source, "title": "旧结构适配 · 全量承接", "accept_waivings": accept,
            "targets": [slot, meter_target(materialized=False), probe_target()]}


def materialized_blueprint(source):
    """生成列物化为普通 STRICT 列、LIKE 索引舍弃，主动放弃并重算保证落证。"""
    slot, accept = slot_target(drop_like_index=True, accept=[
        "partial_predicate_untranslatable", "generated_recompute_dropped"])
    return {"source": source, "title": "旧结构适配 · 物化放弃", "accept_waivings": accept,
            "targets": [slot, meter_target(materialized=True), probe_target()]}


def blocked_blueprint(source):
    """LIKE 谓词无法迁移却未声明接受，演练必须阻塞。"""
    slot, _ = slot_target(drop_like_index=True)
    return {"source": source, "title": "旧结构适配 · 未接受放弃", "accept_waivings": [],
            "targets": [slot, meter_target(materialized=False), probe_target()]}


def load_legacy_example(store):
    origin = register(store, "旧结构适配快照", raw_legacy_example())
    return {"cartridge": origin,
            "blueprint": preserved_blueprint(origin["digest"]),
            "materialized": materialized_blueprint(origin["digest"]),
            "blocked": blocked_blueprint(origin["digest"])}
