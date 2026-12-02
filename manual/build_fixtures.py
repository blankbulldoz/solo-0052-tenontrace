"""构造接入手册使用的三个真实 SQLite 快照及其整理产物。

运行方式（在仓库根目录）：
    python3 -I manual/build_fixtures.py

产物全部写入 manual/fixtures/，互不覆盖；脚本可重复执行。
所有快照均为回滚日志格式（journal_mode=DELETE 后 VACUUM），
与工作台 /api/cartridges 入口要求的文件头一致。
"""
import os
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "fixtures"


def fresh(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def seal_rollback(db: sqlite3.Connection, path: Path) -> None:
    """以回滚日志格式落盘：关闭 WAL、检查点、VACUUM 后重开校验文件头。"""
    db.commit()
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("VACUUM")
    db.commit()
    db.close()
    raw = path.read_bytes()
    assert raw[:16] == b"SQLite format 3\x00"
    # 偏移 18..19：01 01 表示回滚日志格式；02 02 表示 WAL 格式。
    assert raw[18:20] == b"\x01\x01", f"{path.name} 不是回滚日志格式"


# ---------------------------------------------------------------- 案例 1
def build_case1_clean_composite(path: Path) -> None:
    """正常库：复合主键、复合外键、普通/表达式/部分索引，全部非空。"""
    db = fresh(path)
    db.executescript("""
        CREATE TABLE production_line (
            line_code TEXT NOT NULL,
            site_code TEXT NOT NULL,
            line_name TEXT NOT NULL,
            PRIMARY KEY (line_code, site_code)
        ) WITHOUT ROWID;

        CREATE TABLE kiln_chamber (
            line_code TEXT NOT NULL,
            site_code TEXT NOT NULL,
            chamber_no INTEGER NOT NULL,
            inner_temp_c INTEGER,
            PRIMARY KEY (line_code, site_code, chamber_no),
            FOREIGN KEY (line_code, site_code)
                REFERENCES production_line(line_code, site_code)
        ) WITHOUT ROWID;

        CREATE INDEX chamber_temp_idx
            ON kiln_chamber(inner_temp_c DESC);
        -- 表达式索引与部分索引均为来源目录支持的事实。
        CREATE INDEX chamber_name_expr_idx
            ON kiln_chamber(line_code || ':' || site_code);
        CREATE INDEX chamber_hot_partial_idx
            ON kiln_chamber(chamber_no) WHERE inner_temp_c >= 900;

        CREATE TABLE quality_reading (
            line_code TEXT NOT NULL,
            site_code TEXT NOT NULL,
            chamber_no INTEGER NOT NULL,
            reading_seq INTEGER NOT NULL,
            hardness INTEGER,
            PRIMARY KEY (line_code, site_code, chamber_no, reading_seq),
            FOREIGN KEY (line_code, site_code, chamber_no)
                REFERENCES kiln_chamber(line_code, site_code, chamber_no)
        ) WITHOUT ROWID;
    """)
    db.executemany(
        "INSERT INTO production_line VALUES (?,?,?)",
        [("l1", "site_a", "一号烧成线"),
         ("l2", "site_a", "二号烧成线"),
         ("l3", "site_b", "备用线")],
    )
    db.executemany(
        "INSERT INTO kiln_chamber VALUES (?,?,?,?)",
        [("l1", "site_a", 1, 920),
         ("l1", "site_a", 2, 880),
         ("l2", "site_a", 1, 955),
         ("l3", "site_b", 1, None)],
    )
    db.executemany(
        "INSERT INTO quality_reading VALUES (?,?,?,?,?)",
        [("l1", "site_a", 1, 1, 71),
         ("l1", "site_a", 1, 2, 74),
         ("l1", "site_a", 2, 1, 69),
         ("l2", "site_a", 1, 1, 76),
         ("l3", "site_b", 1, 1, None)],
    )
    seal_rollback(db, path)


# ---------------------------------------------------------------- 案例 2
def build_case2_null_key(path: Path) -> None:
    """旧行表：rowid 表上声明复合主键，但主键分量允许 NULL。"""
    db = fresh(path)
    db.executescript("""
        -- rowid 表：PRIMARY KEY 只是唯一索引，NULL 不参与唯一性比较。
        CREATE TABLE legacy_batch (
            line_code TEXT,
            batch_no INTEGER,
            grade TEXT,
            PRIMARY KEY (line_code, batch_no)
        );

        CREATE TABLE batch_defect (
            defect_id INTEGER PRIMARY KEY,
            line_code TEXT,
            note TEXT
        );
    """)
    db.executemany(
        "INSERT INTO legacy_batch VALUES (?,?,?)",
        [("l1", 10, "甲级"),
         ("l1", None, "待补批号"),     # batch_no 为 NULL
         (None, 12, "待补线号"),      # line_code 为 NULL
         ("l2", 10, "乙级")],
    )
    db.executemany(
        "INSERT INTO batch_defect VALUES (?,?,?)",
        [(1, "l1", "表面划痕"),
         (2, None, "无法定位批次")],
    )
    seal_rollback(db, path)


def build_case2_fixed(path_null: Path, path_fixed: Path) -> None:
    """有证据的等价整理：补键后生成显式非空主键的 WITHOUT ROWID 表。"""
    db = fresh(path_fixed)
    db.executescript("""
        CREATE TABLE legacy_batch_fixed (
            line_code TEXT NOT NULL,
            batch_no INTEGER NOT NULL,
            grade TEXT,
            PRIMARY KEY (line_code, batch_no)
        ) WITHOUT ROWID;

        CREATE TABLE batch_defect_fixed (
            defect_id INTEGER PRIMARY KEY,
            line_code TEXT,
            note TEXT
        ) WITHOUT ROWID;
    """)
    src = sqlite3.connect(path_null)
    # 整理前提（现场须留证）：补键后不存在重复的 (line_code, batch_no)。
    rows = src.execute(
        "SELECT line_code, batch_no, grade FROM legacy_batch ORDER BY rowid"
    ).fetchall()
    repaired = []
    for line_code, batch_no, grade in rows:
        repaired.append((
            line_code if line_code is not None else "line_unknown",
            batch_no if batch_no is not None else -1,
            grade,
        ))
    db.executemany("INSERT INTO legacy_batch_fixed VALUES (?,?,?)", repaired)
    db.executemany(
        "INSERT INTO batch_defect_fixed VALUES (?,?,?)",
        src.execute("SELECT defect_id, line_code, note FROM batch_defect").fetchall(),
    )
    src.close()
    seal_rollback(db, path_fixed)


# ---------------------------------------------------------------- 案例 3
def build_case3_views_triggers(path: Path) -> None:
    """旧库：含视图、触发器和审计表，接入入口会拒绝。"""
    db = fresh(path)
    db.executescript("""
        CREATE TABLE kiln_run (
            run_id INTEGER PRIMARY KEY,
            kiln_code TEXT NOT NULL,
            loaded_at TEXT NOT NULL,
            target_temp_c INTEGER NOT NULL
        );

        CREATE TABLE weight_measurement (
            run_id INTEGER NOT NULL,
            point_no INTEGER NOT NULL,
            weight_g INTEGER NOT NULL,
            PRIMARY KEY (run_id, point_no),
            FOREIGN KEY (run_id) REFERENCES kiln_run(run_id)
        ) WITHOUT ROWID;

        -- 视图：按窑次汇总称量次数与总重。
        CREATE VIEW kiln_run_summary AS
        SELECT k.run_id,
               k.kiln_code,
               count(w.point_no) AS point_count,
               coalesce(sum(w.weight_g), 0) AS total_weight_g
        FROM kiln_run k
        LEFT JOIN weight_measurement w ON w.run_id = k.run_id
        GROUP BY k.run_id, k.kiln_code;

        -- 触发器写入的审计表：旧库的写入语义由触发器维持。
        CREATE TABLE run_audit_log (
            audit_id INTEGER PRIMARY KEY,
            run_id INTEGER,
            event TEXT NOT NULL,
            old_temp INTEGER,
            new_temp INTEGER
        );

        CREATE TRIGGER trg_kiln_run_ai
        AFTER INSERT ON kiln_run
        BEGIN
            INSERT INTO run_audit_log(run_id, event, old_temp, new_temp)
            VALUES (NEW.run_id, 'insert', NULL, NEW.target_temp_c);
        END;

        CREATE TRIGGER trg_kiln_run_au
        AFTER UPDATE OF target_temp_c ON kiln_run
        BEGIN
            INSERT INTO run_audit_log(run_id, event, old_temp, new_temp)
            VALUES (NEW.run_id, 'update', OLD.target_temp_c, NEW.target_temp_c);
        END;
    """)
    db.executemany(
        "INSERT INTO kiln_run(run_id, kiln_code, loaded_at, target_temp_c) VALUES (?,?,?,?)",
        [(1, "k_a", "2026-11-02 08:00", 900),
         (2, "k_a", "2026-11-03 08:00", 910),
         (3, "k_b", "2026-11-03 20:00", 880)],
    )
    db.executemany(
        "INSERT INTO weight_measurement VALUES (?,?,?)",
        [(1, 1, 120), (1, 2, 125), (2, 1, 130), (3, 1, 118)],
    )
    seal_rollback(db, path)


def build_case3_flat(path_src: Path, path_flat: Path) -> None:
    """有证据的等价整理：视图物化为普通表，删除视图/触发器/审计表。"""
    db = fresh(path_flat)
    db.executescript("""
        CREATE TABLE kiln_run (
            run_id INTEGER NOT NULL,
            kiln_code TEXT NOT NULL,
            loaded_at TEXT NOT NULL,
            target_temp_c INTEGER NOT NULL,
            PRIMARY KEY (run_id)
        ) WITHOUT ROWID;

        CREATE TABLE weight_measurement (
            run_id INTEGER NOT NULL,
            point_no INTEGER NOT NULL,
            weight_g INTEGER NOT NULL,
            PRIMARY KEY (run_id, point_no),
            FOREIGN KEY (run_id) REFERENCES kiln_run(run_id)
        ) WITHOUT ROWID;

        -- 物化结果：读取合同与视图 kiln_run_summary 在冻结时点完全一致。
        CREATE TABLE kiln_run_summary_flat (
            run_id INTEGER NOT NULL,
            kiln_code TEXT NOT NULL,
            point_count INTEGER NOT NULL,
            total_weight_g INTEGER NOT NULL,
            PRIMARY KEY (run_id)
        ) WITHOUT ROWID;
    """)
    src = sqlite3.connect(path_src)
    db.executemany(
        "INSERT INTO kiln_run VALUES (?,?,?,?)",
        src.execute("SELECT run_id, kiln_code, loaded_at, target_temp_c FROM kiln_run").fetchall(),
    )
    db.executemany(
        "INSERT INTO weight_measurement VALUES (?,?,?)",
        src.execute("SELECT run_id, point_no, weight_g FROM weight_measurement").fetchall(),
    )
    db.executemany(
        "INSERT INTO kiln_run_summary_flat VALUES (?,?,?,?)",
        src.execute("SELECT run_id, kiln_code, point_count, total_weight_g FROM kiln_run_summary").fetchall(),
    )
    src.close()
    seal_rollback(db, path_flat)


def build_wal_demo(workdir: Path) -> Path:
    """额外演示：WAL 文件头会被入口拒绝（不属三个正式样例）。"""
    path = workdir / "wal_demo.sqlite"
    db = fresh(path)
    db.execute("CREATE TABLE wal_note(id INTEGER PRIMARY KEY, mark TEXT)")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("INSERT INTO wal_note VALUES (1, 'wal 头演示')")
    db.commit()
    db.close()
    # 故意保留 WAL 头字节：不做回滚格式整理。
    raw = path.read_bytes()
    assert raw[18:20] == b"\x02\x02"
    return path


def main() -> None:
    OUT.mkdir(exist_ok=True)
    c1 = OUT / "case1_clean_composite.sqlite"
    c2 = OUT / "case2_null_key.sqlite"
    c2f = OUT / "case2_null_key_fixed.sqlite"
    c3 = OUT / "case3_views_triggers.sqlite"
    c3f = OUT / "case3_views_triggers_flat.sqlite"

    build_case1_clean_composite(c1)
    build_case2_null_key(c2)
    build_case2_fixed(c2, c2f)
    build_case3_views_triggers(c3)
    build_case3_flat(c3, c3f)
    wal = build_wal_demo(OUT)

    for path in (c1, c2, c2f, c3, c3f, wal):
        raw = path.read_bytes()
        print(f"{path.name:38s} {len(raw):6d} bytes  header18_19={raw[18:20].hex()}")


if __name__ == "__main__":
    main()
