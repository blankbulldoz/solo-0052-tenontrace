import hashlib

from .rows import read_rows
from .wire import decode_scalar, digest, encode, row_key, scalar


def row_hash(values):
    """Stable SHA-256 over one row's canonical scalar encoding."""
    return digest(row_key(values).encode())


def wire_row(values):
    """Encode native SQLite values into the portable [kind, value] wire form."""
    return [scalar(value) for value in values]


def native_row(wire_values):
    """Inverse of wire_row: rebuild native Python values for hashing."""
    return [decode_scalar(item) for item in wire_values]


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


def schema_digest(table):
    shape = {"name": table["name"], "columns": [{k: v for k, v in f.items() if k != "from"} for f in table["columns"]],
             "key": table["key"], "foreign": table["foreign"], "indexes": table["indexes"]}
    return digest(encode(shape).encode())
