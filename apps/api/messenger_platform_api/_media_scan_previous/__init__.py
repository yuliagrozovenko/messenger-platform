"""Locked0030 cutover preflight, packaged for a future additive migration.

No migration, database connection, role or schema mutation runs at import.
"""
from .collect_0030 import PreviousCatalogError, assert_previous_catalog

__all__ = ["PreviousCatalogError", "assert_previous_catalog"]
