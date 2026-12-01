import hashlib

from .rows import read_rows
from .wire import digest, encode, row_key, scalar


class RowEvidence:
    """写入侧证据：逐行内容指纹与冻结的来源身份。"""

    def __init__(self):
        self.entries = []
        self.lineage = []

    def record(self, values, key_values, origins, body_values):
        self.entries.append(hashlib.sha256(row_key(values).encode()).digest())
        self.lineage.append({
            "target_key": [scalar(v) for v in key_values],
            "origins": origins,
            "content_sha256": row_digest(values),
            "body_sha256": row_digest(body_values),
            "values": [scalar(v) for v in values],
        })

    def result(self):
        combined = hashlib.sha256()
        for value in sorted(self.entries):
            combined.update(value)
        return {"rows": len(self.entries), "content_sha256": combined.hexdigest(),
                "lineage": self.lineage}


def row_digest(values):
    return hashlib.sha256(row_key(values).encode()).hexdigest()


def readback(db, table):
    """重读候选：按目标主键逐行核对实际内容，身份证据由写入侧冻结。"""
    columns = [f["name"] for f in table["columns"]]
    key_positions = [columns.index(key) for key in table["key"]]
    entries = {}
    digests = []
    for row in read_rows(db, table["name"], columns, table["key"]):
        product = list(row)
        key = encode([scalar(product[i]) for i in key_positions])
        entries[key] = row_digest(product)
        digests.append(hashlib.sha256(row_key(product).encode()).digest())
    combined = hashlib.sha256()
    for value in sorted(digests):
        combined.update(value)
    return {"rows": len(entries), "content_sha256": combined.hexdigest(), "entries": entries}


def verify_readback(expected, actual, table):
    from .errors import require
    require(actual["rows"] == expected["rows"] and actual["content_sha256"] == expected["content_sha256"],
            "readback", "重读数据与预期投影不符。", table=table["name"])
    frozen = {encode(item["target_key"]): item["content_sha256"] for item in expected["lineage"]}
    require(frozen == actual["entries"], "readback", "候选实际行与冻结的逐行证据不符。", table=table["name"])


def schema_digest(table):
    shape = {"name": table["name"], "columns": [{k: v for k, v in f.items() if k != "from"} for f in table["columns"]],
             "key": table["key"], "foreign": table["foreign"], "indexes": table["indexes"],
             "merge": table.get("merge")}
    return digest(encode(shape).encode())
