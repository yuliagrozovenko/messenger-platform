"""Pure restored0029 catalogue cutover literals; no SQL/restore qualification.

The base is the genuine approved legacy catalogue. Seven exact CHECK strings
come from root's independently reviewed schema-only restored capture. No ignored
artifact is read by these tests, no application SQL builds an expected catalogue,
and no approval flag or accepted digest is patched. Only the catalogue-row reader
is scripted; the real0030 migration validator checks all five complete groups.
"""
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest


ROOT = Path(__file__).resolve().parents[1]
_GROUPS = ("constraints", "columns", "indexes", "triggers", "policies")
_DIGESTS = frozenset({
    "79310628da81775349beda53700caa0319bc9554f6eb990c65522467103932bf",
    "4abba27614f108bbbf201428201cdd434a5c8c6eb0d9604b9b73b9438af77c2e",
    "69cbb89c13413b938f332d44fba24c8ac3fe19424e6623f992c4be886b7df3b6",
})
# Literal origin: root-approved schema-only full240 capture, both time zones;
# approval evidence SHA2562cdc95a9426ee2d1140e8992a75ff714941765167f759320f5c5dc48437882e3.
_RESTORED = {
    ("media_account_usage", "ck_media_account_usage"):
        "CHECK (((pending >= 0) AND (pending <= 20) AND ((measured_pending >= 0) AND (measured_pending <= 20))))",
    ("media_blobs", "ck_media_blob_identity"):
        "CHECK (((plaintext_bytes >= 1) AND (plaintext_bytes <= 2097152) AND (plaintext_sha256 ~ '^[0-9a-f]{64}$'::text) AND (declared_mime = ANY (ARRAY['image/png'::text, 'text/plain'::text])) AND (octet_length(payload_nonce) = 12) AND (octet_length(wrap_nonce) = 12) AND (key_id ~ '^[a-z0-9][a-z0-9_-]{0,31}$'::text) AND (aad_version = 1) AND (wrap_version > 0) AND isfinite(created_at)))",
    ("media_receive_controls", "ck_media_receive"):
        "CHECK (((generation >= 0) AND (generation <= 32) AND (state = ANY (ARRAY['idle'::text, 'held'::text, 'committed'::text])) AND (((generation = 0) AND (lease_id IS NULL) AND (state = 'idle'::text) AND (acquired_at IS NULL) AND (deadline IS NULL)) OR ((generation > 0) AND (lease_id IS NOT NULL) AND (acquired_at IS NOT NULL) AND (deadline IS NOT NULL) AND isfinite(acquired_at) AND isfinite(deadline) AND (deadline > acquired_at) AND (deadline <= (acquired_at + '00:00:15'::interval))))))",
    ("media_receive_sessions", "ck_media_receive_sessions"):
        "CHECK (((held >= 0) AND (held <= 2) AND ((measured_held >= 0) AND (measured_held <= 2))))",
    ("media_storage_admissions", "ck_media_admission"):
        "CHECK (((declared_bytes >= 1) AND (declared_bytes <= 2097152) AND (metadata_budget = 65536) AND ((admitted_xid >= (1)::numeric) AND (admitted_xid <= '18446744073709551615'::numeric)) AND isfinite(admitted_at) AND (cap_bytes >= 0) AND (occupied_before >= 0) AND ((((occupied_before)::numeric + (declared_bytes)::numeric) + (metadata_budget)::numeric) <= (cap_bytes)::numeric)))",
    ("media_tenant_usage", "ck_media_tenant_usage"):
        "CHECK (((objects >= 0) AND (objects <= 10000) AND ((pending >= 0) AND (pending <= 100)) AND ((jobs >= 0) AND (jobs <= 10000)) AND ((receives >= 0) AND (receives <= 100))))",
    ("media_uploads", "ck_media_upload_identity"):
        "CHECK (((declared_bytes >= 1) AND (declared_bytes <= 2097152) AND (plaintext_sha256 ~ '^[0-9a-f]{64}$'::text) AND (request_hash ~ '^[0-9a-f]{64}$'::text) AND (idempotency_key ~ '^[!-~]{1,64}$'::text) AND (declared_mime = ANY (ARRAY['image/png'::text, 'text/plain'::text])) AND ((octet_length(display_filename) >= 1) AND (octet_length(display_filename) <= 256)) AND (required_profile = 1) AND (octet_length((actor)::text) <= 2048) AND (jsonb_typeof(actor) = 'object'::text)))",
}


@pytest.fixture
def modules():
    names = ("_restored_cutover_legacy_" + uuid4().hex, "_restored_cutover_migration_" + uuid4().hex)
    loaded = []
    try:
        for name, path in zip(names, (ROOT / "scripts/media_storage_0029_catalog.py",
                ROOT / "apps/api/migrations/versions/0030_media_process_ownership.py"), strict=True):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            loaded.append(module)
            spec.loader.exec_module(module)
        assert loaded[0].PINS_APPROVED is True
        yield SimpleNamespace(legacy=loaded[0], migration=loaded[1])
    finally:
        for name in names:
            sys.modules.pop(name, None)


def _one(rows, key):
    row, = [item for item in rows if (item["relname"], item["conname"]) == key]
    return row


def _catalogue(modules, restored):
    groups = {name: deepcopy(modules.legacy.CATALOG_PINS[name]) for name in _GROUPS}
    if restored:
        for key, definition in _RESTORED.items():
            assert _one(groups["constraints"], key)["definition"] != definition
            _one(groups["constraints"], key)["definition"] = definition
    return groups


def _validate(modules, monkeypatch, groups):
    calls, connection = [], object()

    def script_rows(actual_connection, statement, **parameters):
        assert actual_connection is connection and parameters["tables"] and parameters["owner"] == "messenger_media_storage_owner"
        group = _GROUPS[len(calls)]
        assert ("pg_constraint" if group == "constraints" else "pg_attribute" if group == "columns"
            else "pg_indexes" if group == "indexes" else "pg_trigger" if group == "triggers" else "pg_policies") in statement
        calls.append(group)
        return deepcopy(groups[group])

    monkeypatch.setattr(modules.migration, "_rows", script_rows)
    modules.migration._validate_literal_catalog(connection)
    assert tuple(calls) == _GROUPS


@pytest.mark.parametrize("restored", [False, True], ids=["approved-original240", "approved-restored240"])
def test_pure_real_cutover_accepts_only_reviewed_complete_catalogues(modules, monkeypatch, restored):
    assert modules.migration._CONSTRAINT_DIGESTS == _DIGESTS
    _validate(modules, monkeypatch, _catalogue(modules, restored))


@pytest.mark.parametrize("key", _RESTORED, ids=[key[1] for key in _RESTORED])
def test_pure_each_restored_check_rejects_one_weakened_and_to_or(modules, monkeypatch, key):
    groups = _catalogue(modules, True)
    row = _one(groups["constraints"], key)
    weaker = row["definition"].replace(" AND ", " OR ", 1)
    assert weaker != row["definition"]
    row["definition"] = weaker
    with pytest.raises(RuntimeError, match="^media_process_previous_catalog_unsafe$"):
        _validate(modules, monkeypatch, groups)


@pytest.mark.parametrize("defect", ["missing", "duplicate", "constraint-flag", "foreign-key", "trigger", "index", "column", "policy", "hybrid"])
def test_pure_other_catalogue_evidence_and_partial_shape_hybrids_stay_fail_closed(modules, monkeypatch, defect):
    groups = _catalogue(modules, True)
    if defect == "missing":
        groups["constraints"].pop()
    elif defect == "duplicate":
        groups["constraints"].append(deepcopy(groups["constraints"][0]))
    elif defect == "constraint-flag":
        next(row for row in groups["constraints"] if row["kind"] == "c")["convalidated"] = False
    elif defect == "foreign-key":
        next(row for row in groups["constraints"] if row["kind"] == "f")["referenced_table"] = "synthetic_untrusted_reference"
    elif defect == "trigger":
        groups["triggers"][0]["enabled"] = "D"
    elif defect == "index":
        groups["indexes"][0]["indexdef"] += " WHERE false"
    elif defect == "column":
        next(row for row in groups["columns"] if row["attnotnull"] is True)["attnotnull"] = False
    elif defect == "policy":
        next(row for row in groups["policies"] if row["roles"] != ["public"])["roles"] = ["public"]
    else:
        key = next(iter(_RESTORED))
        _one(groups["constraints"], key)["definition"] = _one(modules.legacy.CATALOG_PINS["constraints"], key)["definition"]
    with pytest.raises(RuntimeError, match="^media_process_previous_catalog_unsafe$"):
        _validate(modules, monkeypatch, groups)
