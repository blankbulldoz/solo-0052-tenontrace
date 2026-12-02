"""现场核对工具：用标准库 sqlite3 复查手册三个样例的接入结论。

运行方式（在仓库根目录，-I 为隔离模式，不加载现场目录里的同名模块）：
    python3 -I manual/verify_fixtures.py <子命令> [参数...]

子命令：
    header <db>                 检查回滚日志文件头与页尺寸（入口 validate_header 同款规则）
    schema <db>                 列出 sqlite_schema 对象类型、表清单、主键与外键
    nullkeys <db> <table> ...   逐表报告主键分量中的 NULL 行（入口 source_null_key 同款判定）
    integrity <db>              integrity_check 与 foreign_key_check（入口同款两项检查）
    fingerprint <db> <table>    复算工作台式行内容指纹（排序逐行 sha256 后再 sha256）
    compare-views <旧库> <整理库>
                                用 EXCEPT 双向比对视图与物化表的读取合同
    trigger-semantics <旧库>    演示触发器维持的写入语义（插入/更新审计表）
    all                         对 manual/fixtures 下六个库跑完整核对

指纹算法与 tenontrace/fingerprints.py、wire.py 保持一致：
逐行按列做 JSON 标量编码（null/integer/real/text/blob，blob 用 base64），
每行取 sha256，再把所有行哈希排序后整体 sha256。
"""
import base64
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"


def encode_scalar(value):
    """复刻 tenontrace.wire.scalar 的标量线格式。"""
    if value is None:
        return ["null", None]
    if isinstance(value, bool):  # SQLite 不会返回 bool，防御性处理
        raise TypeError("布尔值不在工作台标量范围")
    if isinstance(value, int):
        return ["integer", str(value)]
    if isinstance(value, float):
        return ["real", (0.0 if value == 0 else value).hex()]
    if isinstance(value, str):
        return ["text", value]
    if isinstance(value, bytes):
        return ["blob", base64.b64encode(value).decode("ascii")]
    raise TypeError(f"不支持的标量类型: {type(value)!r}")


def row_fingerprint(rows):
    line_hashes = []
    for row in rows:
        key = json.dumps([encode_scalar(v) for v in row],
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        line_hashes.append(hashlib.sha256(key.encode()).digest())
    combined = hashlib.sha256()
    for digest in sorted(line_hashes):
        combined.update(digest)
    return {"rows": len(line_hashes), "content_sha256": combined.hexdigest()}


def open_ro(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def primary_key(db, table):
    pk_cols = []
    for cid, name, _affinity, _nn, _dflt, pk, hidden in db.execute(
            "SELECT * FROM pragma_table_xinfo(?)", (table,)):
        if hidden:
            raise SystemExit(f"表 {table} 含隐藏/生成列 {name}，入口会以 generated_column 拒绝")
        if pk:
            pk_cols.append((pk, name))
    return [name for _pos, name in sorted(pk_cols)]


def visible_tables(db):
    return [row[1] for row in db.execute("PRAGMA table_list")
            if row[0] == "main" and not row[1].startswith("sqlite_") and row[2] == "table"]


# ------------------------------------------------------------- 子命令
def cmd_header(args):
    path = Path(args[0])
    raw = path.read_bytes()
    problems = []
    if not (100 <= len(raw) <= 8 * 1024 * 1024):
        problems.append("文件大小不在 100B..8MiB")
    if raw[:16] != b"SQLite format 3\x00":
        problems.append("魔数不是 SQLite format 3")
    journal = raw[18:20]
    if journal == b"\x01\x01":
        journal_text = "0101 回滚日志格式（入口接受）"
    elif journal == b"\x02\x02":
        journal_text = "0202 WAL 格式（入口 sqlite_journal 拒绝）"
        problems.append(journal_text)
    else:
        journal_text = journal.hex() + " 未知格式"
        problems.append(journal_text)
    page_size = int.from_bytes(raw[16:18], "big")
    page_size = 65536 if page_size == 1 else page_size
    page_ok = 512 <= page_size <= 65536 and page_size & (page_size - 1) == 0 and len(raw) % page_size == 0
    if not page_ok:
        problems.append(f"页尺寸/长度不匹配 page_size={page_size} len={len(raw)}")
    print(f"== header {path.name}")
    print(f"   bytes={len(raw)} page_size={page_size} journal={journal_text}")
    print("   结论:", "通过" if not problems else "拒绝 -> " + "; ".join(problems))
    return not problems


def cmd_schema(args):
    path = Path(args[0])
    with open_ro(path) as db:
        objects = db.execute(
            "SELECT type, name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        unsupported = sorted({t for t, _n in objects if t not in {"table", "index"}})
        print(f"== schema {path.name}")
        for kind, name in objects:
            print(f"   {kind:8s} {name}")
        for table in visible_tables(db):
            pk = primary_key(db, table)
            fks = db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,)).fetchall()
            fk_text = [(r[2], r[3], r[4]) for r in fks]
            hidden = [r[1] for r in db.execute(
                "SELECT * FROM pragma_table_xinfo(?)", (table,)) if r[6]]
            print(f"   table {table}: pk={pk or '【无显式主键，入口 source_key 拒绝】'} "
                  f"hidden={hidden or '-'} fk={fk_text or '-'}")
        print("   入口结构结论:",
              "全部为 table/index，可继续" if not unsupported
              else f"schema_object 拒绝，未支持对象={unsupported}")
        return not unsupported


def is_without_rowid(db, table):
    row = db.execute(
        "SELECT * FROM pragma_table_list WHERE schema='main' AND name=?", (table,)
    ).fetchone()
    # pragma_table_list 列序：schema, name, type, ncol, wr(1=WITHOUT ROWID), strict
    return bool(row[4])


def cmd_nullkeys(args):
    path = Path(args[0])
    tables = args[1:]
    ok = True
    with open_ro(path) as db:
        print(f"== nullkeys {path.name}")
        for table in tables:
            pk = primary_key(db, table)
            if not pk:
                print(f"   {table}: 无显式主键")
                ok = False
                continue
            col_list = ", ".join(f'"{c}"' for c in pk)
            quoted = " OR ".join(f'"{c}" IS NULL' for c in pk)
            # WITHOUT ROWID 表没有 rowid 伪列；rowid 表带上 rowid 便于定位坏行。
            selector = "rowid, *" if not is_without_rowid(db, table) else "*"
            bad = db.execute(
                f'SELECT {selector} FROM "{table}" WHERE {quoted} LIMIT 5'
            ).fetchall()
            total_bad = db.execute(
                f'SELECT count(*) FROM "{table}" WHERE {quoted}'
            ).fetchone()[0]
            # rowid 表的复合名义主键还可能有重复（NULL 不参与唯一比较）。
            dup = db.execute(
                f"SELECT count(*) FROM (SELECT {col_list} "
                f'FROM "{table}" GROUP BY {col_list} HAVING count(*) > 1)'
            ).fetchone()[0]
            status = "通过（无 NULL 键）" if total_bad == 0 else f"source_null_key 拒绝，{total_bad} 行键含 NULL"
            print(f"   {table} pk={pk}: {status}; 重复键组={dup}; 样例行={bad or '-'}")
            ok = ok and total_bad == 0
    return ok


def cmd_integrity(args):
    path = Path(args[0])
    with open_ro(path) as db:
        check = [r[0] for r in db.execute("PRAGMA integrity_check(10)")]
        fk = db.execute("PRAGMA foreign_key_check").fetchall()
        print(f"== integrity {path.name}")
        print("   integrity_check:", check)
        print("   foreign_key_check:", fk or "无违例")
        return check == ["ok"] and not fk


def cmd_fingerprint(args):
    path, table = Path(args[0]), args[1]
    with open_ro(path) as db:
        pk = primary_key(db, table)
        cols = [r[1] for r in db.execute("SELECT * FROM pragma_table_xinfo(?)", (table,)) if not r[6]]
        order = ", ".join(f'"{c}" COLLATE BINARY' for c in pk)
        rows = db.execute(
            f'SELECT {", ".join(chr(34) + c + chr(34) for c in cols)} '
            f'FROM "{table}" ORDER BY {order}'
        ).fetchall()
        result = row_fingerprint(rows)
        print(f"== fingerprint {path.name} :: {table}")
        print(f"   columns={cols}")
        print(f"   {json.dumps(result, ensure_ascii=False)}")
        return True


def cmd_compare_views(args):
    old_path, flat_path = Path(args[0]), Path(args[1])
    pairs = [("kiln_run_summary", "kiln_run_summary_flat")]
    all_ok = True
    with open_ro(old_path) as old, open_ro(flat_path) as flat:
        print(f"== compare-views {old_path.name} -> {flat_path.name}")
        for view, materialized in pairs:
            # 跨库不能直接 EXCEPT：各自全量取出后在同一内存库比对。
            view_rows = old.execute(f"SELECT * FROM {view} ORDER BY 1,2,3,4").fetchall()
            flat_rows = flat.execute(
                f"SELECT * FROM {materialized} ORDER BY 1,2,3,4").fetchall()
            mem = sqlite3.connect(":memory:")
            mem.execute(f"CREATE TABLE v AS SELECT * FROM (VALUES {','.join('(?,?,?,?)' for _ in view_rows)})",
                        [v for row in view_rows for v in row])
            mem.execute(f"CREATE TABLE f AS SELECT * FROM (VALUES {','.join('(?,?,?,?)' for _ in flat_rows)})",
                        [v for row in flat_rows for v in row])
            only_v = mem.execute("SELECT * FROM v EXCEPT SELECT * FROM f").fetchall()
            only_f = mem.execute("SELECT * FROM f EXCEPT SELECT * FROM v").fetchall()
            fp_view = row_fingerprint(view_rows)
            fp_flat = row_fingerprint(flat_rows)
            same = not only_v and not only_f and fp_view == fp_flat
            all_ok = all_ok and same
            print(f"   {view} vs {materialized}: 行集合{'一致' if same else '不一致'}")
            print(f"     视图指纹  = {json.dumps(fp_view, ensure_ascii=False)}")
            print(f"     物化指纹  = {json.dumps(fp_flat, ensure_ascii=False)}")
            print(f"     仅视图有={only_v or '-'} 仅物化有={only_f or '-'}")
    return all_ok


def cmd_trigger_semantics(args):
    path = Path(args[0])
    work = HERE / "_trigger_demo_copy.sqlite"
    work.write_bytes(path.read_bytes())  # 在副本上演示，不污染样例
    db = sqlite3.connect(work)
    db.execute("PRAGMA foreign_keys=ON")
    print(f"== trigger-semantics（副本 {work.name}，原样例不改动）")
    before = db.execute("SELECT count(*) FROM run_audit_log").fetchone()[0]
    db.execute("INSERT INTO kiln_run VALUES (91,'k_c','2026-12-01 08:00', 870)")
    db.execute("UPDATE kiln_run SET target_temp_c=875 WHERE run_id=91")
    after = db.execute("SELECT * FROM run_audit_log ORDER BY audit_id").fetchall()
    print(f"   插入+更新后审计行数 {before} -> {len(after)}（新增 {len(after) - before} 行由触发器写入）")
    for row in after[-2:]:
        print("  ", row)
    db.close()
    work.unlink()
    print("   语义结论：旧库写 kiln_run 会连带写 run_audit_log；删除触发器后同样写入")
    print("             不会产生审计行，写入语义丢失，必须由外部系统重建该副作用。")
    return True


def cmd_all(_args):
    c1 = FIXTURES / "case1_clean_composite.sqlite"
    c2 = FIXTURES / "case2_null_key.sqlite"
    c2f = FIXTURES / "case2_null_key_fixed.sqlite"
    c3 = FIXTURES / "case3_views_triggers.sqlite"
    c3f = FIXTURES / "case3_views_triggers_flat.sqlite"
    wal = FIXTURES / "wal_demo.sqlite"
    results = []
    print("########## 案例 1：正常复合键库，期望全部通过")
    results += [cmd_header([str(c1)]), cmd_schema([str(c1)]),
                cmd_nullkeys([str(c1), "production_line", "kiln_chamber", "quality_reading"]),
                cmd_integrity([str(c1)]),
                cmd_fingerprint([str(c1), "kiln_chamber"])]
    print("\n########## 案例 2：NULL 主键分量，原库拒绝、整理库通过")
    results.append(cmd_header([str(c2)]))
    # nullkeys 对原库返回 False（source_null_key 拒绝），取反表示“被拒”符合预期。
    results.append(not cmd_nullkeys([str(c2), "legacy_batch"]))
    results.append(cmd_schema([str(c2f)]))
    results.append(cmd_nullkeys([str(c2f), "legacy_batch_fixed", "batch_defect_fixed"]))
    results.append(cmd_integrity([str(c2f)]))
    # 整理前后非键列内容指纹应一致（同列同序的 grade 投影）。
    with open_ro(c2) as a, open_ro(c2f) as b:
        old_grade = row_fingerprint(a.execute(
            'SELECT grade FROM legacy_batch ORDER BY rowid').fetchall())
        new_grade = row_fingerprint(b.execute(
            'SELECT grade FROM legacy_batch_fixed ORDER BY line_code, batch_no').fetchall())
    print(f"   非键列 grade 指纹: 原库={old_grade} 整理库={new_grade} "
          f"{'一致' if old_grade == new_grade else '不一致'}")
    results.append(old_grade == new_grade)
    print("\n########## 案例 3：视图/触发器，原库结构拒绝、整理库结构通过")
    results.append(cmd_header([str(c3)]))       # 文件头合法，结构检查才拒绝
    results.append(not cmd_schema([str(c3)]))   # schema_object 拒绝 -> 命令返回 False，取反为符合预期
    results.append(cmd_schema([str(c3f)]))
    results.append(cmd_integrity([str(c3f)]))
    results.append(cmd_compare_views([str(c3), str(c3f)]))
    results.append(cmd_trigger_semantics([str(c3)]))
    print("\n########## 附：WAL 头快照，入口在文件头即拒绝")
    # cmd_header 对 WAL 返回 False（拒绝），取反表示“被拒”正是预期结论。
    results.append(not cmd_header([str(wal)]))
    print("\n================ 汇总 ================")
    print("全部核对项:", "通过" if all(results) else f"存在失败项（{results.count(False)}/{len(results)}）")
    return all(results)


COMMANDS = {
    "header": (cmd_header, 1),
    "schema": (cmd_schema, 1),
    "nullkeys": (cmd_nullkeys, 2),
    "integrity": (cmd_integrity, 1),
    "fingerprint": (cmd_fingerprint, 2),
    "compare-views": (cmd_compare_views, 2),
    "trigger-semantics": (cmd_trigger_semantics, 1),
    "all": (cmd_all, 0),
}


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        print(__doc__)
        return 2
    handler, min_args = COMMANDS[argv[0]]
    if len(argv) - 1 < min_args:
        print(f"子命令 {argv[0]} 参数不足")
        print(__doc__)
        return 2
    ok = handler(argv[1:])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
