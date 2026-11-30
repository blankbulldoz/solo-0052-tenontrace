"""应用事务契约：把同一版应用的源端、目标端语句对放到两个独立沙箱里逐条执行。

合同只描述“同一份应用在迁库前后应当看到什么”，不修改已登记的来源镜像，也不写入
候选库。每条语句对在结构相同的两个沙箱中执行，记录语句编号、事务阶段、影响行数、
归一化后的 SQLite 约束名以及查询结果，并逐点比较。差异始终归因到具体语句编号和
事务阶段（begin / statement / commit / rollback / 观察连接）。
"""
import re
import sqlite3
import tempfile
from pathlib import Path

from .bounds import CONTRACT_SQL, CONTRACT_STEPS
from .errors import require
from .imprints import view as imprint_view
from .names import label
from .shapes import array, object_fields
from .wire import digest, encode, scalar

STEP_KINDS = {"pair", "begin", "commit", "rollback", "pragma"}
COMPARE_MODES = {"exact", "semantic"}
# 合同只表达数据操作和只读查询；事务边界与延后开关由显式步骤驱动。
_STATEMENT_RE = re.compile(r"\s*(SELECT|INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)
_PRAGMA_RE = re.compile(r"\s*PRAGMA\s+defer_foreign_keys\s*=\s*(ON|OFF)\s*;?\s*$", re.IGNORECASE)
_READONLY_RE = re.compile(r"\s*SELECT\b", re.IGNORECASE)
# SQLite 约束主名 -> 跨小版本稳定的应用可见契约码。
_CONSTRAINT_CODES = {
    "SQLITE_CONSTRAINT_PRIMARYKEY": "constraint_primarykey",
    "SQLITE_CONSTRAINT_UNIQUE": "constraint_unique",
    "SQLITE_CONSTRAINT_FOREIGNKEY": "constraint_foreignkey",
    "SQLITE_CONSTRAINT_NOTNULL": "constraint_notnull",
    "SQLITE_CONSTRAINT_CHECK": "constraint_check",
    "SQLITE_CONSTRAINT": "constraint",
}


def normalize_error(exc):
    """把驱动异常归一化为可比较的契约错误，保留原始文本供人工核对。"""
    name = getattr(exc, "sqlite_errorname", None) or ""
    code = _CONSTRAINT_CODES.get(name)
    if code is None:
        text = str(exc).lower()
        if isinstance(exc, sqlite3.IntegrityError):
            if "foreign key" in text:
                code = "constraint_foreignkey"
            elif "unique" in text or "primary key" in text:
                code = "constraint_unique"
            elif "not null" in text:
                code = "constraint_notnull"
            elif "cannot store" in text or "datatype mismatch" in text:
                code = "constraint_strict_type"
            else:
                code = "constraint"
        else:
            code = (name.lower() or type(exc).__name__.lower())
    return {"code": code, "sqlite_errorname": name or None, "message": str(exc)}


def _sql_text(value):
    require(isinstance(value, str) and value.strip(), "contract_sql", "语句需要非空 SQL 文本。")
    require(len(value.encode()) <= 4096, "contract_sql_size", "单条合同语句超出大小上限。")
    return value


def _validate_statement(sql):
    require(_STATEMENT_RE.match(sql), "contract_statement",
            "语句对只接受 SELECT/INSERT/UPDATE/DELETE/REPLACE，事务与 PRAGMA 请用显式步骤。", sql=sql)
    return sql


def _params(value):
    require(isinstance(value, list), "contract_params", "参数必须是数组。")
    for item in value:
        scalar(item)
    require(len(value) <= 64, "contract_params", "单条语句参数数量超出上限。")
    return value


def validate_step(raw, index):
    """校验并归一化单条步骤，返回带稳定编号的步骤定义。"""
    object_fields(raw, ("kind",),
                  ("id", "name", "source", "target", "params", "observer", "note", "compare"))
    kind = raw["kind"]
    require(kind in STEP_KINDS, "contract_step", "未知的合同步骤类型。", kind=kind)
    step = {"seq": index, "id": label(raw.get("id", f"s{index:02d}")), "kind": kind,
            "name": raw.get("note") or raw.get("name") or "", "observer": bool(raw.get("observer", False))}
    if kind == "pair":
        object_fields(raw, ("kind", "source", "target"),
                      ("id", "name", "params", "observer", "note", "compare"))
        step["source"] = _validate_statement(_sql_text(raw["source"]))
        step["target"] = _validate_statement(_sql_text(raw["target"]))
        step["params"] = _params(raw.get("params", []))
        step["compare"] = raw.get("compare", "exact")
        require(step["compare"] in COMPARE_MODES, "contract_compare", "比较模式仅支持 exact 或 semantic。")
    elif kind == "pragma":
        object_fields(raw, ("kind", "source", "target"), ("id", "name", "observer", "note"))
        deferred = {}
        for side, text in (("source", raw["source"]), ("target", raw["target"])):
            match = _PRAGMA_RE.match(_sql_text(text))
            require(match is not None, "contract_pragma", "合同只接受 defer_foreign_keys 开关。", side=side)
            deferred[side] = match.group(1).upper() == "ON"
        step["source"] = raw["source"].strip()
        step["target"] = raw["target"].strip()
        step["defer"] = deferred
    else:
        object_fields(raw, ("kind",), ("id", "name", "source", "target", "params", "observer", "note"))
        require("source" not in raw and "target" not in raw, "contract_step",
                "事务边界步骤不接受内联 SQL。", id=step["id"])
    return step


def validate_contract(raw):
    object_fields(raw, ("source", "imprint", "title", "steps"), ("id",))
    steps = [validate_step(item, i + 1) for i, item in enumerate(array(raw["steps"], 1, CONTRACT_STEPS))]
    ids = [step["id"] for step in steps]
    require(len(set(ids)) == len(ids), "contract_step_id", "步骤编号必须唯一。")
    # 延后外键开关只能出现在显式事务内，避免把连接级状态泄漏到后续合同。
    # commit 在静态定义里无法预知成败：成功后可继续自动提交查询；失败时事务仍打开，
    # 需要随后一次 rollback 收尾。两种序列都显式允许，其余结构一律拒绝。
    depth = 0
    after_commit = False
    for step in steps:
        if step["kind"] == "begin":
            require(depth == 0, "contract_phase", "不支持嵌套事务。", id=step["id"])
            depth += 1
            after_commit = False
        elif step["kind"] == "commit":
            require(depth > 0, "contract_phase", "提交前没有打开的事务。", id=step["id"])
            depth -= 1
            after_commit = True
        elif step["kind"] == "rollback":
            require(depth > 0 or after_commit, "contract_phase", "回滚前没有打开的事务。", id=step["id"])
            depth = 0
            after_commit = False
        elif step["kind"] == "pragma":
            require(depth > 0, "contract_phase", "defer_foreign_keys 只能在显式事务内打开。", id=step["id"])
    require(depth == 0, "contract_phase", "合同结束时仍有未关闭的事务。")
    total_sql = sum(2 for step in steps if step["kind"] in {"pair", "pragma"})
    require(total_sql <= CONTRACT_SQL, "contract_budget", "合同语句数量超出预算。")
    return {"source": raw["source"], "imprint": raw["imprint"], "title": label(raw["title"]), "steps": steps}


class SideSandbox:
    """单侧沙箱：一个写连接加一个独立观察连接，共用同一份临时镜像文件。

    写连接承载应用事务；观察连接始终处于自动提交只读模式，用来证明未提交的
    中间态对其它连接不可见。两个连接隔离级别相同，差异只来自事务边界。
    """

    def __init__(self, image, label_name):
        self.label = label_name
        self.tmp = tempfile.NamedTemporaryFile(prefix=f"tenon-contract-{label_name}-", suffix=".sqlite", delete=False)
        self.tmp.close()
        self.path = Path(self.tmp.name)
        self.path.write_bytes(image)
        self.writer = sqlite3.connect(self.path, isolation_level=None)
        self.writer.execute("PRAGMA trusted_schema=OFF")
        self.writer.execute("PRAGMA foreign_keys=ON")
        self.observer = sqlite3.connect(self.path, isolation_level=None)
        self.observer.execute("PRAGMA foreign_keys=ON")
        self.observer.execute("PRAGMA query_only=ON")
        self.in_transaction = False
        self.deferred = False

    def close(self):
        self.observer.close()
        self.writer.close()
        self.path.unlink(missing_ok=True)

    def _phase(self, point):
        return ("transaction" if self.in_transaction else "autocommit") + ":" + point

    def run(self, step):
        record = {"seq": step["seq"], "id": step["id"], "kind": step["kind"], "phase": None,
                  "ok": None, "rowcount": None, "error": None, "rows": None, "columns": None,
                  "observer": None}
        kind = step["kind"]
        if kind == "begin":
            self.writer.execute("BEGIN")
            self.in_transaction, self.deferred = True, False
            record["ok"], record["phase"] = True, self._phase("begin")
            return record
        if kind == "commit":
            try:
                self.writer.execute("COMMIT")
                record["ok"], record["phase"] = True, self._phase("commit")
            except sqlite3.Error as exc:
                record["ok"], record["error"], record["phase"] = False, normalize_error(exc), self._phase("commit")
            self.in_transaction, self.deferred = False, False
            return record
        if kind == "rollback":
            self.writer.execute("ROLLBACK")
            self.in_transaction, self.deferred = False, False
            record["ok"], record["phase"] = True, self._phase("rollback")
            return record
        if kind == "pragma":
            on = step["defer"][self.label]
            self.writer.execute(f"PRAGMA defer_foreign_keys={'ON' if on else 'OFF'}")
            self.deferred = on
            record["ok"], record["phase"] = True, self._phase("pragma")
            return record
        # 数据语句对。
        sql = step[self.label]
        try:
            cursor = self.writer.execute(sql, step["params"])
            record["ok"], record["rowcount"] = True, cursor.rowcount
            if _READONLY_RE.match(sql):
                rows = [[scalar(value) for value in row] for row in cursor.fetchall()]
                record["rows"], record["columns"] = rows, [d[0] for d in cursor.description]
            record["phase"] = self._phase("statement")
        except sqlite3.Error as exc:
            record["ok"], record["error"], record["phase"] = False, normalize_error(exc), self._phase("statement")
        if step.get("observer") and _READONLY_RE.match(sql):
            # 观察连接不加入写事务，用来证明事务内中间态对其它连接不可见。
            observed = self.observer.execute(sql, step["params"]).fetchall()
            record["observer"] = [[scalar(value) for value in row] for row in observed]
        return record


def _exact_diffs(source_record, target_record):
    diffs = []
    if source_record["phase"] != target_record["phase"]:
        diffs.append({"kind": "phase", "source": source_record["phase"], "target": target_record["phase"]})
    if source_record["ok"] != target_record["ok"]:
        diffs.append({"kind": "outcome",
                      "source": {"ok": source_record["ok"], "error": source_record["error"]},
                      "target": {"ok": target_record["ok"], "error": target_record["error"]}})
    elif source_record["ok"] is False and source_record["error"] != target_record["error"]:
        diffs.append({"kind": "error", "source": source_record["error"], "target": target_record["error"]})
    if source_record["rowcount"] != target_record["rowcount"]:
        diffs.append({"kind": "rowcount", "source": source_record["rowcount"], "target": target_record["rowcount"]})
    if source_record["columns"] != target_record["columns"]:
        diffs.append({"kind": "result", "point": "columns",
                      "source": source_record["columns"], "target": target_record["columns"]})
    if source_record["rows"] != target_record["rows"]:
        diffs.append({"kind": "result", "point": "rows",
                      "source": source_record["rows"], "target": target_record["rows"]})
    if source_record.get("observer") != target_record.get("observer"):
        diffs.append({"kind": "observer", "source": source_record.get("observer"),
                      "target": target_record.get("observer")})
    return diffs


def _normalized_value(cell):
    """投影后整数文本与整数在应用层等价，按数值归一化；其余保持 [类型, 值] 形态。"""
    kind, value = cell
    if kind == "text" and isinstance(value, str) and re.fullmatch(r"0|-?[1-9][0-9]{0,18}", value):
        return ["integer", value]
    return cell


def _normalized_rows(rows):
    if rows is None:
        return None
    return [[_normalized_value(cell) for cell in row] for row in rows]


def _semantic_diffs(source_record, target_record):
    """语义比较：忽略预期改名/投影，只保留应用真正能观察到的行为差异。"""
    diffs = []
    if source_record["phase"] != target_record["phase"]:
        diffs.append({"kind": "phase", "source": source_record["phase"], "target": target_record["phase"]})
    if source_record["ok"] != target_record["ok"]:
        diffs.append({"kind": "outcome",
                      "source": {"ok": source_record["ok"], "error": source_record["error"]},
                      "target": {"ok": target_record["ok"], "error": target_record["error"]}})
    elif source_record["ok"] is False:
        # 同一约束主类即视为语义等价；表名/列名差异属于迁移改名，保留在原始差异里。
        if source_record["error"]["code"] != target_record["error"]["code"]:
            diffs.append({"kind": "error", "source": source_record["error"], "target": target_record["error"]})
    if source_record["rowcount"] != target_record["rowcount"]:
        diffs.append({"kind": "rowcount", "source": source_record["rowcount"], "target": target_record["rowcount"]})
    if _normalized_rows(source_record["rows"]) != _normalized_rows(target_record["rows"]):
        diffs.append({"kind": "result", "point": "rows",
                      "source": source_record["rows"], "target": target_record["rows"]})
    if _normalized_rows(source_record.get("observer")) != _normalized_rows(target_record.get("observer")):
        diffs.append({"kind": "observer", "source": source_record.get("observer"),
                      "target": target_record.get("observer")})
    return diffs


def _diff_pair(step, source_record, target_record):
    raw = _exact_diffs(source_record, target_record)
    if step.get("compare") == "semantic":
        effective = _semantic_diffs(source_record, target_record)
        # 语义已等价但物理形态仍有改名/投影差异时，记录为可解释差异，不算应用可见分歧。
        explained = [diff for diff in raw if diff not in effective]
        return effective, raw, explained
    return raw, raw, []


def _attribution(step, diffs):
    return {"seq": step["seq"], "id": step["id"], "kind": step["kind"],
            "transaction_phase": (step["kind"] if step["kind"] in {"begin", "commit", "rollback", "pragma"}
                                  else "statement"),
            "diff_kinds": sorted(diff["kind"] for diff in diffs)}


def resolve_target(store, reference):
    """目标端可以是封存编号，也可以是候选镜像的 SHA-256 摘要。"""
    from .records import checksum, identifier
    if isinstance(reference, int) or (isinstance(reference, str) and reference.isascii() and reference.isdecimal()):
        return imprint_view(store, identifier(int(reference)))["checksum"]
    return checksum(reference)


def run_contract(store, raw):
    """执行一份已校验合同，返回可持久化、可重跑的完整报告。"""
    contract = validate_contract(raw)
    target_digest = resolve_target(store, raw["imprint"])
    contract["imprint"] = target_digest
    source_image = store.image(contract["source"])
    target_image = store.image(target_digest)
    require(source_image != target_image, "contract_target", "目标端必须是迁移后的候选镜像，不能与来源相同。")
    source = SideSandbox(source_image, "source")
    target = SideSandbox(target_image, "target")
    step_reports, divergences = [], []
    try:
        for step in contract["steps"]:
            source_record = source.run(step)
            target_record = target.run(step)
            if step["kind"] == "pair":
                diffs, raw_diffs, explained = _diff_pair(step, source_record, target_record)
            else:
                diffs, raw_diffs, explained = [], [], []
            entry = {"seq": step["seq"], "id": step["id"], "kind": step["kind"], "name": step.get("name", ""),
                     "compare": step.get("compare", "exact"),
                     "source": source_record, "target": target_record, "divergent": bool(diffs),
                     "diffs": diffs, "raw_diffs": raw_diffs, "explained_diffs": explained}
            step_reports.append(entry)
            if diffs:
                divergences.append(_attribution(step, diffs))
    finally:
        source.close()
        target.close()
    report = {
        "format": 1,
        "title": contract["title"],
        "source": contract["source"],
        "imprint": contract["imprint"],
        "contract_sha256": None,
        "status": "equivalent" if not divergences else "divergent",
        "step_count": len(step_reports),
        "divergent_steps": divergences,
        "steps": step_reports,
    }
    report["contract_sha256"] = digest(encode(contract).encode())
    return contract, report
