"""Root-only rollback prototype on a fresh marked0030 database.

No migration31 is installed or committed. All observations are synthetic SQL
inputs; there is no physical decoder/AV execution or commit-ACK/race proof.
The fixture alone creates/drops its own marked database. New global scanner
role, DDL, grants, revision and scan facts all belong to one rolled-back tx.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import media_scan_0031_sql as sql
from messenger_platform_api._media_scan_previous import collect_0030 as collector
from messenger_platform_api.media_blob_crypto import EncryptedMediaBlob, open_blob
from messenger_platform_jobs.media_scan_types import ScanClaim, ScanClaimRequest, ScanDescriptor, ScanObservation
from test_media_process_storage import (
    DATA, DIGEST, _claim_owned, _commit_values, _evidence, _intent, _runtime,
    process_scratch as process_scratch,
)
from test_media_storage_quarantine import quarantine_scratch as quarantine_scratch

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
LOCKS = ("messenger_accounts", "media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges",
    "storage_cleanup_transitions", "media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions",
    "media_process_domain", "media_process_owners", "media_receive_ownership")
SCOPE = (("tenant", "uuid"), ("account", "uuid"), ("job", "uuid"))
AUTH = (*SCOPE, ("worker", "uuid"), ("lease", "uuid"), ("secret", "bytea"), ("generation", "bigint"))
REFERENCE = (*SCOPE, ("generation", "bigint"), ("observation", "uuid"), ("digest", "text"))
CALLS = {
    "media_scan_discover": (("tenant", "uuid"), ("account", "uuid"), ("purpose", "text"),
        ("after", "timestamptz"), ("after_job", "uuid"), ("maximum", "integer")),
    "media_scan_claim": (*SCOPE, ("worker", "uuid"), ("request", "uuid"), ("lease", "uuid"),
        ("secret", "bytea"), ("lookup", "boolean")),
    "media_scan_read_envelope": AUTH,
    "media_scan_find_observation": REFERENCE,
    "media_scan_capture": (*AUTH, ("observation", "uuid"), ("digest", "text"),
        ("structural", "jsonb"), ("antivirus", "jsonb")),
    "media_scan_finish": (*AUTH, ("finish", "uuid"), ("completion", "text")),
    "media_scan_project": REFERENCE,
}


def historical_policy():
    # Qualification reference only. Product preflight imports its local frozen
    # policy; the old public RO collector remains unchanged in scripts/.
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import backup_restore_check
        import media_process_0030_check
        return media_process_0030_check, backup_restore_check
    finally:
        sys.path.pop(0)


def require(condition, code):
    if not condition:
        raise AssertionError(code)




async def role(connection, name):
    require(name in ("postgres", "messenger_media_scanner", "messenger_runtime"), "prototype_role_literal")
    await connection.exec_driver_sql('SET LOCAL ROLE "' + name + '"')
    require(await connection.scalar(sa.text("SELECT current_user")) == name, "prototype_role_mismatch")


async def rpc(connection, name, **values):
    fields = CALLS[name]
    require(set(values) == {key for key, _ in fields}, "prototype_rpc_arguments")
    statement = "SELECT public." + name + "(" + ",".join(
        "CAST(:" + key + " AS " + kind + ")" for key, kind in fields) + ") AS result"
    result = await connection.scalar(sa.text(statement).columns(result=JSONB), values)
    await connection.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
    await connection.exec_driver_sql("SET CONSTRAINTS ALL DEFERRED")
    return result


async def deny(connection, operation, sqlstate):
    savepoint = await connection.begin_nested()
    caught = False
    try:
        await operation()
    except DBAPIError as error:
        require(getattr(error.orig, "sqlstate", None) == sqlstate, "prototype_negative_sqlstate")
        caught = True
    finally:
        await savepoint.rollback()
    require(caught, "prototype_expected_denial")


async def catalogue(fixture):
    previous, backup = historical_policy()
    async with fixture.admin.connect() as connection, connection.begin():
        await connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        await connection.exec_driver_sql("SET LOCAL statement_timeout='15s'")
        await connection.exec_driver_sql("SET LOCAL lock_timeout='5s'")
        driver = (await connection.get_raw_connection()).driver_connection
        actual = await previous.storage_protections(driver, ROLES)
        summary = previous.validate_storage_protections(actual, "postgres", ROLES,
            normalize_check=backup.canonical_check_definition)
        require(summary["schema_head"] == "0030" and summary["tables"] == 19
            and summary["functions"] == 59, "prototype_old_catalogue")
        return actual


async def run_prototype(fixture, tmp_path):
    previous, backup = historical_policy()
    require(sql.INTEGRATION_APPROVED is False and collector.INTEGRATION_APPROVED is False,
        "prototype_migration_must_remain_unintegrated")
    case, owner = fixture.cases[0], fixture.owners[0]
    objects = []
    for _ in range(2):
        intent = await _intent(fixture, case)
        held = await _claim_owned(fixture, owner, case, intent)
        values, binding, ring = _commit_values(case, intent, held)
        committed = await _runtime(fixture, owner, "media_process_bytes_commit", case=case, **values)
        require(committed["state"] == "quarantined", "prototype_true_encrypted_upload")
        objects.append((intent, binding, ring))
    baseline = await _evidence(fixture)
    require(len(baseline) == 98, "prototype_old_98_tables")
    before = await catalogue(fixture)
    await fixture.runtime.dispose()
    await fixture.admin.dispose()
    stage = "begin"
    try:
        async with fixture.admin.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.exec_driver_sql("SET LOCAL search_path=pg_catalog,public")
                await connection.exec_driver_sql("SET LOCAL statement_timeout='15s'")
                await connection.exec_driver_sql("SET LOCAL lock_timeout='5s'")
                require(await connection.scalar(sa.text("SELECT current_database()")) == fixture.database,
                    "prototype_owned_database")
                require(await connection.scalar(sa.text("SELECT shobj_description(oid,'pg_database') "
                    "FROM pg_database WHERE datname=current_database()")) == fixture.marker, "prototype_owned_marker")
                require(await connection.scalar(sa.text("SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname=current_database() AND pid<>pg_backend_pid()")) == 0, "prototype_other_backend")
                require(await connection.scalar(sa.text("SELECT count(*) FROM pg_roles "
                    "WHERE rolname='messenger_media_scanner'")) == 0, "prototype_scanner_role_preexists")
                for table in LOCKS:
                    await connection.exec_driver_sql("LOCK TABLE public." + table + " IN ACCESS EXCLUSIVE MODE")
                stage = "actual_sync_previous_preflight"

                def preflight(sync):
                    actual = collector.collect_previous_catalog(sync, ROLES,
                        administrator="postgres", expected_database=fixture.database)
                    require(actual == before, "prototype_sync_async_catalogue_differ")
                    # A real nested savepoint must preserve the top-level xid8.
                    def validate(actual, *args, **kwargs):
                        with sync.begin_nested():
                            require(sync.scalar(sa.text("SELECT pg_current_xact_id()::text")) is not None,
                                "prototype_savepoint_xid")
                        return previous.validate_storage_protections(actual, *args, **kwargs)
                    return collector.verify_previous_catalog(sync, ROLES, administrator="postgres",
                        expected_database=fixture.database, validate_catalog=validate,
                        normalize_check=backup.canonical_check_definition)

                preflight_summary = await connection.run_sync(preflight)
                packaged_summary = await connection.run_sync(lambda sync: collector.assert_previous_catalog(sync, ROLES,
                    administrator="postgres", expected_database=fixture.database))
                require(packaged_summary == preflight_summary, "prototype_packaged_frozen_validator_matches")
                stage = "install_rollback_ddl"
                await connection.exec_driver_sql(sql.ROLE_SQL)
                for statement in (*sql.SCHEMA_SQL, *sql.FUNCTION_SQL, *sql.TRIGGER_SQL,
                        *sql.REVISION_SECURITY_SQL, *sql.TABLE_SECURITY_SQL, *sql.FUNCTION_SECURITY_SQL):
                    await connection.exec_driver_sql(statement)
                require(len(sql.TABLES) == 5 and len(sql.FUNCTION_SQL) == 31 and len(sql.TRIGGER_SQL) == 10,
                    "prototype_ddl_inventory")
                require(await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0030",
                    "prototype_pre_revision_truth")
                await connection.exec_driver_sql("UPDATE public.alembic_version SET version_num='0031' WHERE version_num='0030'")
                require(await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0031",
                    "prototype_real_uncommitted_0031")
                jobs = list((await connection.execute(sa.text("SELECT id,upload_id FROM public.media_scan_jobs "
                    "WHERE tenant_id=:tenant AND account_id=:account ORDER BY created_at,id"),
                    {"tenant": case["tenant"], "account": case["account"]})).mappings())
                require(len(jobs) == 2, "prototype_two_jobs")
                stage = "narrow_scanner_authority"
                await role(connection, "messenger_media_scanner")
                await deny(connection, lambda: connection.exec_driver_sql("SELECT ciphertext FROM public.media_blobs"), "42501")
                await deny(connection, lambda: connection.exec_driver_sql("SELECT public.media_scan_now_us()"), "42501")
                discovery = {"tenant": case["tenant"], "account": case["account"], "purpose": "claim",
                    "after": None, "after_job": None, "maximum": 1}
                found = await rpc(connection, "media_scan_discover", **discovery)
                require(found["job_id"] == str(jobs[0]["id"]), "prototype_discover_order")
                requests = [ScanClaimRequest(case["tenant"], case["account"], UUID(str(job["id"])), uuid4(), uuid4(), uuid4())
                    for job in jobs]

                def claim_args(request):
                    return {"tenant": request.tenant_id, "account": request.account_id, "job": request.job_id,
                        "worker": request.worker_id, "request": request.request_id, "lease": request.lease_id,
                        "secret": request.lease_secret}

                request = requests[0]
                require(await rpc(connection, "media_scan_claim", **claim_args(request), lookup=True) is None,
                    "prototype_absent_lookup_must_not_acquire")
                stage = "claim_and_authenticated_envelope"
                receipt = await rpc(connection, "media_scan_claim", **claim_args(request), lookup=False)
                require(receipt["generation"] == 1 and receipt["admissible"] is True
                    and "secret_verifier" not in receipt, "prototype_first_claim")
                historical = await rpc(connection, "media_scan_claim", **claim_args(request), lookup=True)
                require(historical["request_id"] == str(request.request_id) and historical["admissible"] is False,
                    "prototype_lookup_has_no_serving_right")
                require(await rpc(connection, "media_scan_claim", **claim_args(requests[1]), lookup=False) is None,
                    "prototype_per_account_unsettled_one")
                auth = {key: value for key, value in claim_args(request).items() if key != "request"} | {"generation": 1}
                fields = CALLS["media_scan_read_envelope"]
                statement = "SELECT * FROM public.media_scan_read_envelope(" + ",".join(
                    "CAST(:" + key + " AS " + kind + ")" for key, kind in fields) + ")"
                envelope = (await connection.execute(sa.text(statement), auth)).mappings().one()
                intent, binding, ring = next(item for item in objects if item[0].upload == jobs[0]["upload_id"])
                encrypted = EncryptedMediaBlob(envelope["key_id"], bytes(envelope["payload_nonce"]),
                    bytes(envelope["ciphertext"]), bytes(envelope["wrapped_dek"]), bytes(envelope["wrap_nonce"]),
                    envelope["aad_version"], envelope["wrap_version"])
                require(open_blob(binding, encrypted, ring) == DATA, "prototype_envelope_authenticated")
                descriptor = ScanDescriptor(case["conversation"], intent.upload, intent.blob, 2, 1, len(DATA), DIGEST, "text/plain")
                claim = ScanClaim(request, descriptor, 1, receipt["claimed_at_us"], receipt["deadline_us"],
                    receipt["server_now_us"], receipt["quarantine_expires_us"])
                # Synthetic rejected verdict exercises the durable contract only.
                observation = ScanObservation(claim, uuid4(), "rejected", "txt_bidi_control")
                reference = {"tenant": case["tenant"], "account": case["account"], "job": request.job_id,
                    "generation": 1, "observation": observation.observation_id, "digest": observation.request_digest}
                stage = "capture_and_projection_replay"
                require(await rpc(connection, "media_scan_find_observation", **reference) is None,
                    "prototype_absent_observation")
                capture_values = auth | {"observation": observation.observation_id, "digest": observation.request_digest,
                    "structural": observation.structural_canonical_bytes().decode(),
                    "antivirus": observation.antivirus_canonical_bytes().decode()}
                stage = "capture_json_input_probe"
                require(type(json.loads(capture_values["structural"])) is dict
                    and type(json.loads(capture_values["antivirus"])) is dict, "prototype_valid_python_json_inputs")
                require(await connection.scalar(sa.text("SELECT jsonb_typeof(CAST(:structural AS jsonb))"), capture_values)
                    == "object", "prototype_structural_sql_json_input")
                require(await connection.scalar(sa.text("SELECT jsonb_typeof(CAST(:antivirus AS jsonb))"), capture_values)
                    == "object", "prototype_antivirus_sql_json_input")
                stage = "capture_digest_probe"
                await role(connection, "postgres")
                computed = await connection.scalar(sa.text("SELECT public.media_scan_request_digest("
                    "CAST(:job AS uuid),CAST(:generation AS bigint),CAST(:observation AS uuid),'capture',"
                    "CAST(:structural AS jsonb),CAST(:antivirus AS jsonb),NULL)"), capture_values)
                require(computed == observation.request_digest, "prototype_python_sql_digest_match")
                await role(connection, "messenger_media_scanner")
                stage = "first_capture"
                captured = await rpc(connection, "media_scan_capture", **capture_values)
                require(captured["replay"] is False and captured["reference"]["request_digest"] == observation.request_digest,
                    "prototype_capture_receipt")
                require((await rpc(connection, "media_scan_capture", **capture_values))["replay"] is True,
                    "prototype_capture_exact_replay")
                require((await rpc(connection, "media_scan_find_observation", **reference))["projection"] is None,
                    "prototype_projection_independent")
                stage = "first_project"
                projected = await rpc(connection, "media_scan_project", **reference)
                require(projected["disposition"] == "rejected_structure" and projected["replay"] is False,
                    "prototype_no_clean_promotion")
                stage = "replay_project"
                replayed = await rpc(connection, "media_scan_project", **reference)
                require(replayed == projected | {"replay": True}, "prototype_projection_exact_replay")
                require((await rpc(connection, "media_scan_find_observation", **reference))["projection"] == replayed,
                    "prototype_cold_metadata_lookup")
                require(await rpc(connection, "media_scan_finish", **auth, finish=uuid4(), completion="attempt_cancelled")
                    == {"already_settled": True}, "prototype_observation_cannot_be_replaced_by_cleanup")
                stage = "cleanup_only_replay"
                second = requests[1]
                second_claim = await rpc(connection, "media_scan_claim", **claim_args(second), lookup=False)
                require(second_claim["generation"] == 1, "prototype_settled_frees_logical_slot")
                second_auth = {key: value for key, value in claim_args(second).items() if key != "request"} | {"generation": 1}
                finish = {"finish": uuid4(), "completion": "attempt_cancelled"}
                finished = await rpc(connection, "media_scan_finish", **second_auth, **finish)
                require(finished["finished"] is True and finished["replay"] is False, "prototype_cleanup_receipt")
                require(await rpc(connection, "media_scan_finish", **second_auth, **finish) == finished | {"replay": True},
                    "prototype_cleanup_exact_replay")
                stage = "preserved_old_rows_and_canonical_cells"
                await role(connection, "postgres")
                from test_media_storage_quarantine import _fingerprints
                require(await _fingerprints(connection, [name for name in baseline if name != "alembic_version"])
                    == {name: value for name, value in baseline.items() if name != "alembic_version"},
                    "prototype_old_97_rows_unchanged")
                require(await connection.scalar(sa.text("SELECT count(*) FROM media_scan_jobs WHERE state<>'pending'")) == 0,
                    "prototype_old_job_stays_pending")
                require(await connection.scalar(sa.text("SELECT count(*) FROM media_uploads WHERE state<>'quarantined'")) == 0,
                    "prototype_upload_stays_quarantined")
                counts = {}
                for table, expected in zip(sql.TABLES, (2, 2, 2, 1, 1), strict=True):
                    counts[table] = await connection.scalar(sa.text("SELECT count(*) FROM public." + table))
                    require(counts[table] == expected, "prototype_new_source_counts")
                canonical_rows = []
                for table in sql.SOURCE_TABLES:
                    canonical_rows += list((await connection.execute(sa.text("SELECT envelope,canonical_bytes,"
                        "public.storage_canonical_json_v1(envelope) AS encoded FROM public." + table))).mappings())
                require(all(row["canonical_bytes"] == len(row["encoded"].encode()) <= 2048 for row in canonical_rows),
                    "prototype_canonical_cell_bound")
                result = {"profile": "rollback_only_sql_prototype", "actual_previous_preflight": preflight_summary,
                    "previous_sync_async_catalogues_equal": True, "actual_nested_savepoint_allowed": True,
                    "packaged_frozen_validator_matches_original": True,
                    "tables": counts, "functions_installed": 31, "triggers_installed": 10,
                    "old_97_data_tables_unchanged_during_sql": True, "narrow_role_denials": 2,
                    "true_encrypted_envelope_authenticated": True, "capture_projection_cleanup_replay": True,
                    "native_or_antivirus_run": False, "committed_0031_or_ack_qualified": False,
                    "migration_or_adapter_integrated": False}
            finally:
                await transaction.rollback()
    except Exception as error:
        sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
        safe_state = sqlstate if type(sqlstate) is str and re.fullmatch(r"[A-Z0-9]{5}", sqlstate) else "none"
        cause = getattr(getattr(error, "orig", None), "__cause__", None)
        message = getattr(cause, "message", "")
        category = re.search(r"invalid input syntax for type (boolean|bigint|integer|json|uuid|bytea)", message)
        context = getattr(cause, "context", "") or ""
        functions = [(name, int(line)) for name, line in re.findall(
            r"PL/pgSQL function (?:public\.)?([a-z_][a-z0-9_]*)\([^\n]*\) line ([0-9]+)", context)
            if name.startswith(("media_", "storage_"))]
        diagnostic = {"stage": stage, "error_type": type(error).__name__, "sqlstate": safe_state,
            "invalid_input_type": category[1] if category else None, "function_lines": functions,
            "json_detail_category": "object_key" if "Expected string or" in (getattr(cause, "detail", "") or "") else
                "invalid_token" if "Token " in (getattr(cause, "detail", "") or "") else "other",
            "has_pg_context": bool(context),
            "pg_context_operations": re.findall(r"line [0-9]+ at (IF|assignment|SQL statement|RETURN|PERFORM)", context),
            "pg_context_kind": "bind_parameter" if "portal parameter" in context else "plpgsql" if "PL/pgSQL function" in context else "other",
            "server_source_function": getattr(cause, "server_source_function", None)
                if re.fullmatch(r"[a-z_]{1,64}", getattr(cause, "server_source_function", "") or "") else None,
            "invalid_token_literal": next((literal for literal in ("capture", "finish", "replay", "sha256", "structural", "antivirus", "byte_length", "txt_bidi_control", "not_run", "av_gate_closed")
                if ('Token "' + literal + '"') in (getattr(cause, "detail", "") or "")), None)}
        (tmp_path / "prototype-failure.json").write_text(json.dumps(diagnostic, indent=2) + "\n", encoding="utf-8")
        raise AssertionError("prototype_failed_" + json.dumps(diagnostic)) from None
    require(await _evidence(fixture) == baseline, "prototype_all_98_rows_restored_after_rollback")
    require(await catalogue(fixture) == before, "prototype_all_31_catalogue_groups_restored")
    async with fixture.admin.connect() as connection:
        require(await connection.scalar(sa.text("SELECT count(*) FROM pg_roles WHERE rolname='messenger_media_scanner'")) == 0,
            "prototype_global_scanner_role_rolled_back")
        for table in sql.TABLES:
            require(await connection.scalar(sa.text("SELECT to_regclass(:name)"), {"name": "public." + table}) is None,
                "prototype_new_tables_rolled_back")
    result.update(all_98_rows_restored_after_rollback=True, all_31_catalogue_groups_restored=True,
        global_scanner_role_and_ddl_rolled_back=True)
    (tmp_path / "rollback-prototype.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


async def test_actual_0031_draft_sql_rollback_prototype(process_scratch, tmp_path):
    await run_prototype(process_scratch, tmp_path)
