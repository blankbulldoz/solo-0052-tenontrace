from .bounds import IMAGE_BYTES, MAX_LIST
from .errors import DomainError, require
from .records import checksum, identifier, record, wanted
from .wire import decode_key, digest, encode


def put_image(db, expected, data):
    require(len(data) <= IMAGE_BYTES and expected == digest(data), "image_identity", "镜像大小或摘要与登记事实不符。")
    db.execute("INSERT OR IGNORE INTO image VALUES (?, ?)", (expected, data))


def namespace_state(db, namespace):
    entry = wanted(db, "SELECT * FROM key_namespace WHERE name=?", (namespace,))
    tally = {row["state"]: row["n"] for row in db.execute(
        "SELECT state, count(*) AS n FROM key_mapping WHERE namespace=? GROUP BY state", (namespace,))}
    return {"namespace": namespace, "source": entry["source_table"], "key_columns": entry["key_columns"],
            "active": tally.get("active", 0), "retired": tally.get("retired", 0),
            "high_water": entry["high_water"], "revision": entry["revision"]}


class Store:
    def __init__(self, control):
        self.control = control

    def image(self, identity):
        with self.control.connection() as db:
            result = wanted(db, "SELECT bytes FROM image WHERE digest=?", (checksum(identity),))["bytes"]
        if digest(result) != identity:
            raise DomainError("image_integrity", "控制库中的制品摘要不匹配。", status=409)
        return result

    def maybe_cartridge(self, identity):
        with self.control.connection() as db:
            row = db.execute("SELECT * FROM cartridge WHERE digest=?", (checksum(identity),)).fetchone()
        return None if row is None else record(row)

    def cartridge(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (checksum(identity),))

    def add_cartridge(self, identity, title, data, catalog):
        with self.control.connection(write=True) as db:
            put_image(db, identity, data)
            db.execute("INSERT OR IGNORE INTO cartridge(digest,title,catalog) VALUES (?,?,?)", (identity, title, encode(catalog)))
            return wanted(db, "SELECT * FROM cartridge WHERE digest=?", (identity,))

    def blueprint(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (identifier(identity),))

    def add_blueprint(self, plan, impact):
        with self.control.connection(write=True) as db:
            cur = db.execute("INSERT INTO blueprint(source,plan,impact) VALUES (?,?,?)", (plan["source"], encode(plan), encode(impact)))
            return wanted(db, "SELECT * FROM blueprint WHERE id=?", (cur.lastrowid,))

    def rehearsal(self, identity):
        with self.control.connection() as db:
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (identifier(identity),))

    def add_rehearsal(self, blueprint, receipt, data, upgrade=None):
        with self.control.connection(write=True) as db:
            candidate = receipt["candidate"]
            if data is not None:
                put_image(db, candidate, data)
            cur = db.execute("INSERT INTO rehearsal(blueprint,candidate,receipt) VALUES (?,?,?)",
                             (blueprint, candidate, encode(receipt)))
            rehearsal_id = cur.lastrowid
            for namespace, up in (upgrade or {}).items():
                if not (up["assigned"] or up["reactivated"] or up["retired"]):
                    continue
                changed = db.execute("UPDATE key_namespace SET high_water=?,revision=revision+1 "
                                     "WHERE name=? AND revision=?",
                                     (up["high_water"], namespace, up["revision"])).rowcount
                if not changed:
                    raise DomainError("registry_changed", "代理键登记已被其他演练升版，请重跑演练。", status=409)
                for canonical, surrogate in up["assigned"]:
                    db.execute("INSERT INTO key_mapping(namespace,natural_key,surrogate,state,assigned_rehearsal) "
                               "VALUES (?,?,?,'active',?)", (namespace, canonical, surrogate, rehearsal_id))
                for canonical, state in [(c, "active") for c in up["reactivated"]] + \
                                        [(c, "retired") for c in up["retired"]]:
                    previous = "retired" if state == "active" else "active"
                    changed = db.execute("UPDATE key_mapping SET state=? WHERE namespace=? AND natural_key=? AND state=?",
                                         (state, namespace, canonical, previous)).rowcount
                    if changed != 1:
                        raise DomainError("registry_changed", "代理键登记已被其他演练升版，请重跑演练。", status=409)
            return wanted(db, "SELECT * FROM rehearsal WHERE id=?", (rehearsal_id,))

    def bind_namespaces(self, bindings):
        with self.control.connection(write=True) as db:
            states = []
            for binding in bindings:
                namespace, source, key = binding["namespace"], binding["source"], encode(binding["key"])
                found = db.execute("SELECT * FROM key_namespace WHERE name=?", (namespace,)).fetchone()
                if found is None:
                    db.execute("INSERT INTO key_namespace(name,source_table,key_columns) VALUES (?,?,?)",
                               (namespace, source, key))
                elif found["source_table"] != source or found["key_columns"] != key:
                    raise DomainError("namespace_binding", "代理键命名空间已绑定到其他来源表或键列。", status=409,
                                      details={"namespace": namespace, "bound": found["source_table"]})
                states.append(namespace_state(db, namespace))
            return states

    def key_registry(self, namespaces):
        with self.control.connection() as db:
            registry = {}
            for namespace in namespaces:
                entry = wanted(db, "SELECT * FROM key_namespace WHERE name=?", (namespace,))
                mappings = {row["natural_key"]: [row["surrogate"], row["state"]] for row in db.execute(
                    "SELECT natural_key,surrogate,state FROM key_mapping WHERE namespace=?", (namespace,))}
                registry[namespace] = {"high_water": entry["high_water"], "revision": entry["revision"],
                                       "mappings": mappings}
            return registry

    def key_namespace_view(self, namespace):
        with self.control.connection() as db:
            state = namespace_state(db, namespace)
            rows = db.execute("SELECT surrogate,natural_key,state FROM key_mapping WHERE namespace=? "
                              "ORDER BY surrogate LIMIT ?", (namespace, MAX_LIST + 1)).fetchall()
            state["mappings"] = [{"surrogate": row["surrogate"], "key": decode_key(row["natural_key"]),
                                  "state": row["state"]} for row in rows[:MAX_LIST]]
            state["truncated"] = len(rows) > MAX_LIST
            return state

    def key_lineage(self, namespace, surrogate):
        with self.control.connection() as db:
            state = namespace_state(db, namespace)
            row = db.execute("SELECT * FROM key_mapping WHERE namespace=? AND surrogate=?",
                             (namespace, surrogate)).fetchone()
            if row is None:
                raise DomainError("not_found", "该命名空间不存在此目标编号。", status=404,
                                  details={"namespace": namespace})
            rehearsal = wanted(db, "SELECT * FROM rehearsal WHERE id=?", (row["assigned_rehearsal"],))
            blueprint = wanted(db, "SELECT * FROM blueprint WHERE id=?", (rehearsal["blueprint"],))
            return {**state, "surrogate": surrogate, "key": decode_key(row["natural_key"]), "state": row["state"],
                    "assigned": {"rehearsal": rehearsal["id"], "blueprint": blueprint["id"],
                                 "source": blueprint["source"], "candidate": rehearsal["candidate"],
                                 "at": rehearsal["created"]}}

    def overview(self):
        with self.control.connection() as db:
            return {
                "cartridges": [dict(r) for r in db.execute(
                    "SELECT digest,title,created,json_extract(catalog,'$.total_rows') AS total_rows "
                    "FROM cartridge ORDER BY rowid DESC LIMIT ?", (MAX_LIST,))],
                "blueprints": [dict(r) for r in db.execute(
                    "SELECT id,source,created,json_extract(plan,'$.title') AS title "
                    "FROM blueprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "rehearsals": [dict(r) for r in db.execute(
                    "SELECT id,blueprint,candidate,created,json_extract(receipt,'$.status') AS status "
                    "FROM rehearsal ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "imprints": [dict(r) for r in db.execute(
                    "SELECT id,rehearsal,checksum,created FROM imprint ORDER BY id DESC LIMIT ?", (MAX_LIST,))],
                "lanes": [dict(r) for r in db.execute("SELECT * FROM lane ORDER BY name LIMIT ?", (MAX_LIST,))],
            }
