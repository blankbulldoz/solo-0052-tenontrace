#!/usr/bin/env python3
"""
r049 补充探针：PRAGMA legacy_alter_table 对 RENAME 改写范围的影响（SQLite 3.40.1 实测）。

复现：
  python3 -I discussions/r049-fast-path/lab/legacy_alter_probe.py \
    2>&1 | tee discussions/r049-fast-path/evidence/legacy-alter.txt

背景：榫谱接入范围拒绝视图/触发器，所以快路的改写面主要是 FK 与索引；
但快路实现不应把“默认会改写”当作跨版本隐式保证，本探针给出 3.40.1 的事实边界。
"""
import os
import sqlite3
import tempfile
from pathlib import Path

print("sqlite lib:", sqlite3.sqlite_version)
work = Path(tempfile.mkdtemp(prefix="r049-legacy-"))
print("workdir:", work)


def build(path: Path, legacy: int) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute(f"PRAGMA legacy_alter_table={legacy}")
    print(f"\n===== legacy_alter_table={legacy} (readback={db.execute('PRAGMA legacy_alter_table').fetchone()[0]}) =====")
    db.executescript("""
    CREATE TABLE p(id INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE c(id INTEGER PRIMARY KEY, pid INTEGER REFERENCES p(id));
    CREATE VIEW v_p AS SELECT id, name FROM p;
    CREATE TRIGGER t_c AFTER INSERT ON c BEGIN
      UPDATE p SET name = name WHERE id = new.pid;
    END;
    INSERT INTO p VALUES (1,'a');
    INSERT INTO c VALUES (10,1);
    """)
    return db


for legacy in (0, 1):
    db = build(work / f"leg{legacy}.sqlite", legacy)
    db.execute("ALTER TABLE p RENAME TO p2")
    print("p2 DDL :", db.execute("SELECT sql FROM sqlite_master WHERE name='p2'").fetchone()[0])
    print("c  DDL :", db.execute("SELECT sql FROM sqlite_master WHERE name='c'").fetchone()[0])
    print("view   :", db.execute("SELECT sql FROM sqlite_master WHERE name='v_p'").fetchone()[0])
    print("trigger:", db.execute("SELECT sql FROM sqlite_master WHERE name='t_c'").fetchone()[0])
    print("FK list c:", list(db.execute("PRAGMA foreign_key_list(c)")))
    print("foreign_key_check:", list(db.execute("PRAGMA foreign_key_check")))
    try:
        print("view query:", list(db.execute("SELECT * FROM v_p")))
    except sqlite3.Error as exc:
        print("view query ERROR:", type(exc).__name__, exc)
    try:
        db.execute("INSERT INTO c VALUES (11,1)")
        print("trigger insert ok; p2 rows:", list(db.execute("SELECT * FROM p2")))
    except sqlite3.Error as exc:
        print("trigger insert ERROR:", type(exc).__name__, exc)
    db.close()

print("\n结论（3.40.1）：")
print("- 默认 legacy=0：RENAME TABLE 同时改写 FK 父名、视图与触发器中的表名，全部继续可用。")
print("- legacy=1：视图/触发器中的旧表名不改写并报 no such table；本次实测 FK 父名仍被改写。")
print("- 工程含义：快路必须显式保持默认模式并在改名后重采目录+foreign_key_check 断言，不依赖隐式行为。")
