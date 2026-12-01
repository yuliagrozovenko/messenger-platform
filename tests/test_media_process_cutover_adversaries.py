"""Proposed0030 cutover adversaries; only root executes the actual SQL profile.

Every case owns a fresh marked quarantine clone. Catalog injections are committed
only there and retained unchanged on refusal until the fixture drops that clone.
The two old-RPC calls use an administrator's SET LOCAL ROLE storage-owner power
to simulate an already-entered old body; they do not demonstrate runtime access,
an actual cutover race, a physical receiver, or any operating-system death proof.
"""
from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import media_storage_models as media, storage_canonical_0028_sql as canonical
from test_media_process_storage import (
    _PROCESS_TABLES, _audit, _claim_owned, _evidence, _release_owned, _upgrade,
    process_scratch as process_scratch,
)
from test_media_storage_quarantine import (
    _intent, _primary, _rpc, _scope, _transaction,
    quarantine_scratch as quarantine_scratch,
)
from test_media_storage_runtime import _catalog_fingerprints, _quoted_role


_WALKER = "public.storage_json_walk_v1(jsonb,integer,integer,integer)"


async def _trigger_contract(connection):
    return dict((await connection.execute(sa.text("SELECT tgname,tgfoid,tgtype,tgenabled::text AS enabled,"
        "tgdeferrable,tginitdeferred,tgnargs,tgargs,pg_get_expr(tgqual,tgrelid) AS condition "
        "FROM pg_trigger WHERE tgrelid='public.media_uploads'::regclass AND tgname='media_protected_guard' "
        "AND NOT tgisinternal"))).mappings().one())


async def _walker_contract(connection):
    row = dict((await connection.execute(sa.text("SELECT p.proname,p.proargtypes::text AS input_types,"
        "p.proargnames,p.proargmodes,p.prorettype::regtype::text AS result_type,"
        "ARRAY(SELECT format_type(a.type_id,NULL) FROM unnest(p.proallargtypes) WITH ORDINALITY "
        "a(type_id,position) ORDER BY a.position) AS all_types,"
        "p.proretset,p.prosecdef,p.proisstrict,p.proleakproof,p.provolatile::text AS volatility,"
        "p.proparallel::text AS parallel,p.proconfig,p.prokind::text AS kind,p.pronargdefaults,"
        "p.proargdefaults::text AS defaults,p.procost,p.prorows,p.proacl::text AS acl,"
        "pg_get_userbyid(p.proowner) AS owner,l.lanname,p.prosrc AS source "
        "FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang WHERE p.oid=to_regprocedure(:signature)"),
        {"signature": _WALKER})).mappings().one())
    row["source"] = hashlib.sha256(row["source"].encode()).hexdigest()
    return row


async def _inject_catalog_drift(connection, fixture, mutation):
    if mutation == "trigger-when-false":
        before = await _trigger_contract(connection)
        assert before["condition"] is None and before["enabled"] == "O"
        await connection.execute(sa.text("DROP TRIGGER media_protected_guard ON public.media_uploads"))
        await connection.execute(sa.text("CREATE TRIGGER media_protected_guard BEFORE INSERT OR UPDATE OR DELETE "
            "ON public.media_uploads FOR EACH ROW WHEN (false) EXECUTE FUNCTION public.media_protected_guard()"))
        after = await _trigger_contract(connection)
        assert after["condition"] == "false"
        assert {**after, "condition": None} == before
    elif mutation == "walker-out-bigint":
        before = await _walker_contract(connection)
        assert before["all_types"] == ["jsonb", "integer", "integer", "integer", "text", "integer", "integer"]
        original = "RETURNS TABLE(encoded text,node_count integer,encoded_bytes integer)"
        replacement = "RETURNS TABLE(encoded text,node_count bigint,encoded_bytes integer)"
        assert canonical.JSON_WALK_V1_SQL.count(original) == 1
        changed = canonical.JSON_WALK_V1_SQL.replace(original, replacement, 1)
        # PostgreSQL forbids changing an OUT type with CREATE OR REPLACE. These
        # PL/pgSQL callers have no catalog dependency requiring CASCADE; retain
        # every old body/interface/ACL field except the intended OUT type.
        await connection.execute(sa.text("DROP FUNCTION " + _WALKER))
        await connection.execute(sa.text(changed))
        await connection.execute(sa.text("REVOKE ALL ON FUNCTION " + _WALKER + " FROM PUBLIC," +
            _quoted_role(fixture.runtime.url.username)))
        await connection.execute(sa.text("ALTER FUNCTION " + _WALKER + ' OWNER TO "messenger_media_storage_owner"'))
        expected = {**before, "all_types": [*before["all_types"][:5], "bigint", before["all_types"][6]]}
        assert await _walker_contract(connection) == expected
    else:
        assert mutation == "old-usage-select"
        role = fixture.runtime.url.username
        statement = sa.text("SELECT has_table_privilege(:role,'public.media_resource_usage','SELECT')")
        assert await connection.scalar(statement, {"role": role}) is False
        await connection.execute(sa.text("GRANT SELECT ON public.media_resource_usage TO " + _quoted_role(role)))
        assert await connection.scalar(statement, {"role": role}) is True


@pytest.mark.parametrize("mutation", ("trigger-when-false", "walker-out-bigint", "old-usage-select"))
async def test_forward_cutover_rejects_catalog_drift_and_preserves_the_injected_catalog(quarantine_scratch, mutation):
    fixture = quarantine_scratch
    rows = await _evidence(fixture)
    assert len(rows) == 95 and "alembic_version" in rows
    async with fixture.admin.begin() as connection:
        pristine = await _catalog_fingerprints(connection)
        await _inject_catalog_drift(connection, fixture, mutation)
        injected = await _catalog_fingerprints(connection)
        assert injected != pristine
    # _upgrade disposes both pools before checking actual old writer sessions.
    # The expected error must come from the frozen catalog preflight itself.
    with pytest.raises(RuntimeError, match="^media_process_previous_catalog_unsafe$") as error:
        await _upgrade(fixture)
    assert type(error.value) is RuntimeError
    assert await _evidence(fixture) == rows
    async with fixture.admin.connect() as connection:
        assert await _catalog_fingerprints(connection) == injected
        assert await connection.scalar(sa.text("SELECT version_num FROM public.alembic_version")) == "0029"
        for table in _PROCESS_TABLES:
            assert await connection.scalar(sa.text("SELECT to_regclass(:table)"), {"table": "public." + table}) is None
        assert await connection.scalar(sa.text("SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace "
            "AND proname LIKE 'media_process_%'")) == 0


async def test_postcutover_old_claim_without_binding_reaches_deferred_guard_and_rolls_back_all_tables(process_scratch):
    fixture, case = process_scratch, process_scratch.cases[0]
    intent, lease = await _intent(fixture, case), uuid4()
    before = await _evidence(fixture)
    assert len(before) == 98 and "alembic_version" in before
    reached_deferred = False
    # Privileged simulation only: runtime EXECUTE on this old RPC is revoked.
    with pytest.raises(DBAPIError) as error:
        async with _transaction(fixture.admin, case["tenant"], role=media.OWNER_ROLE) as session:
            assert await session.scalar(sa.text("SELECT current_user")) == media.OWNER_ROLE
            claimed = await _rpc(session, "media_receive_claim", **_scope(case),
                upload=intent.upload, ticket=intent.ticket, lease=lease)
            assert claimed["lease_id"] == str(lease) and claimed["lease_generation"] == 1
            assert await session.scalar(sa.text("SELECT state FROM public.media_receive_controls WHERE upload_id=:upload"),
                {"upload": intent.upload}) == "held"
            assert await session.scalar(sa.text("SELECT count(*) FROM public.media_receive_ownership WHERE upload_id=:upload"),
                {"upload": intent.upload}) == 0
            reached_deferred = True
            await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert reached_deferred
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "media_process_binding_integrity"
    assert await _evidence(fixture) == before
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())


async def test_postcutover_old_release_leaves_binding_and_deferred_guard_rolls_back_all_tables(process_scratch):
    fixture, case, owner = process_scratch, process_scratch.cases[0], process_scratch.owners[0]
    intent = await _intent(fixture, case)
    held = await _claim_owned(fixture, owner, case, intent)
    before = await _evidence(fixture)
    assert len(before) == 98 and "alembic_version" in before
    reached_deferred = False
    with pytest.raises(DBAPIError) as error:
        async with _transaction(fixture.admin, case["tenant"], role=media.OWNER_ROLE) as session:
            assert await session.scalar(sa.text("SELECT current_user")) == media.OWNER_ROLE
            assert await _rpc(session, "media_receive_release", **_scope(case),
                upload=intent.upload, lease=held[0], generation=held[1]) == {"released": True}
            assert await session.scalar(sa.text("SELECT state FROM public.media_receive_controls WHERE upload_id=:upload"),
                {"upload": intent.upload}) == "idle"
            assert await session.scalar(sa.text("SELECT count(*) FROM public.media_receive_ownership WHERE upload_id=:upload"),
                {"upload": intent.upload}) == 1
            reached_deferred = True
            await session.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert reached_deferred
    assert error.value.orig.sqlstate == "23514" and _primary(error.value) == "media_process_binding_integrity"
    assert await _evidence(fixture) == before
    assert sum(value[7] for value in (await _audit(fixture)).values()) == 1
    assert await _release_owned(fixture, owner, case, intent, held) == {"released": True}
    assert all(value[7] == 0 for value in (await _audit(fixture)).values())
