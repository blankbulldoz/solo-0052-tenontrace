"""离线抽查：从封存证据出发导出可脱离工作台核验的父子行材料。

抽查包只携带请求范围内的完整行（父表炉格行与可达子表检测行），但每张表都附带
封存候选中该表全部行的行哈希。审核端因此可以：

1. 用封存凭证中的 content_sha256 / rows / schema_sha256 重新核对行哈希集合；
2. 证明每个收到的行确实属于原候选（成员性）；
3. 用范围边界（外键闭包）证明该范围没有漏掉检测行（范围完整性）。

所有判定都基于封存时固定的凭证，不依赖工作台或控制库。
"""
from .engine import image_connection
from .errors import DomainError, require
from .fingerprints import native_row, row_hash, schema_digest, wire_row
from .imprints import view
from .names import name
from .records import identifier
from .rows import read_rows
from .shapes import array, object_fields
from .wire import digest, encode


def _table_plan(plan):
    return {table["name"]: table for table in plan["targets"]}


def create(store, number, payload):
    object_fields(payload, ("root_table", "keys"))
    root = name(payload["root_table"])
    keys = array(payload["keys"], 1, 100)
    imprint = view(store, identifier(number))
    certificate = imprint["certificate"]
    require(certificate["status"] == "passed", "spotcheck_blocked", "只有通过并封存的候选可以抽查。")
    candidate = store.image(certificate["candidate"])
    require(digest(candidate) == imprint["checksum"] == certificate["candidate"],
            "image_integrity", "封存候选字节与凭证摘要不符。")
    entry = store.blueprint(imprint["certificate"]["blueprint"])
    plan = entry["plan"]
    targets = _table_plan(plan)
    require(root in targets, "spotcheck_root", "抽查根表不在迁移计划的目标表内。", table=root)

    requested = []
    seen = set()
    arity = len(targets[root]["key"])
    for raw in keys:
        key = array(raw, arity, arity)
        normalized = tuple(key)
        require(normalized not in seen, "spotcheck_key", "抽查复合键不能重复。", key=list(normalized))
        seen.add(normalized)
        requested.append(normalized)

    with image_connection(candidate) as db:
        loaded = _load_tables(db, targets)
    columns = {name_: [f["name"] for f in targets[name_]["columns"]] for name_ in targets}

    by_key = {name_: {row["key"]: row for row in rows} for name_, rows in loaded.items()}
    for key in requested:
        require(key in by_key[root], "spotcheck_key_missing", "请求的根表复合键在候选中不存在。", key=list(key))

    # 外键邻接：子表 -> (子表外键列, 父表, 父表引用列)，按外键分组闭包。
    incoming = {name_: [] for name_ in targets}
    for name_, table in targets.items():
        for ref in table["foreign"]:
            incoming[ref["table"]].append((name_, ref["columns"], ref["references"]))

    # 范围 = 请求的根键 + 沿外键可达的全部父子行；NULL 外键行不可达。
    scope_keys = {name_: set() for name_ in targets}
    scope_keys[root] = set(requested)
    queue = [root]
    while queue:
        parent = queue.pop(0)
        parent_index = by_key[parent]
        for child, local_cols, remote_cols in incoming[parent]:
            local_pos = [columns[child].index(c) for c in local_cols]
            remote_pos = [columns[parent].index(c) for c in remote_cols]
            reached = scope_keys[child]
            before = len(reached)
            for parent_key in scope_keys[parent]:
                parent_row = parent_index[parent_key]["values"]
                wanted = tuple(parent_row[pos] for pos in remote_pos)
                for row in loaded[child]:
                    local = tuple(row["values"][pos] for pos in local_pos)
                    if all(value is not None for value in local) and local == wanted:
                        reached.add(row["key"])
            if len(reached) != before:
                queue.append(child)

    tables = []
    for name_ in plan_order(plan, targets):
        table = targets[name_]
        rows = loaded[name_]
        all_hashes = sorted(row["hash"] for row in rows)
        scoped = sorted((row for row in rows if row["key"] in scope_keys[name_]),
                        key=lambda row: row["key"])
        tables.append({
            "table": name_,
            "definition": _definition(table),
            "key": list(table["key"]),
            "rows": [wire_row(row["values"]) for row in scoped],
            "row_hashes": all_hashes,
            "scope_hashes": [row["hash"] for row in scoped],
            "scope_count": len(scoped),
        })

    pack = {
        "format": 1,
        "kind": "tenontrace_spotcheck",
        "created_utc": _utc_now(),
        "imprint": imprint["id"],
        "candidate_sha256": certificate["candidate"],
        "plan_sha256": certificate["plan_sha256"],
        "certificate": certificate,
        "scope": {"root_table": root, "keys": [list(key) for key in requested]},
        "tables": tables,
    }
    pack["pack_sha256"] = digest(encode(_without_checksum(pack)).encode())
    return pack


def plan_order(plan, targets):
    return [table["name"] for table in plan["targets"]]


def _definition(table):
    return {"name": table["name"], "columns": table["columns"], "key": table["key"],
            "foreign": table["foreign"], "indexes": table["indexes"]}


def _load_tables(db, targets):
    loaded = {}
    for name_, table in targets.items():
        cols = [f["name"] for f in table["columns"]]
        rows = []
        for values in read_rows(db, name_, cols, table["key"]):
            rows.append({"values": list(values), "key": tuple(values[cols.index(k)] for k in table["key"]),
                         "hash": row_hash(values)})
        loaded[name_] = rows
    return loaded


def _utc_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _without_checksum(pack):
    return {key: value for key, value in pack.items() if key != "pack_sha256"}


def verify(pack):
    """纯函数式离线核验，返回结构化结论；不访问工作台、控制库或网络。"""
    try:
        return _verify(pack)
    except DomainError as exc:
        return {"status": "failed", "imprint": pack.get("imprint"),
                "candidate_sha256": pack.get("candidate_sha256"), "root_table": None,
                "requested_keys": [], "tables": [],
                "findings": [{"code": exc.code, "message": str(exc), "details": exc.details}]}


def _verify(pack):
    findings = []

    def fail(code, message, **details):
        findings.append({"code": code, "message": message, "details": details})

    object_fields(pack, ("format", "kind", "created_utc", "imprint", "candidate_sha256", "plan_sha256",
                         "certificate", "scope", "tables", "pack_sha256"))
    require(pack["kind"] == "tenontrace_spotcheck" and pack["format"] == 1,
            "spotcheck_format", "无法识别的抽查包格式。")
    checksum = digest(encode(_without_checksum(pack)).encode())
    if checksum != pack["pack_sha256"]:
        fail("pack_integrity", "抽查包内容与包内摘要不符。", expected=pack["pack_sha256"], actual=checksum)

    certificate = pack["certificate"]
    expected_cert = digest(encode({key: value for key, value in certificate.items()
                                   if key != "certificate_sha256"}).encode())
    if expected_cert != certificate.get("certificate_sha256"):
        fail("cert_mismatch", "封存凭证自校验摘要不符，固定证据已被改动。")
    if certificate.get("candidate") != pack["candidate_sha256"]:
        fail("cert_mismatch", "抽查包候选摘要与封存凭证不一致。")
    if certificate.get("plan_sha256") != pack["plan_sha256"]:
        fail("cert_mismatch", "抽查包计划摘要与封存凭证不一致。")

    evidence = {item["table"]: item for item in certificate.get("tables", [])}
    scope = pack["scope"]
    root = scope["root_table"]
    requested = {tuple(key) for key in scope["keys"]}
    rebuilt_scope = {}
    summary = []

    for entry in pack["tables"]:
        name_ = entry["table"]
        fact = evidence.get(name_)
        if fact is None:
            fail("content_digest", "表不在封存凭证的证据清单内。", table=name_)
            continue
        if schema_digest(entry["definition"]) != fact["schema_sha256"]:
            fail("schema_digest", "表结构摘要与封存凭证不符。", table=name_)

        all_hashes = entry["row_hashes"]
        if len(all_hashes) != fact["rows"]:
            fail("content_digest", "全表行数与封存凭证不符。",
                 table=name_, expected=fact["rows"], actual=len(all_hashes))
        combined = digest(b"".join(bytes.fromhex(value) for value in all_hashes))
        if combined != fact["content_sha256"]:
            fail("content_digest", "全表内容指纹与封存凭证不符，范围外哈希集合被改动。", table=name_)

        sealed_set = set(all_hashes)
        if not set(entry["scope_hashes"]) <= sealed_set:
            fail("content_digest", "范围哈希不是全表哈希集合的子集。", table=name_)

        cols = [f["name"] for f in entry["definition"]["columns"]]
        key_cols = entry["key"]
        delivered, delivered_hashes, delivered_dupes = [], set(), set()
        for wire_values in entry["rows"]:
            values = native_row(wire_values)
            require(len(values) == len(cols), "spotcheck_row", "行的列数与表结构不符。", table=name_)
            recomputed = row_hash(values)
            if recomputed not in sealed_set:
                # 收到的行无法对应任何封存行：被换成别的炉格的值或被改写。
                fail("row_unknown", "收到的行不属于原候选，疑似替换或改写。",
                     table=name_, row_hash=recomputed)
            if recomputed in delivered_hashes:
                delivered_dupes.add(recomputed)
            delivered_hashes.add(recomputed)
            key = tuple(values[cols.index(k)] for k in key_cols)
            delivered.append({"values": values, "hash": recomputed, "key": key})

        for duplicate in sorted(delivered_dupes):
            fail("row_unknown", "同一封存行在抽查包中重复出现。", table=name_, row_hash=duplicate)

        declared = set(entry["scope_hashes"])
        if delivered_hashes != declared:
            for missing in sorted(declared - delivered_hashes):
                # 范围边界要求该行存在，但审核端没有收到对应行：检测行被漏掉/删除。
                fail("scope_missing", "范围内的封存行缺失，检测行被漏掉或删除。",
                     table=name_, row_hash=missing)
            for extra in sorted(delivered_hashes - declared):
                fail("row_unknown", "交付行不在声明的抽查范围内。", table=name_, row_hash=extra)

        rebuilt_scope[name_] = {"rows": delivered, "columns": cols, "key": key_cols,
                                "definition": entry["definition"]}
        summary.append({"table": name_, "scoped_rows": len(delivered), "table_rows": fact["rows"]})

    # 范围根键必须精确等于请求的复合键。
    if root in rebuilt_scope:
        root_keys = {row["key"] for row in rebuilt_scope[root]["rows"]}
        if root_keys != requested:
            for key in sorted(requested - root_keys):
                fail("scope_missing", "请求抽查的炉格根行未交付。", table=root, key=list(key))
            for key in sorted(root_keys - requested):
                fail("row_unknown", "交付了未请求的炉格根行。", table=root, key=list(key))

    # 外键闭包：范围内每个非空外键必须指向范围内的父行，证明父子范围没有缺口。
    for name_, state in rebuilt_scope.items():
        for ref in state["definition"]["foreign"]:
            parent_state = rebuilt_scope.get(ref["table"])
            if parent_state is None:
                fail("scope_closure", "外键父表不在抽查包内。", table=name_, parent=ref["table"])
                continue
            local_pos = [state["columns"].index(c) for c in ref["columns"]]
            remote_pos = [parent_state["columns"].index(c) for c in ref["references"]]
            parent_index = {row["key"]: row["values"] for row in parent_state["rows"]}
            for row in state["rows"]:
                local = tuple(row["values"][pos] for pos in local_pos)
                if any(value is None for value in local):
                    continue
                matched = None
                for parent_key, parent_values in parent_index.items():
                    remote = tuple(parent_values[pos] for pos in remote_pos)
                    if remote == local:
                        matched = parent_key
                        break
                if matched is None:
                    fail("scope_closure", "范围内子行引用的父行不在抽查范围内，范围不完整。",
                         table=name_, parent=ref["table"], key=list(row["key"]))

    status = "passed" if not findings else "failed"
    return {"status": status, "imprint": pack["imprint"], "candidate_sha256": pack["candidate_sha256"],
            "root_table": root, "requested_keys": [list(key) for key in sorted(requested)],
            "tables": summary, "findings": findings}
