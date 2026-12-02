#!/usr/bin/env python3
"""
r049「迁移快路」对照实验运行器（榫谱 TenonTrace / 铸样锭样）

在真实 SQLite（Python sqlite3 绑定的引擎，本环境为 3.40.1）上复现并测量：
  Stage 1  落地与工作台完全相同的铸样三表十行源字节（sha256 与 walkthrough 一致）
  Stage 2  情形 A 纯改名：原位 ALTER RENAME（表/列/复合键分量/外键列），
           校验引用改写、约束、内容指纹、FK 强制、反向回退成本
  Stage 3  改名合同的另一条实现：CREATE+逐行拷贝（重建），与原位 ALTER 做内容指纹对照
  Stage 4  情形 B 前置：SQLite 不支持改类型/改复合键的语法证据；SQL CAST 静默截断；
           榫谱 text_integer 规范规则的判定
  Stage 5  情形 B：官方 12 步原位重建（TEXT->INTEGER + 复合键改 (cell,epoch,serial)），
           FK OFF 纪律、FK ON 下重建失败与原子回滚、事务内 pragma 无效、STRICT 强制
  Stage 6  规模化输入（默认 150k 锭样行 + 300k 化验行）：并发写者/读者测停写窗口，
           改名 vs 重建时序，以及三种回退成本（反向 DDL / 文件备份恢复 / 指针切换）
  Stage 7  驱动真实榫谱管线：冻结 -> 演练凭证 -> 封存 -> 通道切换 -> 回退 -> 履历，
           取真实 receipt 指纹与通道代数证据

复现：
  python3 -I discussions/r049-fast-path/lab/casting_lab.py \
      2>&1 | tee discussions/r049-fast-path/evidence/lab-transcript.txt
可选 --rows N 调整 Stage 6 规模。仅依赖标准库与仓库内 tenontrace 包。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent          # .../discussions/r049-fast-path/lab
DISC = HERE.parent                              # .../discussions/r049-fast-path
REPO = DISC.parent.parent                       # /workspace
sys.path.insert(0, str(REPO))

from tenontrace.errors import DomainError                 # noqa: E402
from tenontrace.fingerprints import RowEvidence           # noqa: E402
from tenontrace.projection import converted, projected          # noqa: E402
from tenontrace.sample_data import example_blueprint, raw_example  # noqa: E402
from tenontrace.wire import digest as sha256_hex          # noqa: E402

KNOWN_SOURCE_DIGEST = "c88b89d21046838b92ef379b4d1dfb3d6b6362932ab47e700b67eb02fda0c710"

RESULTS: dict = {"checks": [], "timings": {}}


def say(*args) -> None:
    print(*args, flush=True)


def banner(title: str) -> None:
    say("\n" + "#" * 86)
    say("# " + title)
    say("#" * 86)


def kv(key: str, value) -> None:
    say(f"    - {key}: {value}")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    say(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))
    if not ok:
        raise AssertionError(f"check failed: {name} {detail}")


def timed(label: str, fn):
    t0 = time.perf_counter()
    out = fn()
    dt = time.perf_counter() - t0
    RESULTS["timings"][label] = round(dt, 4)
    kv(f"耗时 {label}", f"{dt * 1000:.1f} ms")
    return out, dt


def connect(path: Path, *, fk: bool = False) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), isolation_level=None)  # 显式事务由脚本控制
    db.row_factory = sqlite3.Row
    db.execute(f"PRAGMA busy_timeout=120000")
    if fk:
        db.execute("PRAGMA foreign_keys=ON")
    return db


def catalog_facts(db: sqlite3.Connection) -> dict:
    table_list = {r[1]: {"type": r[2], "ncol": r[3], "wr": r[4], "strict": r[5]}
                  for r in db.execute("PRAGMA table_list")}
    facts: dict = {}
    for name, sql in db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        info = list(db.execute(f'PRAGMA table_info("{name}")'))
        pk = [r[1] for r in sorted((r[5], r[1]) for r in info if r[5] > 0)]
        fks = [{"id": r[0], "slot": r[1], "parent": r[2], "local": r[3],
                "remote": r[4], "on_update": r[5], "on_delete": r[6]}
               for r in db.execute(f'PRAGMA foreign_key_list("{name}")')]
        indexes = []
        for r in db.execute(f'PRAGMA index_list("{name}")'):
            cols = [x[2] for x in db.execute(f'PRAGMA index_xinfo("{r[1]}")') if x[5]]
            indexes.append({"name": r[1], "unique": bool(r[2]), "origin": r[3], "columns": cols})
        tl = table_list.get(name, {})
        facts[name] = {"sql": sql, "columns": [(r[1], r[2], bool(r[3])) for r in info],
                       "pk": pk, "fks": fks, "indexes": indexes,
                       "without_rowid": bool(tl.get("wr")), "strict": bool(tl.get("strict"))}
    return facts


def print_catalog(facts: dict, title: str) -> None:
    say(f"    -- 目录事实：{title}")
    for name, f in facts.items():
        say(f"      table {name}: strict={f['strict']} without_rowid={f['without_rowid']} pk={f['pk']}")
        say(f"        columns={[(c[0], c[1]) for c in f['columns']]}")
        for fk in f["fks"]:
            say(f"        FK #{fk['id']} -> {fk['parent']} ({fk['local']}) "
                f"REFERENCES ({fk['remote']}) actions={fk['on_update']}/{fk['on_delete']}")
        for ix in f["indexes"]:
            say(f"        index {ix['name']} unique={ix['unique']} origin={ix['origin']} cols={ix['columns']}")


def content_fp(db: sqlite3.Connection, table: str, columns: list[str], key: list[str]) -> dict:
    ev = RowEvidence()
    qcols = ",".join(f'"{c}"' for c in columns)
    order = ",".join(f'"{k}" COLLATE BINARY' for k in key)
    for row in db.execute(f'SELECT {qcols} FROM "{table}" ORDER BY {order}'):
        ev.add(tuple(row))
    return ev.result()


def expect_sql_error(label: str, fn) -> str:
    try:
        fn()
    except sqlite3.Error as exc:
        msg = f"{type(exc).__name__}: {exc}"
        say(f"    [预期的原位限制] {label} -> {msg}")
        return msg
    raise AssertionError(f"expected SQLite error for {label}, but statement succeeded")


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    for suffix in ("-wal", "-shm"):
        p = Path(str(dst) + suffix)
        if p.exists():
            p.unlink()


# ----------------------------------------------------------------------------- Stage 1
def stage1(work: Path) -> Path:
    banner("Stage 1 铸样源库（tenontrace.sample_data.raw_example 的同一字节）")
    data = raw_example()
    digest = sha256_hex(data)
    kv("sqlite 引擎版本", sqlite3.sqlite_version)
    kv("raw_example 字节数", len(data))
    kv("源字节 sha256", digest)
    check("源摘要与 examples.walkthrough 登记一致", digest == KNOWN_SOURCE_DIGEST, KNOWN_SOURCE_DIGEST)
    src = work / "zhu-yang-source.sqlite"
    src.write_bytes(data)
    db = connect(src)
    kv("行数", {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
               for t in ("furnace", "ingot", "assay")})
    facts = catalog_facts(db)
    print_catalog(facts, "迁移前原报表（PRAGMA 目录事实）")
    db.close()
    return src


# ----------------------------------------------------------------------------- Stage 2
RENAME_A_FORWARD = [
    "ALTER TABLE furnace RENAME TO heat_cell",
    "ALTER TABLE heat_cell RENAME COLUMN epoch TO epoch_no",
    "ALTER TABLE heat_cell RENAME COLUMN note TO remark",
    "ALTER TABLE ingot RENAME TO cast_piece",
    "ALTER TABLE cast_piece RENAME COLUMN epoch TO heat_epoch",
    "ALTER TABLE cast_piece RENAME COLUMN batch_ref TO batch_code",
    "ALTER TABLE assay RENAME TO assay_log",
]
RENAME_A_REVERSE = [
    "ALTER TABLE assay_log RENAME TO assay",
    "ALTER TABLE cast_piece RENAME COLUMN batch_code TO batch_ref",
    "ALTER TABLE cast_piece RENAME COLUMN heat_epoch TO epoch",
    "ALTER TABLE cast_piece RENAME TO ingot",
    "ALTER TABLE heat_cell RENAME COLUMN remark TO note",
    "ALTER TABLE heat_cell RENAME COLUMN epoch_no TO epoch",
    "ALTER TABLE heat_cell RENAME TO furnace",
]
A_BEFORE = {
    "furnace": ("furnace", ["cell", "epoch", "note"], ["cell", "epoch"]),
    "ingot": ("ingot", ["serial", "cell", "epoch", "mass_text", "batch_ref", "coating"], ["serial"]),
    "assay": ("assay", ["serial", "reading", "memo"], ["serial", "reading"]),
}
A_AFTER = {
    "heat_cell": ("heat_cell", ["cell", "epoch_no", "remark"], ["cell", "epoch_no"]),
    "cast_piece": ("cast_piece", ["serial", "cell", "heat_epoch", "mass_text", "batch_code", "coating"], ["serial"]),
    "assay_log": ("assay_log", ["serial", "reading", "memo"], ["serial", "reading"]),
}


def stage2(src: Path, work: Path) -> dict:
    banner("Stage 2 情形 A 纯改名：原位 ALTER 快路（10 行铸样）")
    path = work / "case-a-alter.sqlite"
    copy_file(src, path)
    db = connect(path)
    before_fp = {k: content_fp(db, *spec) for k, spec in A_BEFORE.items()}
    say("    迁移前内容指纹（与榫谱 RowEvidence 同一算法）：")
    for k, v in before_fp.items():
        kv(f"before {k}", f"rows={v['rows']} sha256={v['content_sha256'][:16]}…")

    def forward():
        db.execute("BEGIN")
        for sql in RENAME_A_FORWARD:
            say(f"      SQL> {sql}")
            db.execute(sql)
        db.execute("COMMIT")
    _, dt = timed("A-forward 七句 ALTER 同一事务", forward)
    RESULTS["timings"]["caseA_forward_ms"] = round(dt * 1000, 2)

    facts = catalog_facts(db)
    print_catalog(facts, "原位改名后")
    after_fp = {k: content_fp(db, *spec) for k, spec in A_AFTER.items()}
    say("    迁移后内容指纹（按列位置对应，改名不动值）：")
    for k, v in after_fp.items():
        kv(f"after {k}", f"rows={v['rows']} sha256={v['content_sha256'][:16]}…")
    pairs = [("furnace", "heat_cell"), ("ingot", "cast_piece"), ("assay", "assay_log")]
    for b, a in pairs:
        check(f"内容指纹不变 {b} -> {a}", before_fp[b]["content_sha256"] == after_fp[a]["content_sha256"],
              f"{before_fp[b]['content_sha256'][:12]} == {after_fp[a]['content_sha256'][:12]}")
    fk_issues = db.execute("PRAGMA foreign_key_check").fetchall()
    check("PRAGMA foreign_key_check 为空", fk_issues == [], str([tuple(r) for r in fk_issues]))
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    check("PRAGMA integrity_check=ok", integ == "ok", integ)
    check("改名后仍为非 STRICT（源物理合同原样保留）",
          all(not facts[t]["strict"] for t in A_AFTER), str({t: facts[t]["strict"] for t in A_AFTER}))
    db.close()

    # FK 强制行为在独立副本上验证（保持主实验库干净以便回退指纹对照）
    fkpath = work / "case-a-fkprobe.sqlite"
    copy_file(path, fkpath)
    fkdb = connect(fkpath, fk=True)
    say("    -- 新连接 PRAGMA foreign_keys=ON 的可用性探针（副本）")
    fkdb.execute("INSERT INTO cast_piece (serial,cell,heat_epoch,mass_text) VALUES (900,'r04',3,'1')")
    check("合法复合外键写入通过 (900,'r04',3)", True)
    expect_sql_error("子表复合 FK 孤儿 (901,'r04',999)",
                     lambda: fkdb.execute(
                         "INSERT INTO cast_piece (serial,cell,heat_epoch,mass_text) VALUES (901,'r04',999,'1')"))
    expect_sql_error("assay_log 单键 FK 孤儿 (999,1)",
                     lambda: fkdb.execute("INSERT INTO assay_log (serial,reading,memo) VALUES (999,1,'x')"))
    fkdb.close()

    # 反向改名回退
    db = connect(path)
    srcdb = connect(src)
    orig_sql = {r[0]: r[1] for r in srcdb.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN ('furnace','ingot','assay')")}
    srcdb.close()

    def reverse():
        db.execute("BEGIN")
        for sql in RENAME_A_REVERSE:
            say(f"      SQL> {sql}")
            db.execute(sql)
        db.execute("COMMIT")
    _, dt_rev = timed("A-reverse 反向改名回退", reverse)
    RESULTS["timings"]["caseA_reverse_ms"] = round(dt_rev * 1000, 2)
    rev_facts = catalog_facts(db)
    rev_fp = {k: content_fp(db, *A_BEFORE[k]) for k in A_BEFORE}
    for k in A_BEFORE:
        check(f"反向回退后内容指纹恢复 {k}", rev_fp[k]["content_sha256"] == before_fp[k]["content_sha256"])
    check("反向回退后表名恢复", set(rev_facts) == {"furnace", "ingot", "assay", "probe_w"} or
          set(rev_facts) == {"furnace", "ingot", "assay"}, str(sorted(rev_facts)))
    rev_furnace_sql = db.execute("SELECT sql FROM sqlite_master WHERE name='furnace'").fetchone()[0]
    say("    -- DDL 文本往返对照（逻辑等价，文本不再逐字一致）")
    kv("原始 furnace DDL", orig_sql["furnace"])
    kv("往返后 furnace DDL", rev_furnace_sql)
    check("DDL 文本发生引号/格式重写（字节级回退不能靠反向 ALTER）",
          rev_furnace_sql != orig_sql["furnace"], "SQLite 重写了 CREATE 文本")
    idx = db.execute("SELECT name, sql FROM sqlite_master WHERE type='index' AND name='ingot_furnace'").fetchone()
    kv("索引名残留", f"{idx[0]} :: {idx[1]}")
    check("SQLite 无 RENAME INDEX：索引名 ingot_furnace 原样保留", idx[0] == "ingot_furnace")
    db.close()
    return {"before": before_fp, "after": after_fp}


# ----------------------------------------------------------------------------- Stage 3
def stage3(src: Path, work: Path, a_result: dict) -> None:
    banner("Stage 3 改名合同的重建实现（CREATE 新表 + 逐行 keep 拷贝）与原位 ALTER 对照")
    path = work / "case-a-rebuild.sqlite"
    if path.exists():
        path.unlink()
    db = connect(path)
    db.executescript("""
        CREATE TABLE heat_cell (cell TEXT, epoch_no INTEGER, remark TEXT,
                                PRIMARY KEY (cell, epoch_no)) WITHOUT ROWID;
        CREATE TABLE cast_piece (serial INTEGER PRIMARY KEY, cell TEXT, heat_epoch INTEGER,
                                 mass_text TEXT, batch_code TEXT, coating BLOB,
                                 FOREIGN KEY (cell, heat_epoch) REFERENCES heat_cell(cell, epoch_no));
        CREATE INDEX cast_piece_heat ON cast_piece(cell, heat_epoch);
        CREATE TABLE assay_log (serial INTEGER, reading INTEGER, memo TEXT,
                                PRIMARY KEY (serial, reading),
                                FOREIGN KEY (serial) REFERENCES cast_piece(serial));
    """)
    srcdb = connect(src)
    mapping = [
        ("furnace", "heat_cell", ["cell", "epoch", "note"], ["cell", "epoch_no", "remark"]),
        ("ingot", "cast_piece", ["serial", "cell", "epoch", "mass_text", "batch_ref", "coating"],
         ["serial", "cell", "heat_epoch", "mass_text", "batch_code", "coating"]),
        ("assay", "assay_log", ["serial", "reading", "memo"], ["serial", "reading", "memo"]),
    ]
    rebuilt_fp = {}
    for src_t, dst_t, src_cols, dst_cols in mapping:
        rows = srcdb.execute(f'SELECT {",".join(chr(34)+c+chr(34) for c in src_cols)} FROM "{src_t}"').fetchall()
        ph = ",".join("?" for _ in dst_cols)
        db.executemany(f'INSERT INTO "{dst_t}" ({",".join(chr(34)+c+chr(34) for c in dst_cols)}) VALUES ({ph})',
                       [tuple(r) for r in rows])
        key_map = {"heat_cell": ["cell", "epoch_no"], "cast_piece": ["serial"],
                   "assay_log": ["serial", "reading"]}[dst_t]
        rebuilt_fp[dst_t] = content_fp(db, dst_t, dst_cols, key_map)
    srcdb.close()
    for dst_t in ("heat_cell", "cast_piece", "assay_log"):
        alter_hash = a_result["after"][dst_t]["content_sha256"]
        rebuild_hash = rebuilt_fp[dst_t]["content_sha256"]
        check(f"改名合同内容等价 {dst_t}: ALTER 路径 == 重建路径", alter_hash == rebuild_hash,
              f"{alter_hash[:12]} == {rebuild_hash[:12]}")
    facts = catalog_facts(db)
    check("重建版改名合同同样是非 STRICT（本实验刻意保持源物理类）",
          all(not f["strict"] for f in facts.values()), str({t: f["strict"] for t, f in facts.items()}))
    check("重建版 FK 图与 ALTER 版同构",
          {(fk["parent"], fk["local"], fk["remote"]) for t in facts for fk in facts[t]["fks"]}
          == {("heat_cell", "cell", "cell"), ("heat_cell", "heat_epoch", "epoch_no"),
              ("cast_piece", "serial", "serial")},
          str([(t, [(f["parent"], f["local"], f["remote"]) for f in f["fks"]]) for t, f in facts.items()]))
    db.close()
    say("    结论：对“纯改名 + keep 投影”合同，两条路径的逐行内容指纹与 FK 图完全一致；")
    say("          差异只在物理执行（元数据改写 vs 全量拷贝）、DDL 文本/索引名与耗时。")


# ----------------------------------------------------------------------------- Stage 4
def stage4(src: Path, work: Path) -> None:
    banner("Stage 4 情形 B 之不能：原位改类型/改复合键的语法与语义边界")
    path = work / "case-b-probe.sqlite"
    copy_file(src, path)
    db = connect(path)
    expect_sql_error("ALTER COLUMN 改类型",
                     lambda: db.execute("ALTER TABLE ingot ALTER COLUMN mass_text TYPE INTEGER"))
    expect_sql_error("MODIFY COLUMN 改类型",
                     lambda: db.execute("ALTER TABLE ingot MODIFY mass_text INTEGER"))
    expect_sql_error("ALTER TABLE ADD PRIMARY KEY 改复合键",
                     lambda: db.execute("ALTER TABLE ingot ADD PRIMARY KEY (cell, epoch, serial)"))
    db.execute("ALTER TABLE ingot RENAME COLUMN mass_text TO mass_mg")
    col = [r for r in db.execute("PRAGMA table_info(ingot)") if r[1] == "mass_mg"][0]
    kv("改名后 mass_mg 声明类型", col[2])
    check("RENAME COLUMN 不改变声明类型（仍 TEXT）", col[2] == "TEXT", col[2])
    rows = db.execute("SELECT serial, mass_mg, typeof(mass_mg) FROM ingot ORDER BY serial").fetchall()
    for r in rows:
        kv(f"行 {r[0]}", f"值={r[1]!r} 存储类={r[2]}")
    db.execute("INSERT INTO ingot(serial, mass_mg) VALUES (999, 1250)")
    t = db.execute("SELECT mass_mg, typeof(mass_mg) FROM ingot WHERE serial=999").fetchone()
    kv("向 TEXT 亲和列写入整数 1250", f"读出 {t[0]!r} / typeof={t[1]}（亲和把整数转成文本）")
    check("TEXT 亲和不做类型合同强制", t[1] == "text" and t[0] == "1250")
    db.close()

    say("    -- SQL CAST 兜底转换的静默行为：")
    matrix_path = work / "cast-matrix.sqlite"
    if matrix_path.exists():
        matrix_path.unlink()
    cdb = connect(matrix_path)
    cdb.execute("CREATE TABLE v(x TEXT)")
    cdb.executemany("INSERT INTO v VALUES (?)",
                    [("1250",), ("12.5",), (" 1250",), ("12abc",), ("",), ("007",), ("-3",)])
    for r in cdb.execute("SELECT x, CAST(x AS INTEGER) FROM v ORDER BY rowid"):
        rule = "?"
        try:
            converted(r[0], "text_integer")
            rule = "通过 -> " + str(converted(r[0], "text_integer"))
        except DomainError as e:
            rule = f"拒绝({e.code})"
        say(f"      {r[0]!r:>10}  SQL CAST={r[1]!r:>6}   榫谱 text_integer 规则: {rule}")
    cdb.close()


# ----------------------------------------------------------------------------- Stage 5
def b_ddl(key_mode: str) -> list[str]:
    if key_mode == "serial_epoch":
        pk_clause = "PRIMARY KEY (serial, epoch)"          # 铸样 10 行中 epoch 全非空
    elif key_mode == "cell_epoch_serial":
        pk_clause = "PRIMARY KEY (cell, epoch, serial)"     # 规模化干净输入采用更强自然复合键
    else:
        raise ValueError(key_mode)
    return [
        """CREATE TABLE heat_cell_new (
             cell TEXT, epoch INTEGER, note TEXT,
             PRIMARY KEY (cell, epoch)) STRICT, WITHOUT ROWID""",
        f"""CREATE TABLE cast_piece_new (
             serial INTEGER, cell TEXT, epoch INTEGER,
             mass_mg INTEGER, batch_ref TEXT, coating BLOB, unit TEXT,
             {pk_clause},
             UNIQUE (serial),
             FOREIGN KEY (cell, epoch) REFERENCES heat_cell_new(cell, epoch))
           STRICT, WITHOUT ROWID""",
        """CREATE TABLE assay_log_new (
             serial INTEGER, reading INTEGER, memo TEXT,
             PRIMARY KEY (serial, reading),
             FOREIGN KEY (serial) REFERENCES cast_piece_new(serial))
           STRICT, WITHOUT ROWID""",
        "CREATE INDEX piece_heat ON cast_piece_new(cell, epoch)",
        "CREATE INDEX heat_epoch ON heat_cell_new(epoch)",
    ]


def rebuild_b(db: sqlite3.Connection, srcdb: sqlite3.Connection, *,
              key_mode: str = "serial_epoch") -> int:
    """官方 12 步纪律的三表联合重建。调用前连接必须已 PRAGMA foreign_keys=OFF 且未开事务。
    返回转换后的质量合计。"""
    db.execute("BEGIN")
    for sql in b_ddl(key_mode):
        db.execute(sql)
    # heat_cell / assay 为 keep 投影，集合拷贝
    db.execute("INSERT INTO heat_cell_new SELECT cell, epoch, note FROM furnace")
    db.execute("INSERT INTO assay_log_new SELECT serial, reading, memo FROM assay")
    # cast_piece：逐行走榫谱 text_integer 规范规则 + literal 'mg'
    cur = srcdb.execute(
        "SELECT serial, cell, epoch, mass_text, batch_ref, coating FROM ingot ORDER BY serial")
    total = 0
    while True:
        chunk = cur.fetchmany(10000)
        if not chunk:
            break
        payload = []
        for serial, cell, epoch, mass_text, batch_ref, coating in chunk:
            mg = converted(mass_text, "text_integer")
            payload.append((serial, cell, epoch, mg, batch_ref, coating, "mg"))
            total += mg
        db.executemany(
            "INSERT INTO cast_piece_new (serial,cell,epoch,mass_mg,batch_ref,coating,unit) "
            "VALUES (?,?,?,?,?,?,?)", payload)
    db.execute("DROP TABLE assay")
    db.execute("DROP TABLE ingot")
    db.execute("DROP TABLE furnace")
    db.execute("ALTER TABLE assay_log_new RENAME TO assay_log")
    db.execute("ALTER TABLE cast_piece_new RENAME TO cast_piece")
    db.execute("ALTER TABLE heat_cell_new RENAME TO heat_cell")
    db.execute("COMMIT")
    return total


def stage5(src: Path, work: Path) -> None:
    banner("Stage 5 情形 B 重建：类型转换 + 复合键单列 serial -> (serial,epoch)（10 行铸样）")
    path = work / "case-b-rebuild.sqlite"
    copy_file(src, path)
    db = connect(path)
    db.execute("PRAGMA foreign_keys=OFF")  # 纪律：事务外、迁移连接上关闭
    srcdb = connect(src)
    _, dt = timed("B-rebuild 12 步式重建（含逐行规范投影）", lambda: rebuild_b(db, srcdb))
    RESULTS["timings"]["caseB_rebuild10_ms"] = round(dt * 1000, 2)
    srcdb.close()

    facts = catalog_facts(db)
    print_catalog(facts, "B 重建后目标合同目录")
    check("三张目标表均为 STRICT", all(facts[t]["strict"] for t in ("heat_cell", "cast_piece", "assay_log")))
    check("三张目标表均为 WITHOUT ROWID",
          all(facts[t]["without_rowid"] for t in ("heat_cell", "cast_piece", "assay_log")))
    check("cast_piece 复合键改为 (serial,epoch)", facts["cast_piece"]["pk"] == ["serial", "epoch"],
          str(facts["cast_piece"]["pk"]))
    check("assay_log FK 经 UNIQUE(serial) 指向 cast_piece",
          any(f["parent"] == "cast_piece" and f["local"] == "serial" for f in facts["assay_log"]["fks"]))
    check("cast_piece 复合 FK 指向 heat_cell",
          {(f["parent"], f["local"], f["remote"]) for f in facts["cast_piece"]["fks"]}
          == {("heat_cell", "cell", "cell"), ("heat_cell", "epoch", "epoch")})
    check("foreign_key_check 为空", db.execute("PRAGMA foreign_key_check").fetchall() == [])
    check("integrity_check=ok", db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    total_mass = db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]
    kv("sum(mass_mg)", total_mass)
    check("铸样质量合计 3840（1250+1500+990+100）", total_mass == 3840, str(total_mass))
    fp_cast = content_fp(db, "cast_piece",
                         ["serial", "cell", "epoch", "mass_mg", "batch_ref", "coating", "unit"],
                         ["serial", "epoch"])
    kv("B cast_piece 内容指纹", f"rows={fp_cast['rows']} {fp_cast['content_sha256'][:20]}…")

    # STRICT 物理强制 + FK 事务内复验（失败后 ROLLBACK，不留痕）
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("BEGIN")
    expect_sql_error("STRICT 拒绝向 INTEGER 列写文本",
                     lambda: db.execute(
                         "INSERT INTO cast_piece (serial,cell,epoch,mass_mg,unit) "
                         "VALUES (999,'r04',3,'NOT-INT','mg')"))
    db.execute("INSERT INTO cast_piece (serial,cell,epoch,mass_mg,unit) VALUES (900,'r04',3,1,'mg')")
    say("    [PASS] FK=ON 下合法复合键行可插入 (900,'r04',3)")
    expect_sql_error("B 复合 FK 孤儿被拒 (901,'x',1)",
                     lambda: db.execute(
                         "INSERT INTO cast_piece (serial,cell,epoch,mass_mg,unit) "
                         "VALUES (901,'x',1,1,'mg')"))
    expect_sql_error("B assay FK 孤儿被拒 (999,1)",
                     lambda: db.execute("INSERT INTO assay_log (serial,reading,memo) VALUES (999,1,'x')"))
    db.execute("ROLLBACK")
    db.close()

    # 反证 1：FK 开启时朴素重建在 DROP 父表阶段失败，整事务回滚、源表完好
    naive = work / "case-b-naive-fkon.sqlite"
    copy_file(src, naive)
    ndb = connect(naive, fk=True)
    try:
        ndb.execute("BEGIN")
        ndb.execute("CREATE TABLE furnace_new (cell TEXT, epoch INTEGER, note TEXT, "
                    "PRIMARY KEY(cell,epoch)) WITHOUT ROWID")
        ndb.execute("INSERT INTO furnace_new SELECT cell,epoch,note FROM furnace")
        ndb.execute("DROP TABLE furnace")
        ndb.execute("ALTER TABLE furnace_new RENAME TO furnace")
        ndb.execute("COMMIT")
        raise AssertionError("FK=ON 的朴素重建应当失败")
    except sqlite3.Error as exc:
        say(f"    [证据] FK=ON 朴素重建被中止: {type(exc).__name__}: {exc}")
        ndb.execute("ROLLBACK")
    check("失败事务回滚后源 furnace 三行完好", ndb.execute("SELECT count(*) FROM furnace").fetchone()[0] == 3)
    ndb.close()

    # 反证 2：事务内 PRAGMA foreign_keys=OFF 是 no-op
    pdb = connect(work / "pragma-txn.sqlite", fk=True)
    pdb.executescript("CREATE TABLE p(id INTEGER PRIMARY KEY); CREATE TABLE c(id INTEGER PRIMARY KEY, "
                      "pid INTEGER REFERENCES p(id)); INSERT INTO p VALUES(1);")
    pdb.execute("BEGIN")
    pdb.execute("PRAGMA foreign_keys=OFF")
    val = pdb.execute("PRAGMA foreign_keys").fetchone()[0]
    kv("事务内设置 foreign_keys=OFF 后读回", val)
    check("事务内 foreign_keys pragma 不生效（仍为 1）", val == 1)
    expect_sql_error("FK 仍强制：孤儿插入被拒",
                     lambda: pdb.execute("INSERT INTO c VALUES (1,999)"))
    pdb.execute("ROLLBACK")
    pdb.close()


# ----------------------------------------------------------------------------- Stage 5b
def stage5_key_null(src: Path, work: Path) -> None:
    banner("Stage 5b 改复合键的数据后果：把可空的 cell 纳入 WITHOUT ROWID 主键")
    # 1) 榫谱计划合同层：键列收到 None 时 projected(..., key=True) 直接判 required 阻塞
    field = {"name": "cell", "kind": "TEXT", "required": False,
             "from": {"column": "cell", "cast": "keep"}}
    try:
        projected(field, {"cell": None}, key=True)
        raise AssertionError("键列空值应当被计划合同拒绝")
    except DomainError as exc:
        say(f"    [证据] 榫谱投影闸门拒绝键空值: code={exc.code} payload={exc.payload()}")
        check("榫谱对复合键空值在拷贝阶段阻塞（error.code=required）", exc.code == "required")

    # 2) 真实 SQLite 层：(cell,epoch,serial) 复合主键 + STRICT WITHOUT ROWID 隐式 NOT NULL，
    #    铸样第 404 行 cell=NULL 使重建在插入时失败（整事务回滚）。
    path = work / "case-b-keynull.sqlite"
    copy_file(src, path)
    db = connect(path)
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN")
        db.execute("""CREATE TABLE cast_piece_key (
              serial INTEGER, cell TEXT, epoch INTEGER,
              PRIMARY KEY (cell, epoch, serial)) STRICT, WITHOUT ROWID""")
        db.execute("INSERT INTO cast_piece_key(serial,cell,epoch) "
                   "SELECT serial,cell,epoch FROM ingot ORDER BY serial")
        raise AssertionError("含空 cell 的复合键重建应当失败")
    except sqlite3.Error as exc:
        say(f"    [证据] SQLite 拒绝含 NULL 的 WITHOUT ROWID 复合主键: "
            f"{type(exc).__name__}: {exc}")
        check("SQLite 以 NOT NULL 约束拒绝 404 空引用行进新复合键",
              "NOT NULL constraint failed" in str(exc), str(exc))
        db.execute("ROLLBACK")
    gone = db.execute("SELECT name FROM sqlite_master WHERE name='cast_piece_key'").fetchone()
    check("失败事务回滚后新建表不存在（DDL 同样事务化）", gone is None)
    db.close()
    say("    决策含义：改复合键不是纯 DDL 选择，必须先处置键列空值（补值/舍弃/改键顺序与成员），")
    say("              这正是演练凭证先于封存的价值；原位 ALTER 连表达这种键变更的语法都没有。")


# ----------------------------------------------------------------------------- Stage 6
def build_scaled_base(work: Path, n: int) -> Path:
    path = work / "live-base.sqlite"
    if path.exists():
        path.unlink()
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript("""
        CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                              PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
        CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                            mass_text TEXT, batch_ref TEXT, coating BLOB,
                            FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
        CREATE INDEX ingot_furnace ON ingot(cell, epoch);
        CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                            PRIMARY KEY (serial, reading),
                            FOREIGN KEY (serial) REFERENCES ingot(serial));
        CREATE TABLE probe_w (seq INTEGER PRIMARY KEY, ts REAL);
    """)
    cells = [f"c{i:03d}" for i in range(40)]
    db.executemany("INSERT INTO furnace VALUES (?,?,?)",
                   [(c, e, f"note-{c}-{e}") for c in cells for e in range(1, 51)])
    import random
    rnd = random.Random(42)
    ingot_rows = []
    expected_sum = 0
    for s in range(1, n + 1):
        c = cells[s % 40]
        e = (s % 50) + 1
        mg = 1000 + (s * 7) % 5000
        expected_sum += mg
        mass = str(mg)
        coating = bytes(rnd.randrange(256) for _ in range(s % 17)) if s % 3 else None
        ingot_rows.append((s, c, e, mass, f"batch-{s % 12}", coating))
    db.execute("BEGIN")
    db.executemany("INSERT INTO ingot VALUES (?,?,?,?,?,?)", ingot_rows)
    db.execute("COMMIT")
    assay_rows = [(s, 1, f"memo-{s}-1") for s in range(1, n + 1)] + \
                 [(s, 2, f"memo-{s}-2") for s in range(1, n + 1)]
    db.execute("BEGIN")
    db.executemany("INSERT INTO assay VALUES (?,?,?)", assay_rows)
    db.execute("COMMIT")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    RESULTS["scaled"] = {"n_ingot": n, "n_assay": 2 * n, "expected_mass_sum": expected_sum,
                         "file_mb": round(path.stat().st_size / 1e6, 2)}
    kv("规模化基准", RESULTS["scaled"])
    return path


class ContentionProbe:
    def __init__(self, path: Path, old_name: str, new_name: str):
        self.path, self.old_name, self.new_name = path, old_name, new_name
        self.stop = threading.Event()
        self.w_samples: list[float] = []
        self.r_samples: list[float] = []
        self.r_mode = {"old": 0, "new": 0, "error": 0}
        self.w_err = 0

    def _writer(self) -> None:
        w = sqlite3.connect(str(self.path), isolation_level=None)
        w.execute("PRAGMA busy_timeout=120000")
        seq = 0
        while not self.stop.is_set():
            seq += 1
            t0 = time.perf_counter()
            try:
                w.execute("INSERT INTO probe_w(seq,ts) VALUES (?,?)", (seq, time.time()))
            except sqlite3.OperationalError:
                self.w_err += 1
            self.w_samples.append(time.perf_counter() - t0)
            time.sleep(0.002)
        w.close()

    def _reader(self) -> None:
        r = sqlite3.connect(str(self.path), isolation_level=None)
        while not self.stop.is_set():
            t0 = time.perf_counter()
            try:
                r.execute(f'SELECT count(*) FROM "{self.old_name}"').fetchone()
                self.r_mode["old"] += 1
            except sqlite3.OperationalError:
                try:
                    r.execute(f'SELECT count(*) FROM "{self.new_name}"').fetchone()
                    self.r_mode["new"] += 1
                except sqlite3.OperationalError:
                    self.r_mode["error"] += 1
            self.r_samples.append(time.perf_counter() - t0)
            time.sleep(0.002)
        r.close()

    def run_around(self, migrate) -> dict:
        tw = threading.Thread(target=self._writer, daemon=True)
        tr = threading.Thread(target=self._reader, daemon=True)
        tw.start(); tr.start()
        time.sleep(0.3)  # 采集基线样本
        m = connect(self.path)
        t0 = time.perf_counter()
        migrate(m)
        mig = time.perf_counter() - t0
        m.close()
        time.sleep(0.35)  # 让探针跨过提交后窗口
        self.stop.set()
        tw.join(timeout=10); tr.join(timeout=10)
        ws = sorted(self.w_samples); rs = sorted(self.r_samples)

        def pct(a, p):
            return a[min(len(a) - 1, int(len(a) * p))] if a else 0.0
        stats = {"migration_s": round(mig, 4),
                 "writer_n": len(ws), "writer_med_ms": round(pct(ws, .5) * 1000, 2),
                 "writer_p95_ms": round(pct(ws, .95) * 1000, 2),
                 "writer_max_ms": round(max(ws) * 1000, 2) if ws else 0,
                 "writer_blocked_samples_gt50ms": sum(1 for x in ws if x > 0.05),
                 "writer_errors": self.w_err,
                 "reader_n": len(rs), "reader_med_ms": round(pct(rs, .5) * 1000, 3),
                 "reader_p95_ms": round(pct(rs, .95) * 1000, 3),
                 "reader_max_ms": round(max(rs) * 1000, 2) if rs else 0,
                 "reader_modes": self.r_mode}
        return stats


def rename_migration_scaled(m: sqlite3.Connection) -> None:
    m.execute("BEGIN")
    m.execute("ALTER TABLE furnace RENAME TO heat_cell")
    m.execute("ALTER TABLE ingot RENAME TO cast_piece")
    m.execute("ALTER TABLE assay RENAME TO assay_log")
    m.execute("COMMIT")


def stage6(work: Path, n: int) -> None:
    banner(f"Stage 6 规模化短停写对照（N={n} 锭样 / {2*n} 化验；WAL）")
    base = build_scaled_base(work, n)

    # ---- 路线 R：原位纯改名
    rpath = work / "live-rename.sqlite"
    copy_file(base, rpath)
    probe_r = ContentionProbe(rpath, "ingot", "cast_piece")
    stats_r = probe_r.run_around(rename_migration_scaled)
    kv("原位改名 并发测量", json.dumps(stats_r, ensure_ascii=False))
    RESULTS["contention_rename"] = stats_r
    v = connect(rpath)
    check("改名后行数保持",
          v.execute("SELECT count(*) FROM cast_piece").fetchone()[0] == n and
          v.execute("SELECT count(*) FROM assay_log").fetchone()[0] == 2 * n)
    check("改名后 FK 检查干净", v.execute("PRAGMA foreign_key_check").fetchall() == [])
    check("改名后 integrity ok", v.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    facts_r = catalog_facts(v)
    check("改名路径物理合同不变（全非 STRICT）",
          all(not f["strict"] for t, f in facts_r.items() if t != "probe_w"))
    v.execute("PRAGMA wal_checkpoint(TRUNCATE)"); v.close()

    # ---- 路线 B：重建（类型+复合键）
    bpath = work / "live-rebuild.sqlite"
    copy_file(base, bpath)

    def migrate_b(m):
        m.execute("PRAGMA foreign_keys=OFF")
        rebuild_b(m, m, key_mode="cell_epoch_serial")  # 同源同库；干净数据支持更强复合键

    probe_b = ContentionProbe(bpath, "ingot", "cast_piece")
    stats_b = probe_b.run_around(migrate_b)
    kv("重建 B 并发测量", json.dumps(stats_b, ensure_ascii=False))
    RESULTS["contention_rebuild"] = stats_b
    v = connect(bpath)
    check("重建后行数保持",
          v.execute("SELECT count(*) FROM cast_piece").fetchone()[0] == n and
          v.execute("SELECT count(*) FROM assay_log").fetchone()[0] == 2 * n)
    total = v.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0]
    check("重建后质量合计与逐行转换一致", total == RESULTS["scaled"]["expected_mass_sum"],
          f"{total} == {RESULTS['scaled']['expected_mass_sum']}")
    check("重建后 FK 检查干净", v.execute("PRAGMA foreign_key_check").fetchall() == [])
    check("重建后 integrity ok", v.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    facts_b = catalog_facts(v)
    check("重建后三表 STRICT+WITHOUT ROWID 且复合键生效",
          facts_b["cast_piece"]["strict"] and facts_b["cast_piece"]["without_rowid"] and
          facts_b["cast_piece"]["pk"] == ["cell", "epoch", "serial"])
    v.execute("PRAGMA wal_checkpoint(TRUNCATE)"); v.close()

    # ---- 回退成本 1：反向 ALTER（改名路线）
    rb = connect(rpath)
    _, dt_rev = timed("规模化改名的反向 ALTER 回退",
                      lambda: (rb.execute("BEGIN"),
                               [rb.execute(s) for s in (
                                   "ALTER TABLE heat_cell RENAME TO furnace",
                                   "ALTER TABLE cast_piece RENAME TO ingot",
                                   "ALTER TABLE assay_log RENAME TO assay")],
                               rb.execute("COMMIT")))
    RESULTS["timings"]["scaled_rename_reverse_ms"] = round(dt_rev * 1000, 2)
    check("反向改名后旧表可查且行数一致", rb.execute("SELECT count(*) FROM ingot").fetchone()[0] == n)
    rb.execute("PRAGMA wal_checkpoint(TRUNCATE)"); rb.close()

    # ---- 回退成本 2：迁移前文件备份整体恢复
    restore_path = work / "live-restore.sqlite"
    copy_file(base, restore_path)
    rr = connect(restore_path)
    rename_migration_scaled(rr)
    rr.execute("PRAGMA wal_checkpoint(TRUNCATE)"); rr.close()
    for suffix in ("-wal", "-shm"):
        p = Path(str(restore_path) + suffix)
        if p.exists():
            p.unlink()
    size_mb = base.stat().st_size / 1e6
    t0 = time.perf_counter()
    shutil.copyfile(base, restore_path)
    copy_dt = time.perf_counter() - t0
    RESULTS["timings"]["file_restore_copy_ms"] = round(copy_dt * 1000, 2)
    kv("文件备份恢复复制", f"{size_mb:.1f} MiB -> {copy_dt * 1000:.1f} ms")
    rv = connect(restore_path)
    check("备份恢复后旧结构回来", rv.execute("SELECT count(*) FROM ingot").fetchone()[0] == n and
          rv.execute("SELECT name FROM sqlite_master WHERE name='cast_piece'").fetchone() is None)
    rv.close()

    # ---- 回退成本 3：指针切换（榫谱通道 active 指针的文件级同构）
    pdir = work / "pointer"
    pdir.mkdir(exist_ok=True)
    gen0 = pdir / "gen0.sqlite"
    copy_file(base, gen0)
    gen1 = bpath  # 重建候选即 gen1
    pointer = pdir / "active.txt"
    pointer.write_text(str(gen0))

    def pointer_switch(target: Path) -> None:
        tmp = pdir / "active.txt.tmp"
        tmp.write_text(str(target))
        os.replace(tmp, pointer)

    t0 = time.perf_counter(); pointer_switch(gen1); act_dt = time.perf_counter() - t0
    active1 = Path(pointer.read_text())
    t0 = time.perf_counter(); pointer_switch(gen0); rb_dt = time.perf_counter() - t0
    active0 = Path(pointer.read_text())
    RESULTS["timings"]["pointer_activate_us"] = round(act_dt * 1e6, 1)
    RESULTS["timings"]["pointer_rollback_us"] = round(rb_dt * 1e6, 1)
    kv("指针切换 activate/rollback", f"{act_dt*1e6:.1f} us / {rb_dt*1e6:.1f} us（仅替换指针，不搬数据）")
    check("指针切到重建候选", active1 == gen1 and
          connect(active1).execute("SELECT count(*) FROM cast_piece").fetchone()[0] == n)
    check("指针回退到前驱原镜像", active0 == gen0 and
          connect(active0).execute("SELECT count(*) FROM ingot").fetchone()[0] == n)
    say("    注：榫谱真实通道把镜像字节存于控制库 image 表、lane.active 存摘要，")
    say("        Stage 7 用真实 lanes API 给出代数/事件级证据；此处只测文件指针切换的物理成本。")


# ----------------------------------------------------------------------------- Stage 7
def stage7() -> dict:
    banner("Stage 7 真实榫谱管线：冻结计划 → 演练凭证 → 封存 → 通道切换 → 回退 → 履历")
    from tenontrace.blueprints import prepare
    from tenontrace.control import Control
    from tenontrace.imprints import seal
    from tenontrace.rehearsal import execute as rehearse
    from tenontrace.store import Store
    from tenontrace import lanes

    tmp = Path(tempfile.mkdtemp(prefix="r049-product-"))
    store = Store(Control(tmp / "control.sqlite"))
    data = raw_example()
    from tenontrace.cartridges import register
    cart = register(store, "r049 快路讨论铸样", data)
    draft = example_blueprint(cart["digest"])
    bp = prepare(store, draft)
    kv("冻结计划编号", bp["id"])
    rec = rehearse(store, bp["id"])
    receipt = rec["receipt"]
    kv("演练状态", receipt["status"])
    check("真实榫谱演练通过", receipt["status"] == "passed", str(receipt.get("error")))
    for t in receipt["tables"]:
        kv(f"凭证表 {t['table']}", f"rows={t['rows']} content_sha256={t['content_sha256']} "
                                   f"schema_sha256={t['schema_sha256'][:16]}…")
    check("凭证三表行数 [3,4,3]", [t["rows"] for t in receipt["tables"]] == [3, 4, 3])
    candidate_digest = receipt["candidate"]
    check("凭证绑定候选摘要", rec["candidate"] == candidate_digest)

    imp = seal(store, rec["id"])
    kv("封存编号 / 候选摘要", f"#{imp['id']} {imp['checksum'][:20]}…")
    cand_bytes = store.image(imp["checksum"])
    cand_path = Path(tempfile.mkdtemp(prefix="r049-sealed-")) / "candidate.sqlite"
    cand_path.write_bytes(cand_bytes)
    cdb = connect(cand_path)
    check("封存候选 mass_mg 合计 3840", cdb.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone()[0] == 3840)
    check("封存候选 foreign_key_check 空", cdb.execute("PRAGMA foreign_key_check").fetchall() == [])
    cdb.close()

    lane = lanes.create(store, {"name": "r049", "source": cart["digest"]})
    kv("通道创建", f"name={lane['name']} generation={lane['generation']} origin={lane['origin'][:16]}…")
    act = lanes.activate(store, "r049", {"generation": lane["generation"], "imprint": imp["id"]})
    kv("切换后", f"generation={act['generation']} active={act['active'][:16]}…")
    check("切换后代数 1 且指针指向封存候选", act["generation"] == 1 and act["active"] == imp["checksum"])
    rb = lanes.rollback(store, "r049", {"generation": act["generation"]})
    kv("回退后", f"generation={rb['generation']} active={rb['active'][:16]}… head={rb['head']}")
    check("回退后代数 2、指针恢复来源、head 清空",
          rb["generation"] == 2 and rb["active"] == cart["digest"] and rb["head"] is None)
    hist = lanes.history(store, "r049")
    actions = [e["action"] for e in hist["events"]]
    kv("通道履历动作（新→旧）", actions)
    check("履历保留 rollback + activate 两条事件", actions == ["rollback", "activate"], str(actions))
    RESULTS["product"] = {
        "receipt_tables": receipt["tables"], "candidate": candidate_digest,
        "lane_actions": actions, "lane_generation_after_rollback": rb["generation"],
        "control_dir": str(tmp)}
    say(f"    控制库与制品留存于临时目录：{tmp}")
    return RESULTS["product"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=150_000, help="Stage 6 ingot 行数（assay 为 2 倍）")
    ap.add_argument("--work", type=Path, default=DISC / "work")
    args = ap.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    say(f"r049 迁移快路对照实验  work={args.work}  rows={args.rows}")
    say(f"python={sys.version.split()[0]}  sqlite={sqlite3.sqlite_version}  platform={sys.platform}")
    src = stage1(args.work)
    a = stage2(src, args.work)
    stage3(src, args.work, a)
    stage4(src, args.work)
    stage5(src, args.work)
    stage5_key_null(src, args.work)
    stage6(args.work, args.rows)
    stage7()
    banner("RESULT_JSON（供讨论记录引用）")
    say(json.dumps(RESULTS, ensure_ascii=False, indent=2, default=str))
    say("\n全部自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
