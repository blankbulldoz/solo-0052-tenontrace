"""A source snapshot built to stress ordered, shareable sample browsing.

``strata`` repeats its first key so composite ordering matters; every key column
stores integers, reals, numeric-looking text, non-numeric text and blobs in the
same column, and one of the payload columns is ``NULL`` for some rows.  Nothing
here relies on how SQLite's ``ORDER BY`` treats type-mixed keys: the workbench
imposes its own total order on top.
"""
from tenontrace.engine import image_connection


def raw_strata():
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE strata (site TEXT, marker, note TEXT,
                                 PRIMARY KEY (site, marker)) WITHOUT ROWID;
            CREATE TABLE readings (site TEXT, marker, depth INTEGER, label TEXT,
                                   PRIMARY KEY (site, marker, depth));
            CREATE TABLE pending (site TEXT, marker, note TEXT,
                                  PRIMARY KEY (site, marker)) WITHOUT ROWID;
            CREATE INDEX strata_note ON strata(note);
        ''')
        markers = [
            1, 2.5, '007', '10', '7', 11, 'a', b'\x07', 12.75, 13,
            'A', b'A', 2, '02', -1, 'z',
        ]
        db.executemany("INSERT INTO strata VALUES ('north',?,?)",
                       [(marker, None if index % 3 else f'note-{index}')
                        for index, marker in enumerate(markers)])
        db.executemany("INSERT INTO strata VALUES ('south',?,?)",
                       [(marker, 'south' if index % 2 else None)
                        for index, marker in enumerate(markers[:9])])
        db.executemany("INSERT INTO readings VALUES ('north',?,?,?)",
                       [(marker, depth, None if depth % 2 else f'{depth}')
                        for marker in markers[:6] for depth in range(4)])
        return db.serialize()


def strata_source():
    """返回一份双层来源字节：主样本与另一份字节不同、表名相同的干扰来源。"""
    data = raw_strata()
    with image_connection() as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE strata (site TEXT, marker, note TEXT,
                                 PRIMARY KEY (site, marker)) WITHOUT ROWID;
            CREATE TABLE readings (site TEXT, marker, depth INTEGER, label TEXT,
                                   PRIMARY KEY (site, marker, depth));
        ''')
        db.executemany("INSERT INTO strata VALUES (?,?,?)",
                       [('north', 1, 'x'), ('north', 2, 'y'), ('south', 1, 'z')])
        db.executemany("INSERT INTO readings VALUES ('north',?,?,?)",
                       [(1, depth, None) for depth in range(3)])
        other = db.serialize()
    return {"data": data, "other": other, "strata_rows": 25, "reading_rows": 24}
