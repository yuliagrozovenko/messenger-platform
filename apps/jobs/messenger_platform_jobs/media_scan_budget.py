"""Conservative prepaid scanner metadata arithmetic; no storage authority or I/O.

The old eight cells retain their original accounting. Scanner cells consume
capacity inside the still charged 64 KiB envelope, without another charge or a
release. Callers must separately reconstruct and validate the canonical source
records; this calculation does not validate their meaning or authorize a write.
"""
from dataclasses import dataclass


METADATA_BUDGET = 65536
CELL_BYTES = 2048
MAX_ATTEMPTS = 3
OLD_CELLS = frozenset({1, 2, 3, 4, 5, 21, 22, 23})
SCANNER_CELLS = frozenset(range(6, 18))
DISABLED_CELLS = frozenset({18, 19, 20, *range(24, 33)})
_KINDS = {"claim": 6, "structural": 9, "antivirus": 12, "projection": 15}
_INVALID = "media_scan_budget_invalid"


def scanner_cell(kind: str, attempt: int) -> int:
    """One fixed virtual cell per kind and attempt; no append allocation."""
    if (type(kind) is not str or kind not in _KINDS
            or type(attempt) is not int or not 1 <= attempt <= MAX_ATTEMPTS):
        raise ValueError(_INVALID)
    return _KINDS[kind] + attempt - 1


def _sizes(rows, allowed):
    # Bound the container before iteration; generators and coercions are not a
    # trusted source of bounded cardinality. Zero means an absent cell, not a row.
    if type(rows) is not tuple or len(rows) > len(allowed):
        raise ValueError(_INVALID)
    seen = set()
    total = 0
    for row in rows:
        if type(row) is not tuple or len(row) != 2:
            raise ValueError(_INVALID)
        cell, amount = row
        if (type(cell) is not int or cell not in allowed or cell in seen
                or type(amount) is not int or not 1 <= amount <= CELL_BYTES):
            raise ValueError(_INVALID)
        seen.add(cell)
        total += amount
    return total, len(seen)


@dataclass(frozen=True, slots=True)
class PrepaidScannerBudget:
    old_materialized_bytes: int
    old_reserved_bytes: int
    scanner_materialized_bytes: int
    future_canonical_ceiling_bytes: int
    unassigned_bytes: int
    charged_bytes: int = METADATA_BUDGET


def measure_prepaid_metadata(old_cells: tuple, scanner_cells: tuple, *,
                             charged_retained: int, charged_reserved: int) -> PrepaidScannerBudget:
    """Verify the old charge covers present and every remaining fixed cell.

    Future capacity includes every absent old cell, including terminal/delete/
    purge facts, and every absent scanner cell. Materialized cells are immutable
    and cannot grow. Canonical validation of this premise belongs to authority
    and the independent source audit. No terminal state lowers this calculation.
    """
    old_bytes, old_count = _sizes(old_cells, OLD_CELLS)
    scanner_bytes, scanner_count = _sizes(scanner_cells, SCANNER_CELLS)
    if (type(charged_retained) is not int or type(charged_reserved) is not int
            or charged_retained != old_bytes or charged_reserved != METADATA_BUDGET - old_bytes):
        raise ValueError(_INVALID)
    future = (len(OLD_CELLS) - old_count + len(SCANNER_CELLS) - scanner_count) * CELL_BYTES
    unassigned = len(DISABLED_CELLS) * CELL_BYTES
    if scanner_bytes + future + unassigned > charged_reserved:
        raise ValueError(_INVALID)
    return PrepaidScannerBudget(old_bytes, charged_reserved, scanner_bytes, future, unassigned)
