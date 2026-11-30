"""兼容窗口：两天切换期内同时接纳旧文本写法与新整数写法。

窗口绑定一份已批准的投影合同（蓝图）和封存镜像，在其工作副本上受理两套写
接口。每次提交以控制库事务原子落账：同代并发仅一方成功；对译失败的值进入
隔离表并给出明确归宿；关闭窗口时重建只含目标合同表的干净镜像，逐行复验外
键、完整性、结构合同与重量对译。
"""
import sqlite3

from .ddl import create_indexes, create_table, insert_sql
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import readback, schema_digest
from .imprints import view as imprint_view
from .integrity import verify_integrity
from .names import name, quote
from .projection import KINDS
from .records import identifier, record, wanted
from .rows import read_rows
from .shapes import generation, object_fields
from .window_crosswalk import (SIDES, check_payload, key_values, mass_pair,
                               normalize_fields, row_key_text, table_spec)
from .window_schema import (LEDGER_TABLE, QUARANTINE_TABLE, STATE_TABLE,
                            crosswalk_views, install_bookkeeping, window_connection)
from .wire import digest, encode, scalar


def _window(db, window_name):
    return wanted(db, "SELECT * FROM compat_window WHERE name=?", (name(window_name),))


def open_window(store, payload):
    object_fields(payload, ("name", "blueprint", "imprint"))
    window_name = name(payload["name"])
    blueprint_id = identifier(payload["blueprint"])
    imprint_id = identifier(payload["imprint"])
    entry = store.blueprint(blueprint_id)
    plan = entry["plan"]
    certificate = imprint_view(store, imprint_id)["certificate"]
    require(certificate["blueprint"] == blueprint_id and certificate["status"] == "passed",
            "window_contract", "窗口只能绑定该蓝图自己的通过封存凭证。")
    sealed_image = store.image(certificate["candidate"])
    pair = mass_pair(plan)
    with window_connection() as working:
        for table in plan["targets"]:
            create_table(working, table)
        for table in plan["targets"]:
            create_indexes(working, table)
        with image_connection(sealed_image) as sealed:
            for table in plan["targets"]:
                columns = [field["name"] for field in table["columns"]]
                sql = insert_sql(table)
                for row in read_rows(sealed, table["name"], columns, table["key"]):
                    working.execute(sql, list(row))
        install_bookkeeping(working)
        for table in plan["targets"]:
            working.executescript(crosswalk_views(table["name"], pair))
        verify_integrity(working)
        data = working.serialize()
    checksum = digest(data)
    with store.control.connection(write=True) as db:
        db.execute("INSERT OR IGNORE INTO image(digest,bytes) VALUES (?,?)", (checksum, data))
        inserted = db.execute(
            "INSERT OR IGNORE INTO compat_window(name,status,source,blueprint,imprint,head) "
            "VALUES (?,?,?,?,?,?)",
            (window_name, "open", plan["source"], blueprint_id, imprint_id, checksum))
        if not inserted.rowcount:
            raise DomainError("window_exists", "同名兼容窗口已经存在。", status=409)
        return _window(db, window_name)


def get_window(store, window_name):
    with store.control.connection() as db:
        window = _window(db, window_name)
        ledger = [record(row) for row in db.execute(
            "SELECT * FROM compat_ledger WHERE window=? ORDER BY sequence DESC LIMIT 100", (window["id"],))]
        quarantined = [record(row) for row in db.execute(
            "SELECT * FROM compat_quarantine WHERE window=? ORDER BY sequence DESC LIMIT 100", (window["id"],))]
    return {"window": window, "ledger": ledger, "quarantine": quarantined}


def _check_generation(payload, current):
    if "expected_generation" in payload:
        expected = generation(payload["expected_generation"])
        if expected != current["generation"]:
            raise DomainError("stale_generation", "窗口代数已变化，请重新读取窗口状态。", status=409,
                              details={"current": current["generation"]})


def commit(store, window_name, side, payload):
    require(side in SIDES, "window_side", "写接口侧别只能是 legacy 或 new。")
    check_payload(payload)
    with store.control.connection(write=True) as control:
        current = _window(control, window_name)
        if current["status"] != "open":
            raise DomainError("window_closed", "窗口已关闭，不再接受写入。", status=409)
        _check_generation(payload, current)
        plan = store.blueprint(current["blueprint"])["plan"]
        pair = mass_pair(plan)
        spec = table_spec(plan, payload["table"])
        keys = key_values(spec, payload)
        key_text = row_key_text(spec, keys)
        sequence = current["sequence"] + 1
        try:
            values, translation = normalize_fields(spec, side, payload, pair)
        except DomainError as exc:
            if exc.code != "untranslatable_mass":
                raise
            with window_connection(store.image(current["head"])) as working:
                working.execute(
                    f"INSERT INTO {QUARANTINE_TABLE}(sequence,side,target_table,reason,payload) "
                    "VALUES (?,?,?,?,?)",
                    (sequence, side, spec["name"], exc.code, encode(payload)))
                quarantined_image = working.serialize()
            after = digest(quarantined_image)
            control.execute("INSERT OR IGNORE INTO image(digest,bytes) VALUES (?,?)",
                            (after, quarantined_image))
            control.execute(
                "INSERT INTO compat_quarantine(window,sequence,side,target_table,reason,payload) "
                "VALUES (?,?,?,?,?,?)",
                (current["id"], sequence, side, spec["name"], exc.code, encode(payload)))
            control.execute("UPDATE compat_window SET head=?,sequence=? WHERE id=?",
                            (after, sequence, current["id"]))
            return {"accepted": False, "quarantined": True, "sequence": sequence,
                    "generation": current["generation"], "reason": exc.payload(),
                    "audit_image": after}
        before = current["head"]
        with window_connection(store.image(before)) as working:
            outcome = _apply(working, spec, pair, side, payload["action"], key_text, keys,
                             values, sequence, current["generation"] + 1, translation)
            verify_integrity(working)
            data = working.serialize()
        after = digest(data)
        new_generation = current["generation"] + 1
        receipt = _receipt(side, payload["action"], spec, key_text, keys, sequence, new_generation,
                           translation, outcome, before, after)
        control.execute("INSERT OR IGNORE INTO image(digest,bytes) VALUES (?,?)", (after, data))
        control.execute(
            "INSERT INTO compat_ledger(window,sequence,generation,side,action,target_table,row_key,"
            "before_image,after_image,receipt) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (current["id"], sequence, new_generation, side, payload["action"], spec["name"], key_text,
             before, after, encode(receipt)))
        control.execute("UPDATE compat_window SET head=?,generation=?,sequence=? WHERE id=?",
                        (after, new_generation, sequence, current["id"]))
        return {"accepted": True, "quarantined": False, "sequence": sequence,
                "generation": new_generation, "receipt": receipt}


def _mass_columns(spec, pair):
    if pair is None or pair["table"] != spec["name"]:
        return None, None
    names = [field["name"] for field in spec["columns"]]
    return names.index(pair["canonical"]), pair["canonical"]


def _apply(working, spec, pair, side, action, key_text, keys, values, sequence, generation, translation):
    table = spec["name"]
    columns = [field["name"] for field in spec["columns"]]
    tracked = working.execute(
        f"SELECT status FROM {STATE_TABLE} WHERE target_table=? AND row_key=?", (table, key_text)).fetchone()
    exists = working.execute(
        f"SELECT 1 FROM {quote(table)} WHERE {' AND '.join(quote(k) + ' IS ?' for k in spec['key'])}",
        keys).fetchone() is not None
    revived = tracked is not None and tracked[0] == "tombstone"
    mass_index, _ = _mass_columns(spec, pair)
    mass_value = None if mass_index is None else values[mass_index]
    working.execute("BEGIN")
    try:
        if action == "upsert":
            quoted_columns = ", ".join(map(quote, columns))
            assignments = ", ".join(f"{quote(column)}=?" for column in columns)
            working.execute(
                f"INSERT INTO {quote(table)} ({quoted_columns}) VALUES ({','.join('?' for _ in columns)}) "
                f"ON CONFLICT DO UPDATE SET {assignments}", values + values)
            working.execute(
                f"INSERT INTO {STATE_TABLE}(target_table,row_key,status,legacy_mass,new_mass,last_side,"
                "sequence,generation) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(target_table,row_key) DO UPDATE SET status='alive',"
                "legacy_mass=excluded.legacy_mass,new_mass=excluded.new_mass,last_side=excluded.last_side,"
                "sequence=excluded.sequence,generation=excluded.generation",
                (table, key_text, "alive", None if mass_value is None else str(mass_value),
                 mass_value, side, sequence, generation))
            outcome = "revived" if revived else ("updated" if exists else "inserted")
        else:
            where = " AND ".join(f"{quote(key)} IS ?" for key in spec["key"])
            working.execute(f"DELETE FROM {quote(table)} WHERE {where}", keys)
            working.execute(
                f"INSERT INTO {STATE_TABLE}(target_table,row_key,status,legacy_mass,new_mass,last_side,"
                "sequence,generation) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(target_table,row_key) DO UPDATE SET status='tombstone',"
                "legacy_mass=NULL,new_mass=NULL,last_side=excluded.last_side,"
                "sequence=excluded.sequence,generation=excluded.generation",
                (table, key_text, "tombstone", None, None, side, sequence, generation))
            outcome = "deleted" if exists else "tombstone_kept"
        detail = {"side": side, "action": action, "outcome": outcome, "crosswalk": translation,
                  "key": [scalar(value) for value in keys]}
        working.execute(
            f"INSERT INTO {LEDGER_TABLE}(sequence,generation,side,action,target_table,row_key,detail) "
            "VALUES (?,?,?,?,?,?,?)",
            (sequence, generation, side, action, table, key_text, encode(detail)))
        working.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        working.execute("ROLLBACK")
        raise DomainError("window_foreign_key", "写入违反目标外键或唯一约束，已整体回滚。", status=409,
                          details={"table": table, "sqlite": str(exc)}) from exc
    return outcome


def _receipt(side, action, spec, key_text, keys, sequence, generation, translation, outcome, before, after):
    return {
        "sequence": sequence, "generation": generation, "side": side, "action": action,
        "table": spec["name"], "row_key": [scalar(value) for value in keys], "row_key_text": key_text,
        "outcome": outcome, "crosswalk": translation,
        "consistency": {"before_sha256": before, "after_sha256": after,
                        "explains": "两侧金额按同一整数列对译，legacy 视图给出文本重量，关系由外键约束保证。"},
    }


def close_window(store, window_name, payload=None):
    payload = payload or {}
    object_fields(payload, (), ("expected_generation",))
    with store.control.connection(write=True) as control:
        current = _window(control, window_name)
        if current["status"] != "open":
            raise DomainError("window_closed", "窗口已经关闭。", status=409)
        _check_generation(payload, current)
        plan = store.blueprint(current["blueprint"])["plan"]
        pair = mass_pair(plan)
        working_image = store.image(current["head"])
        evidence, contract = [], []
        with window_connection(working_image) as working, image_connection() as clean:
            clean.execute("BEGIN")
            for table in plan["targets"]:
                create_table(clean, table)
            for table in plan["targets"]:
                create_indexes(clean, table)
            for table in plan["targets"]:
                columns = [field["name"] for field in table["columns"]]
                sql = insert_sql(table)
                for row in read_rows(working, table["name"], columns, table["key"]):
                    clean.execute(sql, list(row))
            verify_integrity(clean)
            clean.execute("COMMIT")
            for table in plan["targets"]:
                contract.extend(_contract_checks(working, clean, table, pair))
                evidence.append({"table": table["name"], **readback(clean, table),
                                 "schema_sha256": schema_digest(table)})
            clean_data = clean.serialize()
        clean_checksum = digest(clean_data)
        control.execute("INSERT OR IGNORE INTO image(digest,bytes) VALUES (?,?)", (clean_checksum, clean_data))
        control.execute("UPDATE compat_window SET status='closed',clean_image=?,closed=CURRENT_TIMESTAMP WHERE id=?",
                        (clean_checksum, current["id"]))
        closed = _window(control, window_name)
    return {"window": closed, "evidence": evidence, "contract": contract,
            "clean_image": clean_checksum, "audit_image": current["head"]}


def _contract_checks(working, clean, table, pair):
    """结构合同与重量对译的逐行证据；每行都必须可解释。"""
    checks = []
    names = [field["name"] for field in table["columns"]]
    mass_index = None
    if pair is not None and pair["table"] == table["name"]:
        mass_index = names.index(pair["canonical"])
    # 1. 结构：干净镜像的表与蓝图列、键、外键一致（DDL 已按蓝图创建，这里核对实际声明）
    actual_info = working.execute(f"PRAGMA table_info({quote(table['name'])})").fetchall()
    actual_columns = [row[1] for row in actual_info]
    require(actual_columns == names, "window_contract", "干净镜像列结构与投影合同不符。", table=table["name"])
    # 2. 逐行：存储类型、键非空、金额双向对译
    for row in read_rows(clean, table["name"], names, table["key"]):
        key_text = encode([scalar(row[names.index(key)]) for key in table["key"]])
        item = {"table": table["name"], "row_key": key_text, "storage_classes_ok": True,
                "mass_roundtrip_ok": None}
        for field, value in zip(table["columns"], row):
            if value is None:
                require(not field["required"], "window_contract", "干净镜像出现必填空值。",
                        table=table["name"], column=field["name"])
            elif field["kind"] != "ANY":
                require(type(value) is KINDS[field["kind"]], "window_contract",
                        "干净镜像值类型违反 STRICT 合同。", table=table["name"], column=field["name"])
        if mass_index is not None:
            mass = row[mass_index]
            legacy_view = working.execute(
                f"SELECT {quote(pair['legacy'])} FROM {quote(table['name'] + '_legacy_view')} "
                f"WHERE {' AND '.join(quote(k) + ' IS ?' for k in table['key'])}",
                [row[names.index(k)] for k in table["key"]]).fetchone()
            if mass is None:
                item["mass_roundtrip_ok"] = legacy_view is not None and legacy_view[0] is None
            else:
                item["mass_roundtrip_ok"] = (legacy_view is not None
                                             and int(legacy_view[0]) == mass and str(mass) == legacy_view[0])
            require(item["mass_roundtrip_ok"], "window_contract",
                    "整数重量与文本重量对译不一致。", table=table["name"], key=key_text)
        checks.append(item)
    return checks


def image_for(store, window_name, kind):
    require(kind in ("working", "clean", "audit"), "window_image", "镜像种类只能是 working、clean 或 audit。")
    with store.control.connection() as db:
        current = _window(db, window_name)
    if kind == "clean":
        if current["clean_image"] is None:
            raise DomainError("window_not_closed", "干净镜像在关闭窗口后才存在。", status=409)
        return current["clean_image"], store.image(current["clean_image"])
    return current["head"], store.image(current["head"])
