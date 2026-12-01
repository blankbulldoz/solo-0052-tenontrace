import hashlib

from .rows import read_rows
from .wire import digest, encode, row_key


class RowEvidence:
    def __init__(self, entries=()):
        self.entries = list(entries)

    @classmethod
    def from_rows(cls, rows):
        evidence = cls()
        for values in rows:
            evidence.add(values)
        return evidence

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


def schema_digest(table):
    shape = {"name": table["name"], "columns": [{k: v for k, v in f.items() if k != "from"} for f in table["columns"]],
             "key": table["key"], "foreign": table["foreign"], "indexes": table["indexes"]}
    return digest(encode(shape).encode())
