from .engine import image_connection


def raw_backfill_example():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE furnace (cell TEXT, epoch INTEGER, scale_id TEXT, tare_text TEXT, note TEXT,
                                  PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
            CREATE TABLE reading (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                                  gross_text TEXT, memo TEXT,
                                  FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
            CREATE INDEX reading_cell ON reading(cell, epoch);
            CREATE TABLE check_log (serial INTEGER, slot INTEGER, cell TEXT, epoch INTEGER,
                                    gross_text TEXT, note TEXT, PRIMARY KEY (serial, slot),
                                    FOREIGN KEY (serial) REFERENCES reading(serial));
            INSERT INTO furnace VALUES ('r04', 3, 'old-3', NULL, '返烧'),
                                       ('r04', 4, 'old-4', NULL, '旧秤'),
                                       ('s12', 4, 'old-4', '-', '窄槽'),
                                       ('t02', 1, NULL, NULL, '无补值');
            INSERT INTO reading VALUES (501, 'r04', 3, NULL, '明确缺测'),
                                      (502, 'r04', 4, '0', '合法零值'),
                                      (503, 'r04', 4, '   ', '旧秤空读数'),
                                      (504, 's12', 4, '990', '原值'),
                                      (505, 's12', 4, '-', '旧秤空读数'),
                                      (506, 't02', 1, NULL, '缺炉格补值');
            INSERT INTO check_log VALUES (501, 1, 'r04', 3, NULL, '复测缺测'),
                                         (502, 1, 'r04', 4, '0', '复测零值'),
                                         (504, 1, 's12', 4, '-', '复测空读数');
        ''')
        return db.serialize()


def blueprint_for(source, unresolved="block"):
    return {
        "source": source,
        "title": "旧铸样库回填",
        "references": {"old_scale": {"key": ["cell", "epoch"], "entries": [
            {"cell": "r04", "epoch": 3, "value": 1200, "markers": ["", "  ", "—"]},
            {"cell": "r04", "epoch": 4, "value": 1500, "markers": ["   "]},
            {"cell": "s12", "epoch": 4, "value": 990, "markers": ["-"]},
        ]}},
        "targets": [
            {"name": "heat_cell", "source": "furnace", "key": ["cell", "epoch"], "columns": [
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "scale_id", "kind": "TEXT", "from": {"column": "scale_id"}},
                {"name": "tare_mg", "kind": "INTEGER",
                 "from": {"column": "tare_text", "cast": "text_integer",
                          "fill": {"reference": "old_scale", "unresolved": unresolved}}}]},
            {"name": "reading_copy", "source": "reading", "key": ["serial"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "cell", "kind": "TEXT", "from": {"column": "cell"}},
                {"name": "epoch", "kind": "INTEGER", "from": {"column": "epoch"}},
                {"name": "mass_mg", "kind": "INTEGER",
                 "from": {"column": "gross_text", "cast": "text_integer",
                          "fill": {"reference": "old_scale", "unresolved": unresolved}}},
                {"name": "memo", "kind": "TEXT", "from": {"column": "memo"}}],
             "foreign": [{"columns": ["cell", "epoch"], "table": "heat_cell", "references": ["cell", "epoch"]}]},
            {"name": "check_copy", "source": "check_log", "key": ["serial", "slot"], "columns": [
                {"name": "serial", "kind": "INTEGER", "from": {"column": "serial"}},
                {"name": "slot", "kind": "INTEGER", "from": {"column": "slot"}},
                {"name": "mass_mg", "kind": "INTEGER",
                 "from": {"column": "gross_text", "cast": "text_integer",
                          "fill": {"reference": "old_scale", "unresolved": unresolved}}},
                {"name": "note", "kind": "TEXT", "from": {"column": "note"}}],
             "foreign": [{"columns": ["serial"], "table": "reading_copy", "references": ["serial"]}]},
        ],
    }


def load_backfill_example(store, unresolved="block"):
    from .cartridges import register

    origin = register(store, "旧铸样库快照", raw_backfill_example())
    return {"cartridge": origin, "blueprint": blueprint_for(origin["digest"], unresolved)}
