import sqlite3

from .ddl import insert_sql
from .errors import DomainError
from .fingerprints import RowEvidence
from .projection import RECOVER_CAST, projected
from .rows import read_rows
from .wire import scalar


def trackers_for(table):
    names = [f["name"] for f in table["columns"]]
    keysets = [table["key"]] + [index["columns"] for index in table["indexes"] if index["unique"]]
    trackers = []
    for position, field in enumerate(table["columns"]):
        rule = field["from"]
        if rule.get("cast") != RECOVER_CAST:
            continue
        containing = [(keyset, [names.index(member) for member in keyset])
                      for keyset in keysets if field["name"] in keyset]
        trackers.append({"position": position, "name": field["name"], "column": rule["column"],
                         "keysets": containing, "seen": {}})
    return trackers


def copy_table(source, target, table, origin):
    columns = [f["name"] for f in origin["columns"]]
    keys = origin["primary_key"]
    key_positions = [columns.index(key) for key in keys]
    sql = insert_sql(table)
    evidence = RowEvidence()
    trackers = trackers_for(table)
    companion = []
    target_key = [next(i for i, f in enumerate(table["columns"]) if f["name"] == key) for key in table["key"]]
    for row in read_rows(source, table["source"], columns, keys):
        values = dict(zip(columns, row))
        try:
            product = []
            for field in table["columns"]:
                try:
                    product.append(projected(field, values, key=field["name"] in table["key"]))
                except DomainError as exc:
                    exc.details["column"] = field["name"]
                    raise
            for tracker in trackers:
                number = product[tracker["position"]]
                if number is None:
                    continue
                text = values[tracker["column"]]
                for keyset, positions in tracker["keysets"]:
                    signature = (tuple(keyset), tuple(product[p] for p in positions))
                    held = tracker["seen"].get(signature)
                    if held is None:
                        tracker["seen"][signature] = text
                    elif held != text:
                        raise DomainError("cast_collapse",
                                          "不同旧文本在目标键内折叠为同一整数，直接切换会错绑引用。",
                                          details={"column": tracker["name"], "integer": number,
                                                   "texts": sorted({held, text}),
                                                   "key": {member: scalar(product[p])
                                                           for member, p in zip(keyset, positions)}})
                if str(number) != text:
                    companion.append({"table": table["name"], "column": tracker["name"], "text": text,
                                      "integer": number, "key": [scalar(product[p]) for p in target_key]})
            target.execute(sql, product)
            evidence.add(product)
        except (DomainError, sqlite3.IntegrityError) as exc:
            if not isinstance(exc, DomainError):
                exc = DomainError("target_key", "目标主键或行约束冲突。", details={"sqlite": str(exc)})
            exc.details.update(target=table["name"], source=table["source"],
                               source_key=[scalar(row[i]) for i in key_positions])
            raise exc from None
    return evidence.result(), companion
