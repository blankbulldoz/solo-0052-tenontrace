"""按炉格范围把封存候选切成独立 SQLite 文件，并核对整批分片。

范围键是目标主键从首列开始的前若干列。归属规则：

- 主键以范围键开头的目标表按自身键值归片；
- 其余目标表沿着已声明的外键找到父行，跟随父行归属；
- 找不到父行的行（例如复合外键含空值）进入无范围的兜底片。

每片只从封存候选读取。跨片仍被引用的父行会复制进引用它的片，`_tenon_row`
里正本记 `owned`、复制记 `copy` 并写明归属片；`_tenon_reference` 逐条记录
引用依据来自本片（local）还是另一片（external）。因此同一父键出现在两片时，
只有归属片的 `owned` 行是主记录。
"""
import hashlib
import json

from .bounds import SHARDS
from .engine import image_connection, validate_header
from .errors import DomainError, require
from .names import name as identifier
from .names import quote
from .wire import digest, encode, scalar

FORMAT = "tenontrace-shard"
VERSION = 1
META = "_tenon_shard"
MEMBERS = "_tenon_row"
REFERENCES = "_tenon_reference"
RESIDUAL = "\u0000residual"
OWNED, COPY = "owned", "copy"
LOCAL, EXTERNAL = "local", "external"


def fields(value, required, optional=(), code="shard_spec"):
    require(isinstance(value, dict), code, "分片描述需要 JSON 对象。")
    missing = set(required) - value.keys()
    unknown = value.keys() - set(required) - set(optional)
    require(not missing and not unknown, code, "分片描述字段缺失或未识别。",
            missing=sorted(missing), unknown=sorted(unknown))
    return value


def canonical(value):
    return encode(scalar(value))


def encode_key(values):
    return encode([scalar(value) for value in values])


def decode_key(text):
    """Typed scalar pairs, same convention as row samples: [["integer","401"]]."""
    return json.loads(text)


def columns_of(table):
    return [field["name"] for field in table["columns"]]


def key_text(table, row):
    columns = columns_of(table)
    return encode_key([row[columns.index(column)] for column in table["key"]])


def range_label(text):
    return None if text == RESIDUAL else decode_key(text)


def range_sort(text):
    return (1, "") if text == RESIDUAL else (0, text)


def key_digest(pairs):
    combined = hashlib.sha256()
    for pair in sorted(set(pairs)):
        combined.update(encode(list(pair)).encode())
    return combined.hexdigest()


def specification(plan, payload):
    """Validate a range request against a frozen plan and return (key, width)."""
    fields(payload, ("key",), ("width",))
    raw = payload["key"]
    require(isinstance(raw, list) and raw, "shard_key", "范围键须为非空列名清单。")
    key = [identifier(column) for column in raw]
    width = payload.get("width", len(key))
    require(type(width) is int and 1 <= width <= len(key), "shard_width",
            "范围宽度须为不超过键列数的正整数。", width=width)
    key = key[:width]
    tables = [table for table in plan["targets"] if table["key"][:width] == key]
    require(tables, "shard_key", "没有目标表的主键以该范围键开始。", key=key, width=width)

    for table in tables:
        positions = [columns_of(table).index(column) for column in key]
        require(positions == list(range(width)), "shard_key",
                "范围键须按目标主键顺序从首列开始。", table=table["name"], key=table["key"])
    return key, width


def default_specification(plan):
    for table in plan["targets"]:
        if table["key"]:
            return {"key": table["key"][:1], "width": 1}
    raise DomainError("shard_key", "计划中没有可用于划分范围的目标主键。")


def load(plan, data):
    validate_header(data)
    rows = {}
    with image_connection(data) as db:
        for table in plan["targets"]:
            columns = columns_of(table)
            ordering = ",".join(quote(column) + " COLLATE BINARY" for column in table["key"])
            rows[table["name"]] = [tuple(row) for row in db.execute(
                f"SELECT {','.join(map(quote, columns))} FROM {quote(table['name'])} ORDER BY {ordering}")]
    return rows


class Model:
    """Rows, keys, and parent lookups for one candidate image."""

    def __init__(self, plan, rows):
        self.plan = plan
        self.by_name = {table["name"]: table for table in plan["targets"]}
        self.rows = rows
        self.row_at = {}
        for table in plan["targets"]:
            for row in rows[table["name"]]:
                self.row_at[(table["name"], key_text(table, row))] = row
        self._lookup = {}

    def parent(self, table, row, reference):
        parent = self.by_name[reference["table"]]
        columns = columns_of(table)
        parent_columns = columns_of(parent)
        local = [columns.index(column) for column in reference["columns"]]
        values = [row[index] for index in local]
        if any(value is None for value in values):
            return None
        needle = tuple(canonical(value) for value in values)
        cache_key = (parent["name"], tuple(reference["references"]))
        index = self._lookup.get(cache_key)
        if index is None:
            remote = [parent_columns.index(column) for column in reference["references"]]
            index = self._lookup[cache_key] = {
                tuple(canonical(parent_row[i]) for i in remote):
                    (parent["name"], key_text(parent, parent_row))
                for parent_row in self.rows[parent["name"]]}
        return index.get(needle)

    def references_of(self, identity):
        table = self.by_name[identity[0]]
        row = self.row_at[identity]
        for reference in table.get("foreign", []):
            parent = self.parent(table, row, reference)
            if parent is not None:
                yield reference, parent


def assign(plan, model, key, width):
    """Give every row exactly one owning range; returns (ranges, owner, anchors)."""
    owner = {}
    anchors = {}
    for table in plan["targets"]:
        if table["key"][:width] != key:
            anchors[table["name"]] = {"mode": "foreign", "columns": None}
            continue
        positions = [columns_of(table).index(column) for column in key]
        anchors[table["name"]] = {"mode": "range", "columns": list(key)}
        for row in model.rows[table["name"]]:
            values = [row[position] for position in positions]
            owner[(table["name"], key_text(table, row))] = encode_key(values)
    remaining = [(table["name"], key_text(table, row)) for table in plan["targets"]
                 if anchors[table["name"]]["mode"] == "foreign"
                 for row in model.rows[table["name"]]]
    changed = True
    while changed and remaining:
        changed = False
        waiting = []
        for identity in remaining:
            resolved = None
            for reference, parent in model.references_of(identity):
                if parent in owner:
                    resolved = (reference, parent)
                    break
            if resolved is None:
                waiting.append(identity)
                continue
            reference, parent = resolved
            owner[identity] = owner[parent]
            if anchors[identity[0]]["columns"] is None:
                anchors[identity[0]]["columns"] = list(reference["columns"])
                anchors[identity[0]]["parent"] = reference["table"]
            changed = True
        remaining = waiting
    for identity in remaining:
        owner[identity] = RESIDUAL
    return sorted(set(owner.values()), key=range_sort), owner, anchors


def expand(model, owner, range_text):
    """Rows present in one shard: owned rows plus the transitive parents they need."""
    present = {identity: OWNED for identity, value in owner.items() if value == range_text}
    origin = {}
    stack = list(present)
    while stack:
        identity = stack.pop()
        for _, parent in model.references_of(identity):
            if parent in present:
                continue
            present[parent] = COPY
            origin[parent] = owner[parent]
            stack.append(parent)
    return present, origin


def build(plan, data, payload, meta=None):
    """Build every shard for one range key.

    Returns (manifest, documents, images) where `images` maps shard name to bytes.
    `meta` supplies the provenance fields (blueprint, rehearsal, imprint).
    """
    meta = dict(meta or {})
    key, width = specification(plan, payload)
    model = Model(plan, load(plan, data))
    ranges, owner, anchors = assign(plan, model, key, width)
    require(len(ranges) <= SHARDS, "shard_count",
            "范围数超出单片集合上限，请加宽范围键。", ranges=len(ranges), limit=SHARDS)
    shard_names = {range_text: f"shard-{number:03d}" for number, range_text in enumerate(ranges)}
    totals = {table["name"]: len(model.rows[table["name"]]) for table in plan["targets"]}
    plan_sha = digest(encode(plan).encode())
    documents = []
    images = {}
    entries = []
    union = []
    copy_union = []
    for number, range_text in enumerate(ranges, start=1):
        name = shard_names[range_text]
        present, origin = expand(model, owner, range_text)
        references = []
        for identity in sorted(present):
            for _, parent in model.references_of(identity):
                parent_range = owner[parent] if parent in owner else origin[parent]
                references.append({
                    "child_table": identity[0], "child_key": identity[1], "child_role": present[identity],
                    "parent_table": parent[0], "parent_key": parent[1],
                    "parent_range": parent_range, "parent_shard": shard_names[parent_range],
                    "evidence": LOCAL if parent_range == range_text else EXTERNAL,
                })
        owned = {table["name"]: sum(1 for identity, role in present.items()
                                    if identity[0] == table["name"] and role == OWNED)
                 for table in plan["targets"]}
        copies = {table["name"]: sum(1 for identity, role in present.items()
                                     if identity[0] == table["name"] and role == COPY)
                  for table in plan["targets"]}
        document = {
            "format": FORMAT, "version": VERSION, "candidate": digest(data), "plan_sha256": plan_sha,
            "blueprint": meta.get("blueprint"), "rehearsal": meta.get("rehearsal"),
            "imprint": meta.get("imprint"), "key": key, "width": width,
            "shard": number, "name": name, "range": range_label(range_text), "range_key": range_text,
            "tables": totals, "shard_tables": {
                table["name"]: {"owned": owned[table["name"]], "copies": copies[table["name"]]}
                for table in plan["targets"]},
            "references": {"local": sum(1 for item in references if item["evidence"] == LOCAL),
                           "external": sum(1 for item in references if item["evidence"] == EXTERNAL)},
            "complete": True,
        }
        image = write_shard(plan, model, present, origin, references, document, range_text, shard_names)
        documents.append(document)
        images[name] = image
        owned_keys = [(identity[0], identity[1]) for identity, role in present.items() if role == OWNED]
        copy_keys = [(identity[0], identity[1]) for identity, role in present.items() if role == COPY]
        union.extend(owned_keys)
        copy_union.extend(copy_keys)
        entries.append({
            "name": name, "shard": number, "sha256": digest(image), "bytes": len(image),
            "range": range_label(range_text), "range_key": range_text, "owned": {n: c for n, c in owned.items() if c},
            "copies": {n: c for n, c in copies.items() if c},
            "copy_origins": _copy_origins(present, origin, shard_names),
            "owned_keys_sha256": key_digest(owned_keys), "copies_keys_sha256": key_digest(copy_keys),
            "references": document["references"],
            "cross_range": sorted(
                {(item["parent_table"], item["parent_key"], item["parent_range"], item["parent_shard"])
                 for item in references if item["evidence"] == EXTERNAL}),
        })
    manifest = {
        "format": FORMAT, "version": VERSION, "candidate": digest(data),
        "blueprint": meta.get("blueprint"), "rehearsal": meta.get("rehearsal"),
        "imprint": meta.get("imprint"), "plan_sha256": plan_sha,
        "key": key, "width": width, "tables": [table["name"] for table in plan["targets"]],
        "totals": totals, "anchors": anchors,
        "ranges": [{"range": range_label(text), "range_key": text, "shard": shard_names[text]}
                   for text in ranges],
        "shards": entries, "owned_keys_sha256": key_digest(union),
        "primary_index": _primary_index(entries),
        "plan": plan,
    }
    manifest["manifest_sha256"] = manifest_digest(manifest)
    return manifest, documents, images


def _copy_origins(present, origin, shard_names):
    counts = {}
    for identity, role in present.items():
        if role == COPY:
            source = shard_names[origin[identity]]
            counts[source] = counts.get(source, 0) + 1
    return dict(sorted(counts.items()))


def _primary_index(entries):
    """List every parent key held as a copy elsewhere, with the shard that owns it.

    This answers "the same parent key shows up in two shards, which one is the
    primary record": only the `primary_shard` owns it, every other holder is a copy.
    """
    seen = {}
    for entry in entries:
        for table, key, parent_range, parent_shard in entry["cross_range"]:
            item = seen.setdefault((table, key), {
                "table": table, "key": key, "key_values": decode_key(key),
                "primary_shard": parent_shard, "primary_range": range_label(parent_range),
                "copied_into": []})
            if entry["name"] not in item["copied_into"]:
                item["copied_into"].append(entry["name"])
    return [seen[identity] for identity in sorted(seen)]


def write_shard(plan, model, present, origin, references, document, range_text, shard_names):
    with image_connection() as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN")
        db.execute(f"CREATE TABLE {quote(META)} (field TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT, WITHOUT ROWID")
        db.execute(f"CREATE TABLE {quote(MEMBERS)} (table_name TEXT NOT NULL, key_text TEXT NOT NULL, "
                   "row_text TEXT NOT NULL, role TEXT NOT NULL, origin_shard TEXT, origin_range TEXT, "
                   "PRIMARY KEY (table_name, row_text)) STRICT, WITHOUT ROWID")
        db.execute(f"CREATE TABLE {quote(REFERENCES)} (child_table TEXT NOT NULL, child_key TEXT NOT NULL, "
                   "child_role TEXT NOT NULL, parent_table TEXT NOT NULL, parent_key TEXT NOT NULL, "
                   "parent_shard TEXT NOT NULL, evidence TEXT NOT NULL, "
                   "PRIMARY KEY (child_table, child_key, parent_table, parent_key)) STRICT, WITHOUT ROWID")
        db.execute(f"CREATE INDEX _tenon_row_role ON {quote(MEMBERS)}(role)")
        db.execute(f"CREATE INDEX _tenon_reference_evidence ON {quote(REFERENCES)}(evidence)")
        for table in plan["targets"]:
            clauses = ", ".join(column_sql(field) for field in table["columns"])
            foreign = ", ".join(
                f'FOREIGN KEY ({",".join(map(quote, reference["columns"]))}) '
                f'REFERENCES {quote(reference["table"])} '
                f'({",".join(map(quote, reference["references"]))}) '
                'DEFERRABLE INITIALLY DEFERRED'
                for reference in table.get("foreign", []))
            db.execute(f"CREATE TABLE {quote(table['name'])} ({clauses}, "
                       f'PRIMARY KEY ({",".join(map(quote, table["key"]))})'
                       f'{", " + foreign if foreign else ""}) STRICT, WITHOUT ROWID')
            for index in table.get("indexes", []):
                db.execute(f'CREATE {"UNIQUE " if index["unique"] else ""}INDEX '
                           f'{quote(index["name"])} ON {quote(table["name"])} '
                           f'({",".join(map(quote, index["columns"]))})')
        for identity in sorted(present):
            table = model.by_name[identity[0]]
            row = model.row_at[identity]
            columns = columns_of(table)
            db.execute(f"INSERT INTO {quote(table['name'])} ({','.join(map(quote, columns))}) "
                       f"VALUES ({','.join('?' for _ in columns)})", row)
            role = present[identity]
            origin_shard = origin_range = None
            if role == COPY:
                origin_shard = encode(shard_names[origin[identity]])
                origin_range = None if origin[identity] == RESIDUAL else encode(range_label(origin[identity]))
            db.execute(f"INSERT INTO {quote(MEMBERS)} VALUES (?,?,?,?,?,?)",
                       (identity[0], identity[1], row_text(table, row), role,
                        origin_shard, origin_range))
        for item in references:
            db.execute(f"INSERT INTO {quote(REFERENCES)} VALUES (?,?,?,?,?,?,?)",
                       (item["child_table"], item["child_key"], item["child_role"], item["parent_table"],
                        item["parent_key"], item["parent_shard"], item["evidence"]))
        db.execute(f"INSERT INTO {quote(META)} VALUES ('document', ?)", (encode(document),))
        for field, value in sorted(document.items()):
            db.execute(f"INSERT INTO {quote(META)} VALUES (?, ?)", (field, encode(value)))
        db.execute("COMMIT")
        return db.serialize()


def row_text(table, row):
    return encode([scalar(value) for value in row])


def column_sql(field):
    return f'{quote(field["name"])} {field["kind"]}{" NOT NULL" if field["required"] else ""}'


def manifest_digest(manifest):
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    return digest(encode(body).encode())


def inspect(data):
    """Read one shard on its own; returns (document, observed)."""
    validate_header(data)
    with image_connection(data) as db:
        rows = db.execute(f"SELECT field, value FROM {quote(META)}").fetchall()
        require(rows and dict(rows).get("document"), "shard_meta",
                "文件缺少分片说明表或说明记录。")
        document = json.loads(dict(rows)["document"])
        require(document.get("format") == FORMAT, "shard_meta", "文件不是榫谱分片。")
        require(document.get("version") == VERSION, "shard_version", "分片格式版本不受支持。")
        require(set(document.get("shard_tables", {})) == set(document.get("tables", {})),
                "shard_tables", "分片说明中的目标表清单不一致。")
        observed = {"owned": {}, "copies": {}, "owned_keys": [], "copies_detail": [], "references": []}
        for table_name in sorted(document["shard_tables"]):
            declared = document["shard_tables"][table_name]
            actual = db.execute(f"SELECT count(*) FROM {quote(table_name)}").fetchone()[0]
            roles = dict(db.execute(f"SELECT role, count(*) FROM {quote(MEMBERS)} "
                                    "WHERE table_name=? GROUP BY role", (table_name,)).fetchall())
            owned, copies = roles.get(OWNED, 0), roles.get(COPY, 0)
            require(owned == declared["owned"] and copies == declared["copies"] and actual == owned + copies,
                    "shard_members", "分片的行归属与实际表内容不一致。", table=table_name)
            observed["owned"][table_name] = owned
            observed["copies"][table_name] = copies
            members = {row[0] for row in db.execute(
                f"SELECT row_text FROM {quote(MEMBERS)} WHERE table_name=?", (table_name,))}
            columns = [column[1] for column in db.execute(f"PRAGMA table_xinfo({quote(table_name)})")]
            seen = {row_text({}, row) for row in
                    db.execute(f"SELECT {','.join(map(quote, columns))} FROM {quote(table_name)}")}
            require(seen == members and len(seen) == actual, "shard_members",
                    "实际行与归属表不一致。", table=table_name,
                    missing=len(members - seen), unexpected=len(seen - members))
        for table_name, text, role in db.execute(
                f"SELECT table_name, key_text, row_text FROM {quote(MEMBERS)} WHERE role=? "
                "ORDER BY table_name, key_text", (OWNED,)):
            observed["owned_keys"].append((table_name, text))
        for table_name, text, origin_shard, origin_range in db.execute(
                f"SELECT table_name, key_text, origin_shard, origin_range FROM {quote(MEMBERS)} "
                "WHERE role=? ORDER BY table_name, key_text", (COPY,)):
            observed["copies_detail"].append({
                "table": table_name, "key": text,
                "origin_shard": json.loads(origin_shard) if origin_shard is not None else None,
                "origin_range": json.loads(origin_range) if origin_range is not None else None})
        for row in db.execute(f"SELECT * FROM {quote(REFERENCES)} "
                              "ORDER BY child_table, child_key, parent_table, parent_key"):
            observed["references"].append(dict(zip(
                ("child_table", "child_key", "child_role", "parent_table", "parent_key",
                 "parent_shard", "evidence"), row)))
        integrity = [row[0] for row in db.execute("PRAGMA integrity_check(10)") if row[0] != "ok"]
        foreign = [list(row) for row in db.execute("PRAGMA foreign_key_check").fetchall()]
        require(not integrity and not foreign, "shard_integrity", "分片自身的完整性或引用检查失败。",
                findings=integrity[:10], references=foreign[:10])
        for item in observed["references"]:
            require(item["evidence"] in {LOCAL, EXTERNAL}, "shard_reference", "引用依据取值无效。")
            if item["evidence"] == EXTERNAL:
                require(item["parent_shard"] != document["name"], "shard_reference",
                        "外部依据不能指向本片。", reference=item)
        for item in observed["copies_detail"]:
            require(item["origin_shard"] not in {None, document["name"]}, "shard_copy",
                    "复制行须注明另一片的归属。", table=item["table"], key=item["key"])
    return document, observed


def verify(manifest, files, candidate=None):
    """Check a delivered collection. `files` maps shard name to bytes.

    Structural checks bind every file to the manifest and cross-check keys across
    shards. Passing `candidate` (the sealed image bytes) also recomputes the
    partition and compares every owned row, copy, and reference.
    """
    require(manifest.get("format") == FORMAT and manifest.get("version") == VERSION,
            "shard_manifest", "清单不是榫谱分片清单。")
    require(manifest.get("manifest_sha256") == manifest_digest(manifest),
            "shard_manifest", "清单摘要与内容不符。")
    declared = {item["name"]: item for item in manifest["shards"]}
    require(len(declared) == len(manifest["shards"]), "shard_manifest", "清单中的分片名称重复。")
    present = {name: files[name] for name in declared if name in files}
    missing = [name for name in declared if name not in files]
    extra = sorted(name for name in files if name not in declared)
    unreadable = []
    problems = []
    inspected = {}
    for name, entry in declared.items():
        if name not in present:
            continue
        data = present[name]
        if digest(data) != entry["sha256"]:
            problems.append({"code": "shard_checksum", "shard": name,
                             "expected": entry["sha256"], "actual": digest(data)})
            continue
        try:
            document, observed = inspect(data)
        except (DomainError, KeyError, ValueError) as exc:
            if isinstance(exc, DomainError):
                problems.append({"code": exc.code, "shard": name, "message": str(exc),
                                 "details": exc.details})
            else:
                problems.append({"code": "shard_meta", "shard": name,
                                 "message": "分片说明记录无法解析。"})
            unreadable.append(name)
            continue
        inspected[name] = (document, observed)
        for field, expected in (("candidate", manifest["candidate"]), ("plan_sha256", manifest["plan_sha256"]),
                                ("name", name), ("range", entry["range"]),
                                ("key", manifest["key"]), ("width", manifest["width"])):
            if document.get(field) != expected:
                problems.append({"code": "shard_identity", "shard": name, "field": field,
                                 "expected": expected, "actual": document.get(field)})
        if {n: c for n, c in observed["owned"].items() if c} != entry["owned"]:
            problems.append({"code": "shard_owned_counts", "shard": name,
                             "expected": entry["owned"], "actual": observed["owned"]})
        if {n: c for n, c in observed["copies"].items() if c} != entry["copies"]:
            problems.append({"code": "shard_copy_counts", "shard": name,
                             "expected": entry["copies"], "actual": observed["copies"]})
        observed_owned_digest = key_digest(observed["owned_keys"])
        if observed_owned_digest != entry["owned_keys_sha256"]:
            problems.append({"code": "shard_owned_keys", "shard": name,
                             "expected": entry["owned_keys_sha256"], "actual": observed_owned_digest})
        copy_keys = [(item["table"], item["key"]) for item in observed["copies_detail"]]
        if key_digest(copy_keys) != entry["copies_keys_sha256"]:
            problems.append({"code": "shard_copy_keys", "shard": name,
                             "expected": entry["copies_keys_sha256"], "actual": key_digest(copy_keys)})
    owned_by_shard = {name: set(item["owned_keys"]) for name, (_, item) in inspected.items()}
    for name, (document, observed) in inspected.items():
        for item in observed["copies_detail"]:
            origin = item["origin_shard"]
            if origin not in declared:
                problems.append({"code": "shard_copy_origin", "shard": name, "table": item["table"],
                                 "key": item["key"], "parent_shard": origin})
            elif origin in owned_by_shard and (item["table"], item["key"]) not in owned_by_shard[origin]:
                problems.append({"code": "shard_copy_origin_key", "shard": name, "table": item["table"],
                                 "key": item["key"], "parent_shard": origin})
        for item in observed["references"]:
            origin = item["parent_shard"]
            if item["evidence"] == LOCAL:
                if origin != name:
                    problems.append({"code": "shard_local_evidence", "shard": name,
                                     "child_table": item["child_table"], "child_key": item["child_key"],
                                     "parent_table": item["parent_table"], "parent_key": item["parent_key"],
                                     "parent_shard": origin})
            elif origin not in declared:
                problems.append({"code": "shard_external_origin", "shard": name, "reference": item})
            elif origin in owned_by_shard and \
                    (item["parent_table"], item["parent_key"]) not in owned_by_shard[origin]:
                problems.append({"code": "shard_external_key", "shard": name, "reference": item})
    union = [pair for items in owned_by_shard.values() for pair in items]
    coverage = {}
    for name, (_, observed) in inspected.items():
        for table, count in observed["owned"].items():
            coverage[table] = coverage.get(table, 0) + count
    if not missing and not extra and not unreadable:
        if key_digest(union) != manifest["owned_keys_sha256"] or len(union) != len(set(union)):
            problems.append({"code": "collection_owned_keys",
                             "expected": manifest["owned_keys_sha256"], "actual": key_digest(union),
                             "rows": len(union), "distinct": len(set(union))})
        copies_union = [pair for _, observed in inspected.values()
                        for pair in ((item["table"], item["key"]) for item in observed["copies_detail"])]
        if "copies_keys_sha256" in manifest and key_digest(copies_union) != manifest["copies_keys_sha256"]:
            problems.append({"code": "collection_copy_keys",
                             "expected": manifest["copies_keys_sha256"],
                             "actual": key_digest(copies_union)})
        for table, total in manifest["totals"].items():
            if coverage.get(table, 0) != total:
                problems.append({"code": "collection_rows", "table": table,
                                 "expected": total, "actual": coverage.get(table, 0),
                                 "difference": coverage.get(table, 0) - total})
    if candidate is not None:
        problems.extend(compare_candidate(manifest, inspected, candidate))
    gap = describe_gap(manifest, declared, missing, unreadable, inspected, coverage)
    status = "complete" if not missing and not extra and not problems else (
        "incomplete" if missing else "extra" if extra else "mismatch")
    return {"status": status, "candidate": manifest["candidate"], "plan_sha256": manifest["plan_sha256"],
            "primary_index": manifest.get("primary_index", []),
            "blueprint": manifest.get("blueprint"), "rehearsal": manifest.get("rehearsal"),
            "imprint": manifest.get("imprint"), "key": manifest["key"], "width": manifest["width"],
            "totals": manifest["totals"], "covered": coverage, "ranges": manifest["ranges"],
            "shards": sorted(declared), "present": sorted(inspected), "missing": missing,
            "unreadable": unreadable, "extra": extra, "gap": gap, "problems": problems}


def compare_candidate(manifest, inspected, candidate):
    """Recompute the partition from the sealed image and compare every shard."""
    problems = []
    if digest(candidate) != manifest["candidate"]:
        problems.append({"code": "candidate_checksum", "expected": manifest["candidate"],
                         "actual": digest(candidate)})
    plan = manifest.get("plan")
    if not isinstance(plan, dict) or digest(encode(plan).encode()) != manifest["plan_sha256"]:
        return [{"code": "candidate_plan", "message": "清单内嵌的计划与 plan_sha256 不符，无法重算。"}]
    model = Model(plan, load(plan, candidate))
    ranges, owner, _ = assign(plan, model, manifest["key"], manifest["width"])
    names = {text: f"shard-{number:03d}" for number, text in enumerate(ranges)}
    expected_names = set(names.values())
    if not expected_names >= set(inspected):
        problems.append({"code": "candidate_shards", "expected": sorted(expected_names),
                         "actual": sorted(inspected)})
    unexpected = sorted(set(inspected) - expected_names)
    if unexpected:
        problems.append({"code": "candidate_unknown_shards", "shards": unexpected})
    for name, (document, observed) in inspected.items():
        range_text = document.get("range_key") or RESIDUAL
        if names.get(range_text) != name:
            problems.append({"code": "candidate_range", "shard": name,
                             "expected": names.get(range_text), "actual": name})
            continue
        present, origin = expand(model, owner, range_text)
        expected_owned = sorted(identity for identity, role in present.items() if role == OWNED)
        expected_copies = sorted(identity for identity, role in present.items() if role == COPY)
        if sorted(observed["owned_keys"]) != expected_owned:
            problems.append({"code": "candidate_owned_mismatch", "shard": name,
                             "missing": _missing(expected_owned, observed["owned_keys"]),
                             "unexpected": _missing(observed["owned_keys"], expected_owned)})
        if sorted((item["table"], item["key"]) for item in observed["copies_detail"]) != expected_copies:
            problems.append({"code": "candidate_copy_mismatch", "shard": name,
                             "missing": _missing(expected_copies, [item["table"] for item in observed["copies_detail"]]),
                             "unexpected": _missing([(i["table"], i["key"]) for i in observed["copies_detail"]],
                                                    expected_copies)})
        expected_references = sorted(
            (identity[0], identity[1], parent[0], parent[1],
             LOCAL if owner.get(parent, origin.get(parent)) == range_text else EXTERNAL)
            for identity in present for _, parent in model.references_of(identity))
        actual_references = sorted((item["child_table"], item["child_key"], item["parent_table"],
                                    item["parent_key"], item["evidence"])
                                   for item in observed["references"])
        if actual_references != expected_references:
            problems.append({"code": "candidate_reference_mismatch", "shard": name,
                             "missing": _missing(expected_references, actual_references),
                             "unexpected": _missing(actual_references, expected_references)})
    for table, total in manifest["totals"].items():
        actual = sum(1 for (name, _) in owner if name == table)
        if actual != total:
            problems.append({"code": "candidate_totals", "table": table,
                             "manifest": total, "candidate": actual})
    return problems


def _missing(left, right):
    remaining = list(right)
    result = []
    for item in left:
        if item in remaining:
            remaining.remove(item)
        else:
            result.append(list(item) if isinstance(item, tuple) else item)
    return result[:20]


def describe_gap(manifest, declared, missing, unreadable, inspected, coverage):
    gaps = []
    for name in list(missing) + list(unreadable):
        entry = declared[name]
        copies = []
        references = []
        for other, (_, observed) in inspected.items():
            for item in observed["copies_detail"]:
                if item["origin_shard"] == name:
                    copies.append({"shard": other, "table": item["table"], "key": item["key"],
                                   "origin_range": item["origin_range"]})
            for item in observed["references"]:
                if item["evidence"] == EXTERNAL and item["parent_shard"] == name:
                    references.append({"shard": other, "child_table": item["child_table"],
                                       "child_key": item["child_key"], "child_role": item["child_role"],
                                       "parent_table": item["parent_table"], "parent_key": item["parent_key"]})
        gaps.append({"shard": name, "range": entry["range"], "owned": entry["owned"],
                     "reason": "absent" if name in missing else "unreadable",
                     "copies_lost": entry["copies"], "owned_keys_sha256": entry["owned_keys_sha256"],
                     "copies_held_elsewhere": copies[:20], "externally_referenced_by": references[:20],
                     "dependent_counts": {"copies": len(copies), "references": len(references)}})
    shortfall = {table: {"expected": total, "covered": coverage.get(table, 0),
                         "missing": total - coverage.get(table, 0)}
                 for table, total in manifest["totals"].items() if coverage.get(table, 0) != total}
    return {"missing": list(missing), "unreadable": list(unreadable),
            "shards": gaps, "shortfall": shortfall}
