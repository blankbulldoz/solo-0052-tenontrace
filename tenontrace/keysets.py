"""Ordered key semantics shared by source catalogs and frozen target plans.

Both sides describe a key as an ordered tuple of column names, but they build
it from different legal evidence and own different type vocabularies:

* a source key is read from ``PRAGMA table_xinfo`` primary-key positions and
  keeps the source's declared types, whose affinities live in :mod:`.affinity`;
* a target key is taken verbatim from the plan's explicit ``key``,
  ``indexes[].columns`` and ``foreign[].references`` lists, and its columns
  carry target-only STRICT kinds from :mod:`.kinds`.

This module shares only the ordered-name comparison. It deliberately does not
translate one side's type words into the other's.
"""
from .errors import require
from .shapes import unique_names


def source_key(columns, *, code="source_key", message="来源表需要显式主键。", **details):
    """Order source primary-key columns by the recorded pk_position."""
    positions = sorted((column["pk_position"], column["name"]) for column in columns if column["pk_position"])
    require(positions, code, message, **details)
    return [name for _, name in positions]


def target_key(values, low, high):
    """Keep a plan-declared key order; only names and duplicates are checked."""
    return unique_names(values, low, high)


def same_order(reference, keys):
    """Compare names in their declared order, never by sorted or reordered form."""
    return tuple(reference) in {tuple(key) for key in keys}


def aligned(local, remote, *, code="reference_arity", message="外键两侧列数不同。", **details):
    require(len(local) == len(remote), code, message, **details)


def present(key, columns, *, code="target_column", message="键定义引用不存在的目标列。", **details):
    require(set(key) <= set(columns), code, message, **details)
