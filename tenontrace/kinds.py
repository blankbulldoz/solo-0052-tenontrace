"""Target-only STRICT type vocabulary.

A frozen plan promises one of these kinds for each target column. They are a
deliberate target contract, not a reading of a source declaration; a source
declared type is observed through :mod:`.affinity`.
"""

KINDS = {"INTEGER": int, "REAL": float, "TEXT": str, "BLOB": bytes, "ANY": object}
