"""同一来源冻结两版候选，验证按来源身份的逐行对照。

来源快照（四张表，全部来自同一份冻结字节）：

identity_probe（主键 probe_id）
  101 读数 10 备注 ok    — 一对一换键（101 -> 9001），内容不变        -> key_changed
  102 读数 20 备注 warm  — 键不变，原值变化（20 -> 22）               -> content_changed
  103 读数 50 备注 old   — 键与值都无法对上原值（-> 7777 且整行改写） -> replaced
  104 读数 60 备注 same  — 两版完全一致                               -> identical
station_probe（主键 probe_id，含 station 分组列）
  201 station_b 读数 30 — 与 202 两个旧键汇成 station_b 一个新方案行  -> merged
  202 station_b 读数 40 — 同上
  203 station_c 读数 70 — 独立分组，非键读数保持 70，仅键由 203 改为 station_c -> key_changed
retired_probe（主键 probe_id）
  p7 only_left          — 仅第一版投影，第二版显式舍弃                -> unpaired_left
solo_note（主键 note_id）
  n1 only_right         — 仅第二版投影                                -> unpaired_right

第二版用三张目标表分别承载：一对一换键/改值/替换（piece_v2）、两键合并（station_v2）、
右侧新增（note_v2）。对照结论同时出现身份延续、合并组和两侧无法配对；机器输出以
key_changed 与 replaced 两个 state 区分“键变了”和“行被替换”。
"""
from tenontrace.engine import image_connection

TITLE = "身份延续演练快照"


def raw_snapshot():
    with image_connection() as db:
        db.executescript('''
            CREATE TABLE identity_probe (probe_id INTEGER PRIMARY KEY, reading INTEGER NOT NULL,
                                         memo TEXT) WITHOUT ROWID;
            CREATE TABLE station_probe (probe_id INTEGER PRIMARY KEY, station TEXT NOT NULL,
                                        reading INTEGER NOT NULL, memo TEXT) WITHOUT ROWID;
            CREATE TABLE retired_probe (probe_id TEXT PRIMARY KEY, label TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE solo_note (note_id TEXT PRIMARY KEY, note TEXT NOT NULL) WITHOUT ROWID;
            INSERT INTO identity_probe VALUES
                (101, 10, 'ok'),
                (102, 20, 'warm'),
                (103, 50, 'old'),
                (104, 60, 'same');
            INSERT INTO station_probe VALUES
                (201, 'station_b', 30, 'ok'),
                (202, 'station_b', 40, 'hold'),
                (203, 'station_c', 70, 'keep');
            INSERT INTO retired_probe VALUES ('p7', 'only_left');
            INSERT INTO solo_note VALUES ('n1', 'only_right');
        ''')
        return db.serialize()


def _column(name, kind, column=None, cast="keep"):
    return {"name": name, "kind": kind, "from": {"column": column or name, "cast": cast}}


def plan_v1(source):
    """第一版：逐行投影前三张表，舍弃 solo_note。"""
    return {"source": source, "title": "探测读数第一版", "omit": ["solo_note"], "targets": [
        {"name": "piece_v1", "source": "identity_probe", "key": ["probe_id"], "columns": [
            _column("probe_id", "INTEGER"), _column("reading", "INTEGER"), _column("memo", "TEXT")]},
        {"name": "station_v1", "source": "station_probe", "key": ["probe_id"], "columns": [
            _column("probe_id", "INTEGER"), _column("station", "TEXT"),
            _column("reading", "INTEGER"), _column("memo", "TEXT")]},
        {"name": "retired_v1", "source": "retired_probe", "key": ["probe_id"], "columns": [
            _column("probe_id", "TEXT"), _column("label", "TEXT")]},
    ]}


def plan_v2(source):
    """第二版：换键/改值/替换、两键合并、右侧新增，并舍弃 retired_probe。"""
    return {"source": source, "title": "探测读数第二版", "omit": ["retired_probe"], "targets": [
        {
            "name": "piece_v2", "source": "identity_probe", "key": ["piece_id"],
            # 101 -> 9001（一对一换键，内容不变）；103 -> 7777（换键并整体改写，行被替换）。
            "key_map": {"piece_id": {"101": 9001, "102": 102, "103": 7777, "104": 104}},
            # 102 读数原值变化（20 -> 22，键保持）；103 非键列全部改写。
            "value_map": {
                "reading": {"102": 22, "103": 99},
                "memo": {"103": "rewritten"},
            },
            "columns": [
                {"name": "piece_id", "kind": "INTEGER", "from": {"column": "probe_id"}},
                _column("reading", "INTEGER"),
                _column("memo", "TEXT"),
            ],
        },
        {
            "name": "station_v2", "source": "station_probe", "key": ["station"],
            "merge": {
                "groups": [{"column": "station"}],
                "aggregates": [
                    {"name": "reading", "column": "reading", "aggregate": "first"},
                    {"name": "memo", "column": "memo", "aggregate": "first"},
                    {"name": "reading_total", "column": "reading", "aggregate": "sum"},
                    {"name": "sample_count", "column": "probe_id", "aggregate": "count"},
                ],
            },
            "columns": [
                {"name": "station", "kind": "TEXT", "required": True, "from": {"column": "station"}},
                {"name": "reading", "kind": "INTEGER", "from": {"column": "reading"}},
                {"name": "memo", "kind": "TEXT", "from": {"column": "memo"}},
                {"name": "reading_total", "kind": "INTEGER", "from": {"column": "reading"}},
                {"name": "sample_count", "kind": "INTEGER", "from": {"column": "probe_id"}},
            ],
        },
        {"name": "note_v2", "source": "solo_note", "key": ["note_id"], "columns": [
            _column("note_id", "TEXT"), _column("note", "TEXT")]},
    ]}
