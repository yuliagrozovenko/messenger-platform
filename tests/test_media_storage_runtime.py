"""Real0029 runtime startup guard checks in fresh owned quarantine clones.

Only the root controller executes these source-prepared tests. The positive
control uses the actual restricted SQLAlchemy login. Catalog adversaries use an
explicitly privileged admin transaction and LOCAL SESSION AUTHORIZATION so that
uncommitted ACL changes are visible to the guard while current_user=session_user.
That simulation is not runtime credential proof or protection against a trusted
DBA. Every adversarial DDL/GRANT/cluster-role change is explicitly rolled back;
there is no commit-and-restore window and no DEV/TEST database mutation.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from uuid import uuid4

import pytest
import sqlalchemy as sa

from messenger_platform_api.media_storage_runtime import assert_media_storage_runtime_role
from test_media_storage_quarantine import _fingerprints, quarantine_scratch  # noqa: F401


_ERROR = "media_storage_runtime_unsafe"
_OWNER = "messenger_media_storage_owner"
_MAINTENANCE = "messenger_media_maintenance"
_HELPER = "public.media_actor_validate(jsonb)"
_CATALOG_QUERIES = {
    "roles": "SELECT rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,"
        "rolconnlimit,rolvaliduntil,rolbypassrls,rolconfig FROM pg_catalog.pg_roles",
    "memberships": "SELECT * FROM pg_catalog.pg_auth_members",
    "database": "SELECT oid,datname,datdba,datistemplate,datallowconn,datconnlimit,datacl "
        "FROM pg_catalog.pg_database WHERE datname=current_database()",
    "settings": "SELECT * FROM pg_catalog.pg_db_role_setting",
    "namespaces": "SELECT oid,nspname,nspowner,nspacl FROM pg_catalog.pg_namespace "
        "WHERE nspname NOT LIKE 'pg_temp%' AND nspname NOT LIKE 'pg_toast%'",
    "relations": "SELECT c.oid,c.relname,c.relnamespace,c.relowner,c.relkind,c.relpersistence,"
        "c.relrowsecurity,c.relforcerowsecurity,c.relacl,c.reloptions FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public'",
    "columns": "SELECT a.attrelid,a.attnum,a.attname,a.atttypid,a.attnotnull,a.attisdropped,a.attacl "
        "FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND a.attnum>0",
    "constraints": "SELECT c.oid,c.conname,c.connamespace,c.contype,c.condeferrable,c.condeferred,"
        "c.convalidated,c.conrelid,c.confrelid,pg_catalog.pg_get_constraintdef(c.oid,true) AS definition "
        "FROM pg_catalog.pg_constraint c JOIN pg_catalog.pg_namespace n ON n.oid=c.connamespace "
        "WHERE n.nspname='public'",
    "triggers": "SELECT t.oid,t.tgrelid,t.tgname,t.tgfoid,t.tgenabled,t.tgisinternal,"
        "pg_catalog.pg_get_triggerdef(t.oid,true) AS definition FROM pg_catalog.pg_trigger t "
        "JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public'",
    "policies": "SELECT * FROM pg_catalog.pg_policies WHERE schemaname='public'",
    "functions": "SELECT p.*,pg_catalog.pg_get_functiondef(p.oid) AS definition FROM pg_catalog.pg_proc p "
        "JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace "
        "WHERE n.nspname NOT IN('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' "
        "AND n.nspname NOT LIKE 'pg_temp%' AND p.prokind IN('f','p')",
    "defaults": "SELECT * FROM pg_catalog.pg_default_acl",
    "shared_dependencies": "SELECT * FROM pg_catalog.pg_shdepend WHERE dbid IN(0,"
        "(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))",
}
_ADVERSARIES = (
    "api-table-select", "api-column-select", "api-private-execute", "public-private-execute",
    "maintenance-table-select", "owner-rogue-grant", "maintenance-default-grant", "owner-login",
    "owner-membership", "forged-function-body", "forged-function-header",
    "revision-column-revoke", "revision-table-select", "revision-column-grant-option",
    "old-protected-unlogged", "revision-extra-column", "revision-rls",
)


def _quoted_role(value):
    assert type(value) is str and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value)
    return '"'+value+'"'


async def _catalog_fingerprints(connection):
    """Hash only; catalog bodies, ACLs and bootstrap rows never enter assertions."""
    result = {}
    for name, statement in _CATALOG_QUERIES.items():
        rows = list((await connection.execute(sa.text(
            "SELECT to_jsonb(evidence)::text FROM ("+statement+") evidence ORDER BY 1"))).scalars())
        digest = hashlib.sha256()
        for row in rows:
            encoded = row.encode()
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        result[name] = (len(rows), digest.hexdigest())
    return result


async def _evidence(connection):
    tables = await _fingerprints(connection)
    # Compare the admitted head value even when a deliberate schema forgery adds
    # another nullable column. The complete column shape is pinned separately.
    heads = list((await connection.execute(sa.text("SELECT version_num FROM public.alembic_version ORDER BY version_num"))).scalars())
    digest = hashlib.sha256()
    for head in heads:
        encoded = head.encode()
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    tables["alembic_version"] = (len(heads), digest.hexdigest())
    return {"tables": tables, "catalog": await _catalog_fingerprints(connection)}


async def _identity(connection):
    return (await connection.execute(sa.text("SELECT current_user,session_user,current_setting('role'),"
        "current_setting('search_path'),current_setting('statement_timeout'),"
        "current_setting('transaction_isolation'),txid_current_if_assigned()"))).one()


async def _safe(connection):
    before = await _identity(connection)
    assert before[0] == before[1]
    assert await asyncio.wait_for(assert_media_storage_runtime_role(connection), 5) is None
    assert connection.in_transaction()
    assert await _identity(connection) == before


async def _unsafe(connection):
    before = await _identity(connection)
    with pytest.raises(RuntimeError) as error:
        await asyncio.wait_for(assert_media_storage_runtime_role(connection), 5)
    assert type(error.value) is RuntimeError
    assert error.value.args == (_ERROR,) and str(error.value) == _ERROR
    assert error.value.__cause__ is None
    assert connection.in_transaction()
    assert await _identity(connection) == before


async def _owned_clone(fixture, connection):
    assert re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", fixture.database)
    assert re.fullmatch(r"synthetic-media-[a-f0-9]{32}", fixture.marker)
    row = (await connection.execute(sa.text("SELECT current_database(),"
        "pg_catalog.shobj_description(oid,'pg_database') FROM pg_catalog.pg_database "
        "WHERE datname=current_database()"))).one()
    assert tuple(row) == (fixture.database, fixture.marker)


async def _real_runtime_control(fixture):
    async with fixture.runtime.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET LOCAL statement_timeout='2s'"))
        runtime, login = (await _identity(connection))[:2]
        assert runtime == login and runtime not in {_OWNER, _MAINTENANCE}
        # The migration exposes only this column. A broad SELECT would hide the
        # original startup permission bug while expanding the API capability.
        privileges = (await connection.execute(sa.text("SELECT "
            "has_column_privilege(current_user,'public.alembic_version','version_num','SELECT'),"
            "has_column_privilege(current_user,'public.alembic_version','version_num','SELECT WITH GRANT OPTION'),"
            "has_table_privilege(current_user,'public.alembic_version',"
            "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'),"
            "has_any_column_privilege(current_user,'public.alembic_version','INSERT,UPDATE,REFERENCES')"))).one()
        assert tuple(privileges) == (True, False, False, False)
        assert (await connection.execute(sa.text("SELECT version_num FROM public.alembic_version"))).scalars().all() == ["0029"]
        await _safe(connection)
        return runtime


async def _function_shape(connection):
    return (await connection.execute(sa.text("SELECT md5(prosrc) AS body_hash,proowner,proargnames,proconfig,prosecdef,provolatile::text AS provolatile "
        "FROM pg_catalog.pg_proc WHERE oid=to_regprocedure(:helper)"), {"helper": _HELPER})).one()


async def _apply_adversary(connection, scenario, runtime):
    api, owner, maintenance = map(_quoted_role, (runtime, _OWNER, _MAINTENANCE))
    if scenario == "api-table-select":
        await connection.execute(sa.text("GRANT SELECT ON public.media_blobs TO "+api))
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.media_blobs','SELECT')"),
            {"role": runtime}) is True
    elif scenario == "api-column-select":
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.media_blobs','SELECT')"),
            {"role": runtime}) is False
        await connection.execute(sa.text("GRANT SELECT(ciphertext) ON public.media_blobs TO "+api))
        assert await connection.scalar(sa.text("SELECT has_column_privilege(:role,'public.media_blobs','ciphertext','SELECT')"),
            {"role": runtime}) is True
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.media_blobs','SELECT')"),
            {"role": runtime}) is False
    elif scenario in {"api-private-execute", "public-private-execute"}:
        grantee = api if scenario == "api-private-execute" else "PUBLIC"
        assert await connection.scalar(sa.text("SELECT has_function_privilege(:role,:helper,'EXECUTE')"),
            {"role": runtime, "helper": _HELPER}) is False
        await connection.execute(sa.text("GRANT EXECUTE ON FUNCTION "+_HELPER+" TO "+grantee))
        assert await connection.scalar(sa.text("SELECT has_function_privilege(:role,:helper,'EXECUTE')"),
            {"role": runtime, "helper": _HELPER}) is True
        if grantee == "PUBLIC":
            assert await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_proc p,"
                "LATERAL aclexplode(p.proacl) a WHERE p.oid=to_regprocedure(:helper) "
                "AND a.grantee=0 AND a.privilege_type='EXECUTE')"), {"helper": _HELPER}) is True
    elif scenario == "maintenance-table-select":
        await connection.execute(sa.text("GRANT SELECT ON public.media_blobs TO "+maintenance))
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.media_blobs','SELECT')"),
            {"role": _MAINTENANCE}) is True
    elif scenario == "owner-rogue-grant":
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.users','SELECT')"),
            {"role": _OWNER}) is False
        await connection.execute(sa.text("GRANT SELECT ON public.users TO "+owner))
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.users','SELECT')"),
            {"role": _OWNER}) is True
    elif scenario == "maintenance-default-grant":
        await connection.execute(sa.text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO "+maintenance))
        assert await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_default_acl d,"
            "LATERAL aclexplode(d.defaclacl) a WHERE d.defaclrole=current_user::regrole "
            "AND a.grantee=to_regrole(:role) AND a.privilege_type='SELECT')"), {"role": _MAINTENANCE}) is True
    elif scenario == "owner-login":
        await connection.execute(sa.text("ALTER ROLE "+owner+" LOGIN"))
        assert await connection.scalar(sa.text("SELECT rolcanlogin FROM pg_roles WHERE rolname=:role"),
            {"role": _OWNER}) is True
    elif scenario == "owner-membership":
        adversary = "mp_media_adversary_"+uuid4().hex
        await connection.execute(sa.text("CREATE ROLE "+_quoted_role(adversary)+" NOLOGIN NOINHERIT"))
        await connection.execute(sa.text("GRANT "+owner+" TO "+_quoted_role(adversary)))
        assert await connection.scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pg_auth_members "
            "WHERE roleid=to_regrole(:owner) AND member=to_regrole(:adversary))"),
            {"owner": _OWNER, "adversary": adversary}) is True
    elif scenario == "forged-function-body":
        before = await _function_shape(connection)
        await connection.execute(sa.text("CREATE OR REPLACE FUNCTION public.media_actor_validate(actor jsonb) "
            "RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$\n"
            "BEGIN RETURN actor; END;\n$$"))
        after = await _function_shape(connection)
        assert after[0] != before[0] and tuple(after[1:]) == tuple(before[1:])
    elif scenario == "forged-function-header":
        before = await _function_shape(connection)
        await connection.execute(sa.text("ALTER FUNCTION "+_HELPER+" STABLE"))
        after = await _function_shape(connection)
        assert tuple(after[:-1]) == tuple(before[:-1]) and after[-1] == "s" and before[-1] == "v"
    elif scenario == "revision-column-revoke":
        await connection.execute(sa.text("REVOKE SELECT(version_num) ON public.alembic_version FROM "+api))
        assert await connection.scalar(sa.text("SELECT has_column_privilege(:role,'public.alembic_version','version_num','SELECT')"),
            {"role": runtime}) is False
    elif scenario == "revision-table-select":
        await connection.execute(sa.text("GRANT SELECT ON public.alembic_version TO "+api))
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.alembic_version','SELECT')"),
            {"role": runtime}) is True
    elif scenario == "revision-column-grant-option":
        await connection.execute(sa.text("GRANT SELECT(version_num) ON public.alembic_version TO "+api+" WITH GRANT OPTION"))
        assert await connection.scalar(sa.text("SELECT has_column_privilege(:role,'public.alembic_version',"
            "'version_num','SELECT WITH GRANT OPTION')"), {"role": runtime}) is True
        assert await connection.scalar(sa.text("SELECT has_table_privilege(:role,'public.alembic_version','SELECT')"),
            {"role": runtime}) is False
    elif scenario == "old-protected-unlogged":
        await connection.execute(sa.text("ALTER TABLE public.inbox_storage_births SET UNLOGGED"))
        assert await connection.scalar(sa.text("SELECT relpersistence::text FROM pg_class "
            "WHERE oid='public.inbox_storage_births'::regclass")) == "u"
    elif scenario == "revision-extra-column":
        await connection.execute(sa.text("ALTER TABLE public.alembic_version ADD COLUMN synthetic_extra text"))
        columns = list((await connection.execute(sa.text("SELECT attname FROM pg_attribute "
            "WHERE attrelid='public.alembic_version'::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum"))).scalars())
        assert columns == ["version_num", "synthetic_extra"]
        assert await connection.scalar(sa.text("SELECT has_column_privilege(:role,'public.alembic_version',"
            "'synthetic_extra','SELECT')"), {"role": runtime}) is False
    elif scenario == "revision-rls":
        await connection.execute(sa.text("ALTER TABLE public.alembic_version ENABLE ROW LEVEL SECURITY"))
        # Keep the head readable to isolate the explicit no-RLS catalog rule;
        # an empty visible result alone must not make this regression pass.
        await connection.execute(sa.text("CREATE POLICY synthetic_revision_visible ON public.alembic_version "
            "FOR SELECT TO "+api+" USING(true)"))
        assert await connection.scalar(sa.text("SELECT relrowsecurity FROM pg_class "
            "WHERE oid='public.alembic_version'::regclass")) is True
    else:
        raise AssertionError("unknown_runtime_guard_adversary")


async def test_actual_runtime_login_passes_but_admin_and_set_role_fail_without_mutation(quarantine_scratch):  # noqa: F811
    fixture = quarantine_scratch
    runtime = await _real_runtime_control(fixture)
    async with fixture.admin.connect() as connection:
        await _owned_clone(fixture, connection)
        before = await _evidence(connection)
        identity = await _identity(connection)
        assert identity[0] == identity[1] and identity[0] != runtime
        await _unsafe(connection)
        await connection.execute(sa.text("SET LOCAL ROLE "+_quoted_role(runtime)))
        switched = await _identity(connection)
        assert switched[0] == runtime and switched[1] == identity[1] and switched[0] != switched[1]
        await _unsafe(connection)
        await connection.rollback()
        assert (await _identity(connection))[:2] == identity[:2]
        assert await _evidence(connection) == before
    assert await _real_runtime_control(fixture) == runtime


@pytest.mark.parametrize("scenario", _ADVERSARIES, ids=_ADVERSARIES)
async def test_actual_catalog_drift_is_rejected_in_explicitly_privileged_rollback_only_probe(quarantine_scratch, scenario):  # noqa: F811
    fixture = quarantine_scratch
    runtime = await _real_runtime_control(fixture)
    async with fixture.admin.connect() as connection:
        transaction = await connection.begin()
        try:
            await _owned_clone(fixture, connection)
            before = await _evidence(connection)
            administrator = (await _identity(connection))[1]
            await connection.execute(sa.text("SET LOCAL statement_timeout='2s'"))
            # Same-transaction visibility requires this explicitly privileged
            # simulation. Plain SET ROLE cannot pass the separate identity guard.
            await connection.execute(sa.text("SET LOCAL SESSION AUTHORIZATION "+_quoted_role(runtime)))
            await _safe(connection)
            await connection.execute(sa.text("RESET SESSION AUTHORIZATION"))
            assert (await _identity(connection))[:2] == (administrator, administrator)
            await _apply_adversary(connection, scenario, runtime)
            mutated = await _evidence(connection)
            assert mutated["tables"] == before["tables"]
            assert mutated["catalog"] != before["catalog"]
            await connection.execute(sa.text("SET LOCAL SESSION AUTHORIZATION "+_quoted_role(runtime)))
            if scenario == "revision-rls":
                assert (await connection.execute(sa.text("SELECT version_num FROM public.alembic_version"))).scalars().all() == ["0029"]
            await _unsafe(connection)
            await connection.execute(sa.text("RESET SESSION AUTHORIZATION"))
            assert await _evidence(connection) == mutated
        finally:
            # Includes ALTER ROLE/GRANT membership and any newly created role;
            # no cluster role or ACL change is committed even on test failure.
            await transaction.rollback()
        assert (await _identity(connection))[:2] == (administrator, administrator)
        assert await _evidence(connection) == before
    assert await _real_runtime_control(fixture) == runtime
