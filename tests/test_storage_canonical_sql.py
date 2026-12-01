"""Real PostgreSQL codec checks preserve installed functions and historical schemas."""
import json
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from messenger_platform_api.db import make_engine
from messenger_platform_api.inbox_collaboration_core import canonical_metadata
from messenger_platform_api.storage_canonical_sql import (
    CANONICAL_MAX_ARRAY_ITEMS, CANONICAL_MAX_BYTES, CANONICAL_MAX_DEPTH, CANONICAL_MAX_FLAT_INPUT_BYTES,
    CANONICAL_MAX_NODES, CANONICAL_MAX_OBJECT_KEYS, STORAGE_CANONICAL_DDL,
    STORAGE_CANONICAL_SIGNATURES,
)
from test_identity import identity_case as _identity_fixture
from test_inbox_control import control_case as _control_fixture
from test_postgres import db_case as _database_fixture

identity_case = _identity_fixture
control_case = _control_fixture
db_case = _database_fixture


@pytest.fixture
async def canonical_connection():
    url = os.getenv("TEST_DATABASE_ADMIN_URL")
    if not url:
        pytest.skip("Real PostgreSQL TEST_DATABASE_ADMIN_URL required; no substitute encoder")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.fail("Canonical SQL tests refuse non-PostgreSQL substitutes")
    engine = make_engine(url)
    try:
        async with engine.connect() as connection:
            async def snapshot():
                result = []
                for signature in STORAGE_CANONICAL_SIGNATURES:
                    row = (await connection.execute(text("""SELECT pg_get_functiondef(p.oid) AS definition,
                        p.proacl::text AS grants, pg_get_userbyid(p.proowner) AS owner
                        FROM pg_proc p WHERE p.oid=to_regprocedure(:signature)"""),
                        {"signature": signature})).mappings().first()
                    result.append(dict(row) if row else None)
                return result

            original = await snapshot()
            await connection.rollback()
            assert all(row is None for row in original) or all(row is not None for row in original), \
                "Canonical SQL installation must contain all four functions or none"
            transaction = await connection.begin()
            try:
                if original[0] is None:
                    for statement in STORAGE_CANONICAL_DDL:
                        await connection.execute(text(statement))
                yield connection
            finally:
                await transaction.rollback()
            assert await snapshot() == original
    finally:
        await engine.dispose()


async def encode(connection, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    result = await connection.scalar(text("SELECT public.storage_canonical_json_v1(CAST(:value AS jsonb))"), {"value": raw})
    return result.encode("utf-8")


async def reject(connection, statement, values, code):
    with pytest.raises(DBAPIError) as error:
        async with connection.begin_nested():
            await connection.execute(text(statement), values)
    assert error.value.orig.sqlstate == "23514"
    assert code in str(error.value.orig)
    assert "PRIVATE_INPUT_SENTINEL" not in str(error.value.orig)


def nested(depth):
    result = 0
    for _ in range(depth):
        result = [result]
    return result


def nodes(last_items):
    # Root+four arrays+leaves. Object keys also consume nodes in the SQL policy.
    return [[0] * 1024, [0] * 1024, [0] * 1024, [0] * last_items]


def test_draft_is_explicit_pure_ddl_without_runtime_authority_or_install():
    assert (CANONICAL_MAX_DEPTH, CANONICAL_MAX_NODES, CANONICAL_MAX_OBJECT_KEYS,
            CANONICAL_MAX_ARRAY_ITEMS, CANONICAL_MAX_BYTES, CANONICAL_MAX_FLAT_INPUT_BYTES) == (64, 4096, 256, 1024, 32768, 262144)
    assert len(STORAGE_CANONICAL_SIGNATURES) == 4 and len(STORAGE_CANONICAL_DDL) == 8
    for statement in STORAGE_CANONICAL_DDL[:4]:
        assert "CREATE FUNCTION public." in statement
        assert "SECURITY INVOKER" in statement and "SET search_path = pg_catalog" in statement
        assert "SECURITY DEFINER" not in statement and "EXECUTE " not in statement
        assert "current_setting(" not in statement and "set_config(" not in statement
    assert all("REVOKE ALL ON FUNCTION public." in statement and statement.endswith(" FROM PUBLIC")
               for statement in STORAGE_CANONICAL_DDL[4:])


GOLDEN = [
    ("null", None), ("bool-true", True), ("bool-false", False), ("zero", 0),
    ("int-min", -(2**63)), ("int-max", 2**63 - 1), ("empty-string", ""),
    ("quotes-solidus", 'quote" / slash\\'),
    ("controls", "".join(chr(point) for point in range(1, 32))),
    ("unicode", "Русский / English 🌟 👩‍💻 \u007f\u0085\u2028\u2029"),
    ("normalization-preserved", {"é": "e\u0301", "e\u0301": "é"}),
    ("key-byte-order", {"zz": 1, "a": 2, "aaa": 3, "Z": 4, "я": 5, "🌟": 6, "\u0085": 7, "é": 8}),
    ("containers", {"empty-object": {}, "empty-array": [], "nested": [None, True, False, {"b": 2, "a": [1, 0, -1]}]}),
]


@pytest.mark.parametrize("name,value", GOLDEN, ids=[row[0] for row in GOLDEN])
async def test_real_sql_golden_matches_existing_python_encoder(canonical_connection, name, value):
    assert await encode(canonical_connection, value) == canonical_metadata(value), name


ACCEPT_BOUNDS = [
    ("depth64", nested(64)), ("nodes4096", nodes(1019)),
    ("keys256", {str(index): index for index in range(256)}), ("array1024", [None] * 1024),
    ("ascii32768", "a" * 32766), ("controls32768", "\x01" * 5461),
    ("utf8-32768", "я" * 16383), ("nonbmp-32768", "🌟" * 8191 + "aa"),
]


@pytest.mark.parametrize("name,value", ACCEPT_BOUNDS, ids=[row[0] for row in ACCEPT_BOUNDS])
async def test_real_sql_accepts_exact_boundaries(canonical_connection, name, value):
    result = await encode(canonical_connection, value)
    assert result == canonical_metadata(value), name
    assert len(result) <= CANONICAL_MAX_BYTES


REJECT_BOUNDS = [
    ("depth65", nested(65), "depth_bound"), ("nodes4097", nodes(1020), "node_bound"),
    ("keys257", {str(index): index for index in range(257)}, "object_bound"),
    ("array1025", [None] * 1025, "array_bound"), ("ascii32769", "a" * 32767, "byte_bound"),
    ("escaped-control-over", "\x01" * 5462, "byte_bound"), ("utf8-over", "я" * 16384, "byte_bound"),
    ("nested-output-over", {"a": "PRIVATE_INPUT_SENTINEL" + "x" * 32740, "z": "x" * 20}, "byte_bound"),
    ("multiple-large-keys", {point * 10000: 0 for point in "abcd"}, "byte_bound"),
]


@pytest.mark.parametrize("name,value,code", REJECT_BOUNDS, ids=[row[0] for row in REJECT_BOUNDS])
async def test_real_sql_rejects_boundaries_before_return(canonical_connection, name, value, code):
    await reject(canonical_connection, "SELECT public.storage_canonical_json_v1(CAST(:value AS jsonb))",
                 {"value": json.dumps(value, ensure_ascii=False)}, code)


@pytest.mark.parametrize("raw,code", [
    ("1.0", "integer_required"), ("-0.0", "integer_required"), ("1.5", "integer_required"),
    ("1e-7", "integer_required"), ("1e100", "integer_bound"),
    ("9223372036854775808", "integer_bound"), ("-9223372036854775809", "integer_bound"),
], ids=["fraction-one", "negative-fraction-zero", "fraction", "fraction-exponent", "huge-exponent", "positive-over", "negative-over"])
async def test_real_sql_numeric_compatibility_is_fail_closed(canonical_connection, raw, code):
    await reject(canonical_connection, "SELECT public.storage_canonical_json_v1(CAST(:value AS jsonb))",
                 {"value": raw}, code)


async def test_jsonb_erased_lexical_spelling_is_not_an_encoder_attestation(canonical_connection):
    # JSONB has irreversibly erased exponent/negative-zero spelling before entry.
    # This is deliberately not a raw-JSON canonicalizer or request-hash codec.
    result = (await canonical_connection.execute(text("""SELECT CAST('1e0' AS jsonb)::text,
        public.storage_canonical_json_v1(CAST('1e0' AS jsonb)),
        public.storage_canonical_json_v1(CAST('-0' AS jsonb))"""))).one()
    assert tuple(result) == ("1", "1", "0")


async def test_sql_null_is_distinct_from_json_null(canonical_connection):
    assert await encode(canonical_connection, None) == b"null"
    await reject(canonical_connection, "SELECT public.storage_canonical_json_v1(NULL::jsonb)", {}, "sql_null")


async def test_object_keys_consume_global_node_budget(canonical_connection):
    await reject(canonical_connection,
        "SELECT * FROM public.storage_json_walk_v1(CAST(:value AS jsonb),0,2,32768)",
        {"value": '{"key":0}'}, "node_bound")
    result = (await canonical_connection.execute(text(
        "SELECT node_count FROM public.storage_json_walk_v1(CAST(:value AS jsonb),0,3,32768)"),
        {"value": '{"key":0}'})).scalar_one()
    assert result == 3


async def test_function_catalog_is_invoker_immutable_and_not_public(canonical_connection):
    for signature in STORAGE_CANONICAL_SIGNATURES:
        row = (await canonical_connection.execute(text("""SELECT p.prosecdef,p.provolatile::text,p.proparallel::text,p.proconfig,
            EXISTS(SELECT 1 FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a
                WHERE a.grantee=0 AND a.privilege_type='EXECUTE') AS public_execute
            FROM pg_proc p WHERE p.oid=to_regprocedure(:signature)"""), {"signature": signature})).one()
        assert tuple(row) == (False, "i", "s", ["search_path=pg_catalog"], False)


@pytest.mark.parametrize("is_scalar", [False, True], ids=["container", "scalar-string"])
async def test_flat_input_guard_rejects_compressed_toast_before_extra_copy(canonical_connection, is_scalar):
    await canonical_connection.execute(text("CREATE TEMP TABLE storage_canonical_toast_probe(payload jsonb) ON COMMIT DROP"))
    await canonical_connection.execute(text("ALTER TABLE pg_temp.storage_canonical_toast_probe ALTER COLUMN payload SET STORAGE EXTENDED"))
    await canonical_connection.execute(text("""INSERT INTO pg_temp.storage_canonical_toast_probe
        VALUES (CASE WHEN :scalar THEN to_jsonb(repeat('x',1048576))
            ELSE jsonb_build_object('large',repeat('x',1048576)) END)"""), {"scalar": is_scalar})
    physical, flat = (await canonical_connection.execute(text("""SELECT pg_column_size(payload),
        pg_column_size(CASE WHEN jsonb_typeof(payload) IN ('object','array') THEN payload#>ARRAY[]::text[]
            ELSE jsonb_strip_nulls(payload) END) FROM pg_temp.storage_canonical_toast_probe"""))).one()
    assert physical < CANONICAL_MAX_FLAT_INPUT_BYTES < flat
    await reject(canonical_connection, """SELECT public.storage_canonical_json_v1(payload)
        FROM pg_temp.storage_canonical_toast_probe""", {}, "input_bound")


def receipt_values():
    identifiers = {key: str(uuid4()) for key in ("id", "tenant_id", "account_id", "actor_user_id",
        "actor_membership_id", "actor_session_id", "conversation_id", "note_id", "label_id", "saved_reply_id")}
    return {**identifiers, "sequence": 8, "object_version": 2, "command_scope": "label",
        "idempotency_key": 'synthetic-"\\-receipt', "request_hash": "a" * 64, "action": "label_edit",
        "response_snapshot": {"label": {"id": identifiers["label_id"], "version": 2}, "synthetic": True},
        "resource_metadata": {"label_name": "Каталог🌟", "color": "red"},
        "retained_metadata_bytes": 1, "created_at": "2020-01-02T03:04:05+00:00", "synthetic": True}


def old_envelope(row):
    value = {"change_id": str(row["id"]), "tenant_id": str(row["tenant_id"]), "account_id": str(row["account_id"]),
        "sequence": row["sequence"], "command_scope": row["command_scope"], "idempotency_key": row["idempotency_key"],
        "request_hash": row["request_hash"], "action": row["action"], "object_version": row["object_version"],
        "actor_user_id": str(row["actor_user_id"]), "actor_membership_id": str(row["actor_membership_id"]),
        "actor_session_id": str(row["actor_session_id"]),
        **{key: str(row[key]) if row[key] is not None else None
           for key in ("conversation_id", "note_id", "label_id", "saved_reply_id")},
        "response_snapshot": row["response_snapshot"], "resource_metadata": row["resource_metadata"]}
    return canonical_metadata(value)


@pytest.mark.parametrize("null_optional", [False, True], ids=["all-scope-ids", "optional-null-ids"])
async def test_exact_old_inbox_envelope_builder(canonical_connection, null_optional):
    row = receipt_values()
    if null_optional:
        row.update({key: None for key in ("conversation_id", "note_id", "label_id", "saved_reply_id")})
    result = await canonical_connection.scalar(text("""SELECT public.inbox_change_metadata_v1(
        jsonb_populate_record(NULL::public.inbox_changes,CAST(:receipt AS jsonb)))"""),
        {"receipt": json.dumps(row, ensure_ascii=False)})
    assert bytes(result) == old_envelope(row)
    assert b"created_at" not in result and b"retained_metadata_bytes" not in result


async def test_builder_rejects_missing_required_identity(canonical_connection):
    row = receipt_values()
    row["actor_membership_id"] = None
    await reject(canonical_connection, """SELECT public.inbox_change_metadata_v1(
        jsonb_populate_record(NULL::public.inbox_changes,CAST(:receipt AS jsonb)))""",
        {"receipt": json.dumps(row)}, "receipt_required")


@pytest.mark.parametrize("field,value", [
    ("command_scope", "x" * 257), ("idempotency_key", "я" * 128), ("action", "x" * 65),
    ("request_hash", "я" * 64), ("sequence", 0), ("object_version", 0),
], ids=["long-scope", "long-key", "long-action", "long-hash", "zero-sequence", "zero-version"])
async def test_builder_scalar_bounds_apply_before_new_envelope(canonical_connection, field, value):
    row = receipt_values()
    row[field] = value
    await reject(canonical_connection, """SELECT public.inbox_change_metadata_v1(
        jsonb_populate_record(NULL::public.inbox_changes,CAST(:receipt AS jsonb)))""",
        {"receipt": json.dumps(row)}, "receipt_shape")


@pytest.mark.parametrize("field,length", [("idempotency_key", 129), ("request_hash", 65)],
                         ids=["varchar-key-129", "varchar-hash-65"])
async def test_composite_varchar_typmod_rejects_before_builder(canonical_connection, field, length):
    row = receipt_values()
    row[field] = "PRIVATE_INPUT_SENTINEL" + "x" * (length - len("PRIVATE_INPUT_SENTINEL"))
    with pytest.raises(DBAPIError) as error:
        async with canonical_connection.begin_nested():
            await canonical_connection.execute(text("""SELECT public.inbox_change_metadata_v1(
                jsonb_populate_record(NULL::public.inbox_changes,CAST(:receipt AS jsonb)))"""),
                {"receipt": json.dumps(row)})
    assert error.value.orig.sqlstate == "22001"
    assert "PRIVATE_INPUT_SENTINEL" not in str(error.value.orig)


@pytest.mark.parametrize("field", ["response_snapshot", "resource_metadata"])
async def test_builder_flat_input_bound_before_new_envelope(canonical_connection, field):
    row = receipt_values()
    row[field] = {"large": "x" * 300000}
    await reject(canonical_connection, """SELECT public.inbox_change_metadata_v1(
        jsonb_populate_record(NULL::public.inbox_changes,CAST(:receipt AS jsonb)))""",
        {"receipt": json.dumps(row)}, "input_bound")


async def test_actual_application_receipts_match_exact_old_bytes(control_case, canonical_connection):
    case = control_case
    label = await case.owner.post(f"/v1/accounts/{case.account_id}/inbox-labels",
        headers={"Idempotency-Key": "synthetic-canonical-label"}, json={"name": "Канонический🌟", "color": "blue"})
    note = await case.owner.post(f"/v1/conversations/{case.conversation_id}/notes",
        headers={"Idempotency-Key": "synthetic-canonical-note"}, json={"text": "Private note stays outside receipt"})
    assert label.status_code == note.status_code == 201
    rows = (await canonical_connection.execute(text("""SELECT c.*,public.inbox_change_metadata_v1(c) AS encoded
        FROM public.inbox_changes c WHERE c.tenant_id=:tenant ORDER BY c.account_id,c.sequence"""),
        {"tenant": UUID(str(case.tenant))})).mappings().all()
    assert len(rows) == 2
    for row in rows:
        actual = bytes(row["encoded"])
        assert actual == old_envelope(row)
        assert len(actual) == row["retained_metadata_bytes"]
        assert b"Private note stays outside receipt" not in actual
