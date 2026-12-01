"""Source-only declared-type affinity.

``PRAGMA table_xinfo`` reports the declared type text, not an affinity. SQLite
derives one of five affinities from that text when it stores values. That
derivation describes what an existing source already is; it is never a target
STRICT kind. Frozen plans make their own promise in :mod:`.kinds`.
"""

AFFINITIES = ("BLOB", "TEXT", "NUMERIC", "INTEGER", "REAL")
STRICT_CLASSES = ("INTEGER", "REAL", "TEXT", "BLOB", "ANY")


def affinity_of(declared, *, strict=False):
    """Return the source affinity implied by a declared type.

    A STRICT source column declared ``ANY`` accepts every storage class, so it
    keeps that name instead of falling through to the NUMERIC rule. Every other
    declaration follows the ordinary affinity derivation.
    """
    text = declared.strip().upper()
    if strict and text == "ANY":
        return "ANY"
    if "INT" in text:
        return "INTEGER"
    if any(token in text for token in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in text or not text:
        return "BLOB"
    if any(token in text for token in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"
