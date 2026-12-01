"""Owned0029 checker regressions; source preparation is not executed evidence.

Catalog defects below mutate deepcopy(schema-only capture) in Python, never DDL,
ACLs or cluster roles. Two owned clones suffice: collect the catalog once for all
named catalog subcases, then independently seed a paid Inbox label and real AEAD
media commit for source/audit subcases. No ignored work artifact or environment
is read by this module. Only the inherited scratch fixture constructs connections.
Root alone executes the tests; all fixture data and encryption keys are synthetic.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
import sys
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from messenger_platform_api import inbox_collaboration_models as ic, models as m
from messenger_platform_api.media_blob_crypto import MediaBlobBinding, MediaKeyRing, open_blob, seal_blob
from test_billing_payment_migration import ROOT
from test_inbox_storage_authority_guards import _insert_receipt, _label_receipt, _pay_receipt
from test_media_storage_quarantine import (
    DATA, DIGEST, _call, _claim, _fingerprints, _intent, _transaction,
    quarantine_scratch as _quarantine_fixture,
)


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scripts_path = str(ROOT / "scripts")
sys.path.insert(0, scripts_path)
try:
    checker = _load(ROOT / "scripts/media_storage_0029_check.py", "media_storage_test_checker")
    backup = _load(ROOT / "scripts/backup_restore_check.py", "media_storage_test_backup")
finally:
    sys.path.remove(scripts_path)

quarantine_scratch = _quarantine_fixture
RESTRICTED_ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
_CATALOG_CASES = (
    ("new-body", "media_function_body"), ("old-body", "media_function_body"),
    ("old-default", "media_function_body"), ("new-security", "media_function_header"),
    ("old-volatility", "media_function_header"), ("search-path", "media_function_header"),
    ("argument-namespace", "media_function_header"), ("return-namespace", "media_function_header"),
    ("function-namespace", "media_function_header"), ("walker-output-type", "media_function_header"),
    ("old-unlogged", "media_relation_durability"), ("new-relation-kind", "media_relation_durability"),
    ("unforced-rls", "media_table_catalog"), ("wrong-table-owner", "media_table_owner"),
    ("broad-policy", "media_catalog_policies"), ("index-predicate", "media_catalog_indexes"),
    ("trigger-namespace", "media_catalog_triggers"), ("trigger-immediate", "media_catalog_triggers"),
    ("weakened-check", "media_catalog_constraints"), ("foreign-fk-schema", "media_catalog_constraints"),
    ("column-type", "media_catalog_columns"), ("owner-login", "media_owner_login"),
    ("role-member", "media_role_capability"), ("unexpected-ownership", "media_unexpected_owned_capability"),
    ("api-table-select", "media_table_privilege"), ("api-column-select", "media_column_privilege"),
    ("maintenance-private-execute", "media_function_privilege"), ("legacy-trigger-body", "media_legacy_trigger_capability"),
    ("function-grant-option", "media_function_acl"), ("column-grant-option", "media_column_acl"),
    ("default-acl", "media_unexpected_default_acl"), ("foreign-principal-acl", "media_principal_extra_acl"),
    ("revision-revoke", "media_revision_column_acl"), ("revision-table-select", "media_revision_table_acl"),
    ("revision-grant-option", "media_revision_column_acl"), ("revision-extra-column", "media_revision_columns"),
    ("revision-rls", "media_revision_table"), ("parameter-grant", "media_parameter_capability"),
)
_SOURCE_CASES = (
    ("allocation", "media_source_allocation"), ("measurement", "media_source_allocation"),
    ("matching-charge-drift", "media_source_allocation"), ("allocation-scope", "media_source_scope"),
    ("measurement-scope", "media_source_scope"), ("admission-size", "media_source_admission"),
    ("admission-cap", "media_source_admission"), ("receive-session", "media_source_receive_session"),
    ("receive-deadline", "media_source_receive_lease"), ("cipher-length", "media_source_cipher_length"),
    ("wrapped-length", "media_source_cipher_length"), ("blob-digest", "media_source_blob_binding"),
    ("scan-profile", "media_source_job"), ("canonical-bytes", "media_source_slot_canonical"),
    ("canonical-envelope", "media_source_slot_canonical"), ("slot-scope", "media_source_scope"),
    ("missing-slot", "media_source_slot_set"), ("duplicate-slot", "media_source_slot_duplicate"),
    ("actor-binding", "media_source_actor_binding"), ("cookie-control", "media_source_control_binding"),
    ("parent-control", "media_source_control_binding"), ("filename", "media_source_filename"),
)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _one(rows, **fields):
    matches = [row for row in rows if all(row.get(name) == value for name, value in fields.items())]
    assert len(matches) == 1, "synthetic_checker_target_not_unique"
    return matches[0]


def _validate(actual, administrator):
    return checker.validate_storage_protections(actual, administrator, RESTRICTED_ROLES,
        normalize_check=backup.canonical_check_definition)


def _mutate_catalog(actual, defect, administrator):
    if defect in {"new-body", "old-body"}:
        name = "media_actor_validate" if defect == "new-body" else "storage_canonical_json_v1"
        row = _one(actual["functions"], proname=name)
        original = row["source"]
        row["source"] = original+"\n-- Synthetic changed source pin\n"
        assert original in row["definition"]
        row["definition"] = row["definition"].replace(original, row["source"], 1)
    elif defect == "old-default":
        row = _one(actual["functions"], proname="inbox_storage_charge")
        assert "DEFAULT " in row["definition"]
        row["definition"] = row["definition"].replace("DEFAULT ", "DEFAULT 1 + ", 1)
    elif defect in {"new-security", "old-volatility", "search-path", "argument-namespace", "return-namespace", "function-namespace"}:
        name = "storage_canonical_json_v1" if defect == "old-volatility" else "media_actor_validate"
        row = _one(actual["functions"], proname=name)
        if defect == "new-security":
            row["prosecdef"] = False
        elif defect == "old-volatility":
            row["volatility"] = "v"
        elif defect == "search-path":
            row["proconfig"] = ["search_path=public, pg_catalog"]
        elif defect == "argument-namespace":
            row["argument_types"][0] = "synthetic.jsonb"
        elif defect == "return-namespace":
            row["return_type_identity"] = "synthetic.jsonb"
        else:
            row["function_schema"] = "synthetic"
    elif defect == "walker-output-type":
        _one(actual["functions"], proname="storage_json_walk_v1")["all_argument_types"][-1] = "synthetic.int4"
    elif defect in {"old-unlogged", "new-relation-kind"}:
        name = "inbox_storage_births" if defect == "old-unlogged" else "media_blobs"
        row = _one(actual["table_storage"], relname=name)
        row["persistence" if defect == "old-unlogged" else "kind"] = "u" if defect == "old-unlogged" else "v"
    elif defect in {"unforced-rls", "wrong-table-owner"}:
        row = _one(actual["tables"], relname="media_blobs")
        row["relforcerowsecurity" if defect == "unforced-rls" else "owner"] = False if defect == "unforced-rls" else "synthetic_owner"
    elif defect == "broad-policy":
        _one(actual["policies"], tablename="media_blobs", policyname="media_storage_owner")["roles"] = ["public"]
    elif defect == "index-predicate":
        row = next(row for row in actual["indexes"] if row["tablename"] == "media_uploads")
        row["indexdef"] += " WHERE false"
    elif defect == "trigger-namespace":
        actual["triggers"][0]["function_schema"] = "synthetic"
    elif defect == "trigger-immediate":
        next(row for row in actual["triggers"] if row["tgdeferrable"])["tgdeferrable"] = False
    elif defect == "weakened-check":
        next(row for row in actual["constraints"] if row["kind"] == "c" and row["relname"] == "media_uploads")["definition"] = "CHECK (true)"
    elif defect == "foreign-fk-schema":
        next(row for row in actual["constraints"] if row["kind"] == "f" and row["relname"] == "media_blobs")["referenced_schema"] = "synthetic"
    elif defect == "column-type":
        _one(actual["columns"], relname="media_blobs", attname="ciphertext")["datatype"] = "text"
    elif defect == "owner-login":
        _one(actual["role_state"], rolname=checker.OWNER)["rolcanlogin"] = True
    elif defect == "role-member":
        _one(actual["role_state"], rolname=checker.MAINTENANCE)["member_of_role"] = True
    elif defect == "unexpected-ownership":
        _one(actual["ownership_boundary"], role=checker.OWNER)["unexpected_owned_objects"] = 1
    elif defect == "api-table-select":
        _one(actual["privileges"], role=RESTRICTED_ROLES[0], table="media_blobs", privilege="SELECT")["allowed"] = True
    elif defect == "api-column-select":
        _one(actual["column_privileges"], role=RESTRICTED_ROLES[0], table="media_blobs", column="ciphertext", privilege="SELECT")["allowed"] = True
    elif defect == "maintenance-private-execute":
        _one(actual["function_privileges"], role=checker.MAINTENANCE, proname="media_actor_validate")["allowed"] = True
    elif defect == "legacy-trigger-body":
        _one(actual["principal_function_privileges"], role=checker.MAINTENANCE, schema="public", proname="billing_catalog_immutable")["source_sha256"] = "0"*64
    elif defect == "function-grant-option":
        _one(actual["function_acls"], proname="media_intent_create", grantee=RESTRICTED_ROLES[0])["is_grantable"] = True
    elif defect == "column-grant-option":
        _one(actual["column_acls"], relname="messenger_accounts", attname="id")["is_grantable"] = True
    elif defect == "default-acl":
        actual["default_acls"].append({"owner": checker.OWNER, "schema": "public", "object_type": "r",
            "grantee": RESTRICTED_ROLES[0], "privilege_type": "SELECT", "is_grantable": False})
    elif defect == "foreign-principal-acl":
        actual["principal_object_acls"].append({"kind": "table", "schema": "synthetic", "object": "unapproved",
            "column_name": "", "object_owner": administrator, "grantee": checker.OWNER, "grantor": administrator,
            "privilege_type": "SELECT", "is_grantable": False})
    elif defect in {"revision-revoke", "revision-table-select", "revision-grant-option", "revision-extra-column", "revision-rls"}:
        revision = actual["revision_protections"]
        if defect == "revision-revoke":
            revision["column_acls"] = []
        elif defect == "revision-table-select":
            revision["table_acls"].append({"grantee": RESTRICTED_ROLES[0], "grantor": administrator,
                "privilege_type": "SELECT", "is_grantable": False})
        elif defect == "revision-grant-option":
            revision["column_acls"][0]["is_grantable"] = True
        elif defect == "revision-extra-column":
            revision["columns"].append({"attname": "synthetic_extra"})
        else:
            revision["table"][0]["relrowsecurity"] = True
    elif defect == "parameter-grant":
        actual["parameter_acls"].append({"parameter_name": "session_replication_role", "grantee": "PUBLIC",
            "grantor": administrator, "privilege_type": "SET", "is_grantable": False})
    else:
        raise AssertionError("unknown_synthetic_catalog_defect")


async def test_actual_catalog_is_collected_once_then_python_only_mutations_fail_closed(quarantine_scratch):
    fixture = quarantine_scratch
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        administrator = await connection.scalar(sa.text("SELECT current_user"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        assert driver.is_in_transaction()
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert await driver.fetchval("SHOW transaction_read_only") == "on"
        before = await _fingerprints(connection)
        actual = await checker.storage_protections(driver, RESTRICTED_ROLES)
        assert actual is not None
        result = _validate(actual, administrator)
        assert result["schema_head"] == "0029" and result["functions"] == 43 and result["tables"] == 16
        original = _digest(actual)
        for defect, expected_code in _CATALOG_CASES:
            changed = deepcopy(actual)
            _mutate_catalog(changed, defect, administrator)
            assert _digest(changed) != original, defect
            with pytest.raises(checker.StorageValidationError) as error:
                _validate(changed, administrator)
            assert error.value.args == (expected_code,), defect
            assert _digest(actual) == original, defect
        assert await _fingerprints(connection) == before
        assert await driver.fetchval("SHOW transaction_read_only") == "on"


async def _seed_paid_inbox_label(fixture, case):
    async with _transaction(fixture.runtime, case["tenant"]) as session:
        account = (await session.execute(sa.select(m.accounts).where(m.accounts.c.id == case["account"])
            .with_for_update(key_share=True))).mappings().one()
        await session.execute(sa.select(m.memberships.c.id).where(m.memberships.c.id == UUID(case["actor"]["membership_id"]))
            .with_for_update(read=True))
        now = await session.scalar(sa.select(sa.func.clock_timestamp()))
        label = uuid4()
        actor = {"user_id": fixture.user, "id": UUID(case["actor"]["membership_id"]), "session": fixture.session}
        receipt = _label_receipt(case, actor, label, sequence=account["next_inbox_sequence"]+1, now=now,
            action="label_create", version=1, resource_metadata={"label_name": "Synthetic checker 私用", "color": "blue"})
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case["tenant"]})
        await session.execute(sa.text("SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,0,0,1)"), {"tenant": case["tenant"]})
        await session.execute(ic.labels.insert().values(id=label, tenant_id=case["tenant"], account_id=case["account"],
            name="Synthetic checker 私用", name_key="synthetic checker 私用", color="blue", creator_user_id=fixture.user,
            creator_membership_id=actor["id"], synthetic=True))
        await _insert_receipt(session, receipt)
        await _pay_receipt(session, receipt)


async def _seed_encrypted_commit(fixture, case):
    intent = await _intent(fixture, case)
    held = await _claim(fixture, case, intent)
    # Only new synthetic in-memory key material. No SQL scope spans encryption.
    ring = MediaKeyRing("synthetic_checker", {"synthetic_checker": b"C"*32})
    binding = MediaBlobBinding(case["tenant"], case["account"], case["conversation"], intent.upload,
        intent.blob, DIGEST, len(DATA), "text/plain")
    envelope = seal_blob(binding, DATA, ring)
    assert hashlib.sha256(open_blob(binding, envelope, ring)).hexdigest() == DIGEST
    result = await _call(fixture, case, "media_bytes_commit", upload=intent.upload, lease=held[0], generation=held[1],
        length=len(DATA), sha=DIGEST, ciphertext=envelope.ciphertext, payload_nonce=envelope.payload_nonce,
        wrapped_dek=envelope.wrapped_dek, wrap_nonce=envelope.wrap_nonce, key_id=envelope.key_id,
        aad_version=envelope.aad_version, wrap_version=envelope.wrap_version)
    assert result["state"] == "quarantined" and result["version"] == 2
    return intent


def _decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def _no_private_fields(value):
    if isinstance(value, dict):
        assert not set(value) & {"cookie_hash", "ticket_id", "ciphertext", "payload_nonce", "wrap_nonce", "wrapped_dek"}
        for item in value.values():
            _no_private_fields(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _no_private_fields(item)


def _mutate_source(row, slots, defect):
    if defect in {"allocation", "measurement", "matching-charge-drift"}:
        groups = ("allocation", "measurement") if defect == "matching-charge-drift" else (defect,)
        for group in groups:
            row[group]["payload_retained"] += 1
    elif defect in {"allocation-scope", "measurement-scope"}:
        row[defect.split("-", 1)[0]]["conversation_id"] = str(uuid4())
    elif defect == "admission-size":
        row["admission"]["declared_bytes"] += 1
    elif defect == "admission-cap":
        row["admission"]["cap_bytes"] = row["admission"]["occupied_before"]
    elif defect == "receive-session":
        row["receive"]["session_id"] = str(uuid4())
    elif defect == "receive-deadline":
        row["receive"]["deadline"] = row["receive"]["acquired_at"]
    elif defect == "cipher-length":
        row["blob"]["ciphertext_length"] += 1
    elif defect == "wrapped-length":
        row["blob"]["wrapped_dek_length"] -= 1
    elif defect == "blob-digest":
        row["blob"]["plaintext_sha256"] = ("0" if DIGEST[0] != "0" else "1")+DIGEST[1:]
    elif defect == "scan-profile":
        row["job"]["required_profile"] = 2
    elif defect == "canonical-bytes":
        slots[0]["canonical_bytes"] += 1
    elif defect == "canonical-envelope":
        _one(slots, slot=1)["envelope"]["data"]["filename"] = "Synthetic changed descriptor"
    elif defect == "slot-scope":
        slots[0]["tenant_id"] = str(uuid4())
    elif defect == "missing-slot":
        slots.pop()
    elif defect == "duplicate-slot":
        slots.append(deepcopy(slots[0]))
    elif defect == "actor-binding":
        row["canonical_actor"]["membership_id"] = str(uuid4())
    elif defect in {"cookie-control", "parent-control"}:
        row["actor_control_valid" if defect == "cookie-control" else "parents_valid"] = False
    elif defect == "filename":
        row["upload"]["display_filename"] = "synthetic/path.txt"
    else:
        raise AssertionError("unknown_synthetic_source_defect")


async def test_actual_paid_inbox_and_encrypted_media_audit_then_independent_safe_copy_defects(quarantine_scratch):
    fixture, case = quarantine_scratch, quarantine_scratch.cases[0]
    await _seed_paid_inbox_label(fixture, case)
    intent = await _seed_encrypted_commit(fixture, case)
    await _intent(fixture, fixture.cases[1])
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        before = await _fingerprints(connection)
        assert await driver.fetchval("SELECT count(*) FROM public.inbox_labels") == 1
        assert await driver.fetchval("SELECT count(*) FROM public.inbox_changes") == 1
        assert await driver.fetchval("SELECT sum(media_payload_reserved_bytes) FROM public.media_resource_usage") > 0
        assert await driver.fetchval("SELECT sum(media_payload_retained_bytes) FROM public.media_resource_usage") > 0
        await backup.verify_collaboration_resource_meter(driver)
        audited = await checker.verify_media_storage_resource_meter(driver, require_nonempty=True)
        assert audited == {"schema_head": "0029", "objects_checked": 2, "canonical_policy": 1}
        captured = [dict(row) for row in await driver.fetch(checker._SOURCE_PAGE, None, None)]
        assert len(captured) == 2
        selected = next(item for item in captured if _decoded(item["upload"])["id"] == str(intent.upload))
        row = {name: _decoded(value) if name in {"upload", "canonical_actor", "canonical_delete_actor", "admission",
            "allocation", "measurement", "receive", "blob", "job"} else value for name, value in selected.items()}
        assert row["upload"]["id"] == str(intent.upload)
        assert not {"actor", "delete_actor", "ticket_id"} & set(row["upload"])
        slots = [dict(item) for item in await driver.fetch("SELECT tenant_id::text,account_id::text,conversation_id::text,"
            "upload_id::text,slot,envelope,canonical_bytes FROM public.media_metadata_slots WHERE upload_id=$1 ORDER BY slot", intent.upload)]
        for item in slots:
            item["envelope"] = _decoded(item["envelope"])
        _no_private_fields((row, slots))
        retained = sum(len(json.dumps(item["envelope"], sort_keys=True, ensure_ascii=False,
            separators=(",", ":")).encode()) for item in slots)
        assert checker._verify_object(row, slots) == (0, len(DATA), 65536-retained, retained, 1, 0, 1, 0)
        original = _digest((row, slots))
        for defect, expected_code in _SOURCE_CASES:
            changed_row, changed_slots = deepcopy((row, slots))
            _mutate_source(changed_row, changed_slots, defect)
            assert _digest((changed_row, changed_slots)) != original, defect
            with pytest.raises(checker.StorageValidationError) as error:
                checker._verify_object(changed_row, changed_slots)
            assert error.value.args == (expected_code,), defect
            assert _digest((row, slots)) == original, defect
        assert await _fingerprints(connection) == before
        assert await driver.fetchval("SHOW transaction_isolation") == "repeatable read"
        assert await driver.fetchval("SHOW transaction_read_only") == "on"


class _InboxBindingAnswers:
    """Only error-channel/snapshot unit evidence, never actual receipt forgery."""

    def __init__(self, *, fail_at=None, active=True, isolation="repeatable read", read_only="on"):
        self.fail_at, self.active, self.isolation, self.read_only = fail_at, active, isolation, read_only
        self.checks = 0

    def is_in_transaction(self):
        return self.active

    async def fetchval(self, statement):
        if statement == "SHOW transaction_isolation":
            return self.isolation
        if statement == "SHOW transaction_read_only":
            return self.read_only
        if statement == "SELECT version_num FROM public.alembic_version":
            return "0029"
        assert statement.lstrip().startswith("SELECT EXISTS("), "unexpected_binding_check_query"
        assert self.checks < 3, "unbounded_binding_check_queries"
        result = self.checks == self.fail_at
        self.checks += 1
        return result


@pytest.mark.parametrize("fail_at,code", [(None, None), (0, "media_inbox_canonical_bytes"),
    (1, "media_inbox_receipt_binding"), (2, "media_inbox_cleanup_binding")],
    ids=["clean", "codec-evidence", "receipt-evidence", "cleanup-evidence"])
async def test_inbox_binding_query_evidence_uses_fixed_error_channels(fail_at, code):
    connection = _InboxBindingAnswers(fail_at=fail_at)
    if code is None:
        assert await checker.verify_inbox_storage_bindings_0029(connection) is None
        assert connection.checks == 3
    else:
        with pytest.raises(checker.StorageValidationError) as error:
            await checker.verify_inbox_storage_bindings_0029(connection)
        assert error.value.args == (code,)
        assert connection.checks == fail_at+1


@pytest.mark.parametrize("settings", [{"active": False}, {"isolation": "read committed"}, {"read_only": "off"}],
    ids=["outside-snapshot", "read-committed", "read-write"])
async def test_inbox_binding_audit_rejects_an_unstable_or_writable_snapshot_before_reading_sources(settings):
    connection = _InboxBindingAnswers(**settings)
    with pytest.raises(checker.StorageValidationError) as error:
        await checker.verify_inbox_storage_bindings_0029(connection)
    assert error.value.args == ("media_audit_snapshot_required",)
    assert connection.checks == 0
