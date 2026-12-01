import hashlib

from .rows import read_rows
from .wire import digest, encode, row_key


class RowEvidence:
    def __init__(self):
        self.entries = []

    def add(self, values):
        self.entries.append(hashlib.sha256(row_key(values).encode()).digest())

    def result(self):
        combined = hashlib.sha256()
        for value in sorted(self.entries):
            combined.update(value)
        return {"rows": len(self.entries), "content_sha256": combined.hexdigest()}


def readback(db, table):
    columns = [f["name"] for f in table["columns"]]
    evidence = RowEvidence()
    for row in read_rows(db, table["name"], columns, table["key"]):
        evidence.add(row)
    return evidence.result()


def key_digest(db, table):
    """Digest the ordered key values so key content can be compared across runs."""
    keys = table["key"]
    evidence = RowEvidence()
    for row in read_rows(db, table["name"], keys, keys):
        evidence.add(row)
    return digest(encode({"columns": keys, **evidence.result()}).encode())


def schema_digest(table):
    shape = {"name": table["name"], "columns": [{k: v for k, v in f.items() if k != "from"} for f in table["columns"]],
             "key": table["key"], "foreign": table["foreign"], "indexes": table["indexes"]}
    return digest(encode(shape).encode())
