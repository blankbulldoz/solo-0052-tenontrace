"""运行时探测目标引擎对旧结构保证的承接能力。

工作台把旧库特性拆成两类：能在 STRICT 目标 DDL 里原样重建的（部分索引谓词、
生成列重算），以及当前引擎或计划子集无法表达的。探测结果用于把放弃的保证
写进演练凭证，并在封存前形成强制拦截。
"""
import sqlite3


class Capabilities:
    def __init__(self, *, partial_indexes=False, generated_columns=False, overrides=None):
        self.partial_indexes = partial_indexes
        self.generated_columns = generated_columns
        self.overrides = overrides or {}

    def supports(self, feature):
        return self.overrides.get(feature, getattr(self, feature))


def probe(overrides=None):
    """在临时 STRICT 表上实际执行 DDL，按真实引擎结果判定能力。"""
    findings = {"partial_indexes": False, "generated_columns": False}
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE probe_partial (id INTEGER PRIMARY KEY, code TEXT, state TEXT) "
                   "STRICT, WITHOUT ROWID")
        db.execute("CREATE UNIQUE INDEX probe_partial_uq ON probe_partial(code) WHERE state = 'probe'")
        db.executescript("INSERT INTO probe_partial VALUES (1, 'a', NULL), (2, 'a', 'probe')")
        try:
            db.execute("INSERT INTO probe_partial VALUES (3, 'a', 'probe')")
        except sqlite3.IntegrityError:
            findings["partial_indexes"] = True
        db.execute("CREATE TABLE probe_generated (id INTEGER PRIMARY KEY, qty INTEGER, "
                   "total INTEGER GENERATED ALWAYS AS (qty * 2) VIRTUAL) STRICT, WITHOUT ROWID")
        db.execute("INSERT INTO probe_generated(id, qty) VALUES (1, 3)")
        if db.execute("SELECT total FROM probe_generated WHERE id=1").fetchone() == (6,):
            db.execute("UPDATE probe_generated SET qty=5 WHERE id=1")
            if db.execute("SELECT total FROM probe_generated WHERE id=1").fetchone() == (10,):
                findings["generated_columns"] = True
    except sqlite3.DatabaseError:
        pass
    finally:
        db.close()
    return Capabilities(overrides=overrides, **findings)


def evaluate_index(index, target_columns):
    """判定一个源部分唯一索引能否在目标上原样重建。"""
    if not index["partial"]:
        return {"preserved": True, "waiver": None}
    predicate = index.get("predicate")
    if predicate is None:
        return {"preserved": False,
                "waiver": {"code": "partial_predicate_untranslatable", "index": index["name"],
                           "reason": "谓词超出工作台可移植子集，无法在目标 DDL 重放。"}}
    missing = [term["column"] for term in predicate["all"] if term["column"] not in target_columns]
    if missing:
        return {"preserved": False,
                "waiver": {"code": "partial_predicate_dropped_column", "index": index["name"],
                           "reason": "谓词引用的源列未投影到目标。", "columns": sorted(set(missing))}}
    return {"preserved": True, "waiver": None, "predicate": predicate}


def evaluate_generated(column):
    expression = column.get("generated", {}).get("expression")
    if not expression:
        return {"preserved": False,
                "waiver": {"code": "generated_expression_unavailable", "column": column["name"],
                           "reason": "无法从来源重建生成表达式，只能物化当前值。"}}
    return {"preserved": True, "waiver": None, "expression": expression,
            "mode": column["generated"]["mode"]}
