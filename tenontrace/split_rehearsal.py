"""垂直拆表候选的构造、拼回核对与阻塞判定。

两种落表策略：

* ``dense``  保留每个批次键的扩展行，扩展行数等于主表行数；
* ``sparse`` 仅当至少一个扩展列非 NULL 时才落扩展行；全 NULL 行可省，
  空串 ``''`` 与空 BLOB ``x''`` 不是 NULL，对应行不可省。

无论哪种策略，主表 LEFT JOIN 扩展表后都必须按每个源键还原出与来源
逐值相等的整行（NULL、空串、空 BLOB 各自区分）。发现孤立扩展行或
连接倍增时只登记阻塞凭证，不产生候选，因而不能封存。
"""
from .ddl import create_indexes, create_table, insert_sql
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import RowEvidence
from .integrity import verify_integrity
from .names import quote
from .projection import projected
from .rows import read_rows
from .split_cartridge import (ALL_COLUMNS, EXTENSION_COLUMNS, EXT_TARGET,
                              INTAKE_TABLE, INTAKE_TARGET, KEY_COLUMNS,
                              MAIN_TARGET, SPLIT_TABLE)
from .split_plan import DENSE, SPARSE, explain_sparsity
from .wire import digest, scalar


def _project(field, row_values, columns, *, key):
    values = dict(zip(columns, row_values))
    return projected(field, values, key=key)


def _insert(db, target, rows):
    sql = insert_sql(target)
    evidence = RowEvidence()
    for product in rows:
        db.execute(sql, product)
        evidence.add(product)
    return evidence.result()


def _gather(source):
    """读取来源批次行与下游行，保留原始 SQLite 存储值。"""
    batches = list(read_rows(source, SPLIT_TABLE, ALL_COLUMNS, KEY_COLUMNS))
    intake = list(read_rows(source, INTAKE_TABLE,
                            ["plant", "lot", "intake_seq", "dock"],
                            ["plant", "lot", "intake_seq"]))
    return batches, intake


def _build_main_rows(target, batches):
    return [[_project(f, row, ALL_COLUMNS, key=f["name"] in target["key"])
             for f in target["columns"]] for row in batches]


def _build_ext_rows(target, batches, mode):
    ext_idx = [ALL_COLUMNS.index(c) for c in EXTENSION_COLUMNS]
    rows = []
    for row in batches:
        ext_values = [row[i] for i in ext_idx]
        if mode == "sparse" and all(value is None for value in ext_values):
            continue  # 全 NULL 扩展行在稀疏模式下可省
        rows.append([_project(f, row, ALL_COLUMNS, key=f["name"] in target["key"])
                     for f in target["columns"]])
    return rows


def _build_intake_rows(target, intake):
    source_columns = ["plant", "lot", "intake_seq", "dock"]
    rows = []
    for row in intake:
        rows.append([_project(f, row, source_columns, key=f["name"] in target["key"])
                     for f in target["columns"]])
    return rows


def _create_ext_without_key(db, target):
    """仅用于连接倍增负例：构造缺少唯一键的扩展表。"""
    fields = [f'{quote(c["name"])} {c["kind"]}' for c in target["columns"]]
    db.execute(f'CREATE TABLE {quote(target["name"])} ({", ".join(fields)}) STRICT')


def find_orphans(db):
    """扩展表中在主表找不到对应键的行（孤立扩展行）。"""
    on = " AND ".join(f'e.{quote(k)} IS m.{quote(k)}' for k in KEY_COLUMNS)
    select = ", ".join(f'e.{quote(k)}' for k in KEY_COLUMNS)
    cur = db.execute(
        f"SELECT {select} FROM {quote(EXT_TARGET)} e LEFT JOIN {quote(MAIN_TARGET)} m "
        f"ON {on} WHERE m.{quote(KEY_COLUMNS[0])} IS NULL")
    return [[scalar(v) for v in row] for row in cur.fetchall()]


def find_multiplication(db):
    """主表连接扩展表后任何键出现多于一行即连接倍增。"""
    on = " AND ".join(f'm.{quote(k)} IS e.{quote(k)}' for k in KEY_COLUMNS)
    key_select = ", ".join(f'm.{quote(k)}' for k in KEY_COLUMNS)
    cur = db.execute(
        f"SELECT {key_select}, COUNT(*) AS c FROM {quote(MAIN_TARGET)} m "
        f"JOIN {quote(EXT_TARGET)} e ON {on} "
        f"GROUP BY {key_select} HAVING COUNT(*) > 1")
    return [{"key": [scalar(v) for v in row[:-1]], "joined_rows": row[-1]}
            for row in cur.fetchall()]


def join_back(db):
    """主表 LEFT JOIN 扩展表，按来源列顺序拼回每个键的完整行。"""
    on = " AND ".join(f'm.{quote(k)} IS e.{quote(k)}' for k in KEY_COLUMNS)
    select = ", ".join(
        f'{quote("e" if c in EXTENSION_COLUMNS else "m")}.{quote(c)}' for c in ALL_COLUMNS)
    order = ", ".join(f'm.{quote(k)} COLLATE BINARY' for k in KEY_COLUMNS)
    cur = db.execute(
        f"SELECT {select} FROM {quote(MAIN_TARGET)} m "
        f"LEFT JOIN {quote(EXT_TARGET)} e ON {on} ORDER BY {order}")
    return [list(row) for row in cur.fetchall()]


def _reconcile(source_batches, rebuilt):
    """逐键逐值核对拼回结果与来源原值。"""
    source = {tuple(row[i] for i in map(ALL_COLUMNS.index, KEY_COLUMNS)): list(row)
              for row in source_batches}
    rebuilt_map = {tuple(row[i] for i in map(ALL_COLUMNS.index, KEY_COLUMNS)): row
                   for row in rebuilt}
    missing, mismatched, matched = [], [], 0
    for key, original in source.items():
        if key not in rebuilt_map:
            missing.append([scalar(v) for v in key])
            continue
        if rebuilt_map[key] == original:
            matched += 1
        else:
            mismatched.append({"key": [scalar(v) for v in key],
                               "source": [scalar(v) for v in original],
                               "rebuilt": [scalar(v) for v in rebuilt_map[key]]})
    extra = [k for k in rebuilt_map if k not in source]
    return {
        "source_keys": len(source),
        "matched_keys": matched,
        "identical": not missing and not mismatched and not extra and len(rebuilt_map) == len(source),
        "missing_keys": missing,
        "mismatched_keys": mismatched,
        "unexpected_keys": [[scalar(v) for v in k] for k in extra],
    }


def build_candidate(source_bytes, plan, catalog, *, inject=None):
    """构造候选并完整核验，返回 (data, summary)；失败抛 DomainError。"""
    from .split_plan import validate_plan
    targets = {t["name"]: t for t in validate_plan(plan, catalog)}
    main_t, ext_t, intake_t = targets[MAIN_TARGET], targets[EXT_TARGET], targets[INTAKE_TARGET]
    mode = plan["mode"]
    require(mode in (DENSE, SPARSE), "split_mode", "未知拆表落表策略。")
    require(inject in (None, "orphan", "multiply"), "split_inject", "未知故障注入。")
    stage = "open"
    try:
        with image_connection(source_bytes) as source, image_connection() as target:
            batches, intake = _gather(source)
            target.execute("BEGIN")
            stage = "schema"
            create_table(target, main_t)
            if inject == "multiply":
                _create_ext_without_key(target, ext_t)
            else:
                create_table(target, ext_t)
            create_table(target, intake_t)
            stage = "copy"
            main_rows = _build_main_rows(main_t, batches)
            main_evidence = _insert(target, main_t, main_rows)
            ext_rows = _build_ext_rows(ext_t, batches, mode)
            ext_evidence = None
            if inject == "orphan":
                # 关闭外键强制，制造一个主表不存在的孤立扩展键。
                # 列顺序为键列 + 扩展列（见 split_plan）。
                orphan = ["p9", "zz", "孤立来源", b"\x99", None]
                target.execute("PRAGMA foreign_keys=OFF")
                target.execute(insert_sql(ext_t), orphan)
                target.execute("PRAGMA foreign_keys=ON")
                ext_evidence = _insert(target, ext_t, ext_rows)
                extension_count = ext_evidence["rows"] + 1
            elif inject == "multiply":
                # 无唯一键约束，为同一键插入两条扩展行制造连接倍增。
                base = ext_rows[0]
                target.execute(insert_sql(ext_t), base)
                target.execute(insert_sql(ext_t), base)
                extension_count = len(ext_rows) + 2
            else:
                ext_evidence = _insert(target, ext_t, ext_rows)
                extension_count = ext_evidence["rows"]
            intake_rows = _build_intake_rows(intake_t, intake)
            intake_evidence = _insert(target, intake_t, intake_rows)
            stage = "index"
            create_indexes(target, intake_t)
            stage = "split_check"
            orphans = find_orphans(target)
            require(not orphans, "split_orphan", "发现孤立扩展行，禁止封存。",
                    orphans=orphans[:10])
            multiplication = find_multiplication(target)
            require(not multiplication, "split_multiply", "扩展连接出现倍增，禁止封存。",
                    findings=multiplication[:10])
            stage = "integrity"
            verify_integrity(target)
            target.execute("COMMIT")
            data = target.serialize()
        stage = "readback"
        with image_connection(data) as verified:
            rebuilt = join_back(verified)
            reconciliation = _reconcile(batches, rebuilt)
            require(reconciliation["identical"], "split_reconcile",
                    "拼回结果与来源原值不等价，禁止封存。", **reconciliation)
            orphans = find_orphans(verified)
            multiplication = find_multiplication(verified)
            require(not orphans, "split_orphan", "重读发现孤立扩展行，禁止封存。", orphans=orphans[:10])
            require(not multiplication, "split_multiply", "重读发现连接倍增，禁止封存。",
                    findings=multiplication[:10])
            # 下游每个引用键都必须能在主表找到。
            dangling = verified.execute(
                f"SELECT i.plant, i.lot FROM {quote(intake_t['name'])} i "
                f"LEFT JOIN {quote(MAIN_TARGET)} m ON i.plant IS m.plant AND i.lot IS m.lot "
                f"WHERE m.plant IS NULL").fetchall()
            require(not dangling, "split_dangling_intake", "下游引用找不到主表批次。",
                    findings=[list(row) for row in dangling[:10]])
            sparsity = explain_sparsity(batches)
    except DomainError as exc:
        exc.details["stage"] = stage
        raise
    summary = {
        "mode": mode,
        "main_rows": main_evidence["rows"],
        "extension_rows": extension_count,
        "intake_rows": intake_evidence["rows"],
        "main_content_sha256": main_evidence["content_sha256"],
        "ext_content_sha256": None if ext_evidence is None else ext_evidence["content_sha256"],
        "intake_content_sha256": intake_evidence["content_sha256"],
        "sparsity": {
            "omittable_keys": [v["key"] for v in sparsity if v["sparse_omittable"]],
            "required_keys": [{"key": v["key"], "present": v["present_extension_columns"]}
                              for v in sparsity if not v["sparse_omittable"]],
        },
        "reconciliation": reconciliation,
        "checks": {"orphans": orphans, "multiplication": multiplication},
        "candidate_sha256": digest(data),
    }
    return data, summary
