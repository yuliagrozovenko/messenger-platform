"""Pure prepaid-capacity bounds; no database, credentials, decoder or network."""
from dataclasses import FrozenInstanceError
import itertools

import pytest

from messenger_platform_jobs.media_scan_budget import (
    CELL_BYTES, DISABLED_CELLS, METADATA_BUDGET, OLD_CELLS, SCANNER_CELLS,
    measure_prepaid_metadata, scanner_cell,
)


def measure(old=(), scanner=(), **overrides):
    try:
        retained = sum(row[1] for row in old) if type(old) is tuple else 0
    except (IndexError, TypeError):
        retained = 0
    charged = {"charged_retained": retained, "charged_reserved": METADATA_BUDGET - retained}
    return measure_prepaid_metadata(old, scanner, **(charged | overrides))


def test_all_32_cells_partition_without_reinterpreting_old_slots():
    assert OLD_CELLS == {1, 2, 3, 4, 5, 21, 22, 23}
    assert len(OLD_CELLS) == 8 and len(SCANNER_CELLS) == 12 and len(DISABLED_CELLS) == 12
    assert OLD_CELLS | SCANNER_CELLS | DISABLED_CELLS == set(range(1, 33))
    assert not OLD_CELLS & SCANNER_CELLS and not OLD_CELLS & DISABLED_CELLS
    assert not SCANNER_CELLS & DISABLED_CELLS


@pytest.mark.parametrize("kind,attempt,expected", [
    (kind, attempt, start + attempt - 1)
    for kind, start in (("claim", 6), ("structural", 9), ("antivirus", 12), ("projection", 15))
    for attempt in (1, 2, 3)
])
def test_exact_finite_virtual_cell(kind, attempt, expected):
    assert scanner_cell(kind, attempt) == expected


@pytest.mark.parametrize("kind,attempt", [("claim", 0), ("claim", 4), ("claim", True),
    ("claim", 1.0), ("claim", "1"), ("ready", 1), ("", 1), (None, 1)])
def test_no_extra_attempt_or_record_kind(kind, attempt):
    with pytest.raises(ValueError, match="^media_scan_budget_invalid$"):
        scanner_cell(kind, attempt)


def test_every_partial_materialization_is_covered_without_early_release():
    # Every old subset and each scanner prefix, with full-size cells, exercises
    # terminal/delete/purge headroom as well as fully exhausted scanner capacity.
    old_order = sorted(OLD_CELLS)
    scanner_order = sorted(SCANNER_CELLS)
    for mask, scanner_count in itertools.product(range(1 << 8), range(13)):
        old = tuple((cell, CELL_BYTES) for index, cell in enumerate(old_order) if mask & (1 << index))
        scanner = tuple((cell, CELL_BYTES) for cell in scanner_order[:scanner_count])
        result = measure(old, scanner)
        assert result.charged_bytes == 65536
        assert result.old_materialized_bytes + result.old_reserved_bytes == 65536
        assert result.unassigned_bytes == 24576
        assert (result.scanner_materialized_bytes + result.future_canonical_ceiling_bytes
                + result.unassigned_bytes == result.old_reserved_bytes)


def test_partial_immutable_cells_leave_extra_capacity_and_never_release_it():
    result = measure(((1, 11), (21, 37)), ((6, 97), (9, 109)))
    assert result.old_materialized_bytes == 48
    assert result.old_reserved_bytes == 65488
    assert result.scanner_materialized_bytes == 206
    assert result.future_canonical_ceiling_bytes == 16 * 2048
    assert result.charged_bytes == 65536
    assert (result.scanner_materialized_bytes + result.future_canonical_ceiling_bytes
            + result.unassigned_bytes < result.old_reserved_bytes)
    with pytest.raises(FrozenInstanceError):
        result.charged_bytes = 0


@pytest.mark.parametrize("old,scanner", [
    ([], ()), ((), []), (([1, 10],), ()), (((1,),), ()),
    (((True, 1),), ()), (((1, True),), ()), (((1, 0),), ()), (((1, -1),), ()),
    (((1, 2049),), ()), (((1, 1.0),), ()), (((1, "1"),), ()),
    (((1, 1), (1, 2)), ()), (((6, 1),), ()), ((), ((1, 1),)),
    ((), ((18, 1),)), ((), ((24, 1),)), ((), ((6, 0),)), ((), ((6, 2049),)),
    ((), ((6, 1), (6, 2))), (tuple((1, 1) for _ in range(9)), ()),
    ((), tuple((6, 1) for _ in range(13))),
])
def test_invalid_or_unbounded_source_cells_are_rejected(old, scanner):
    with pytest.raises(ValueError, match="^media_scan_budget_invalid$"):
        measure(old, scanner)


@pytest.mark.parametrize("overrides", [
    {"charged_retained": True}, {"charged_reserved": 65536.0},
    {"charged_retained": 1}, {"charged_reserved": 65535},
    {"charged_reserved": 65537}, {"charged_reserved": -1},
])
def test_charge_must_match_the_original_unchanged_ledger(overrides):
    with pytest.raises(ValueError, match="^media_scan_budget_invalid$"):
        measure(**overrides)
