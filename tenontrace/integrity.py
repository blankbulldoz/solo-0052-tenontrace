from .errors import DomainError, require


def integrity_check(db):
    errors = [row[0] for row in db.execute("PRAGMA integrity_check(10)") if row[0] != "ok"]
    require(not errors, "integrity", "SQLite 完整性检查失败。", findings=errors)


def foreign_key_check(db):
    cur = db.execute("PRAGMA foreign_key_check")
    errors = [{"table": t, "rowid": key, "parent": parent, "reference": ref}
              for t, key, parent, ref in cur.fetchmany(10)]
    if errors:
        raise DomainError("foreign_key", "实际行违反外键。", details={"findings": errors})


def verify_integrity(db):
    """Structural plus referential checks used when registering a source image."""
    integrity_check(db)
    foreign_key_check(db)
