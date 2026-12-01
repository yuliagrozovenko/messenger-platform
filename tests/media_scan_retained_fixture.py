"""Test-only, root-owned synthetic fixture with explicit retention.

No environment, file, credential, database or network is read at import. Root
supplies the five TEST URLs and already source-guarded helper modules. Do not
call their original pytest fixtures: their finally block always drops the DB.

This module preserves the old synthetic seeds, exact0028/0029/0030 upgrades,
old row/function checks and process registrations. It never provisions a
scanner role/password or executes prospective0031. Root owns that lifecycle.

API:
    manager = RetainedScannerFixture(url_values, quarantine_helpers=q,
                                     process_helpers=p)
    fixture = await manager.prepare_process()
    ... root-owned prospective SQL/store/role work ...
    manager.retain("role_cleanup_failed")  # permanent; no DROP afterward
    removed = await manager.close(role_absent=True)

close requires the explicit assertion AND an independent global role-absence
query, exact retained DB OID/marker and zero target backends. No FORCE/CASCADE,
backend termination, implicit __aexit__/__del__ cleanup, or retained-source
database connection exists. Root must inspect false/retained and fail its run.
Global DDL quiescence is a root-controller assumption, not adversarial TOCTOU
proof between the final identity query and PostgreSQL's top-level DROP DATABASE.

The retained ownership lifecycle has been exercised in separately scoped local
synthetic profiles. This extraction does not authorize production use or replace
the caller's transaction, task, resource and global-quiescence obligations.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import re
from uuid import UUID, uuid4


INTEGRATION_APPROVED = False
SCANNER_ROLE = "messenger_media_scanner"
EXPECTED_URL_ROLES = (
    "postgres", "messenger_runtime", "messenger_identity",
    "messenger_billing_fake", "messenger_billing_ingress",
)
_REASONS = frozenset({
    "role_cleanup_failed", "role_cleanup_unknown", "role_absence_unproven",
    "candidate_unsettled", "installation_unknown", "identity_unproven",
    "marker_changed", "oid_changed", "backend_present", "setup_failed",
    "cancelled", "engine_cleanup_failed", "control_cleanup_failed",
    "database_cleanup_unknown", "cleanup_failed",
})
_ERRORS = frozenset({
    "media_scan_fixture_invalid", "media_scan_fixture_busy",
    "media_scan_fixture_state", "media_scan_fixture_setup_failed",
    "media_scan_fixture_cleanup_failed", "media_scan_fixture_retained",
})


class RetainedFixtureError(RuntimeError):
    """Fixed diagnostic only; no SQL, URL, marker or underlying error text."""

    def __init__(self, code):
        if type(code) is not str or code not in _ERRORS:
            code = "media_scan_fixture_invalid"
        super().__init__(code)


def _require(condition, code="media_scan_fixture_invalid"):
    if condition is not True:
        raise RetainedFixtureError(code) from None


class RetainedScannerFixture:
    """Explicit owner; retain() cannot be undone by a later close assertion.

    Supplied q is the qualified test_media_storage_quarantine module; supplied
    p is qualified test_media_process_storage. Root loads them after all source
    guards and controls sys.path. They are not imported by this module.

    Public admin/runtime/cases/session/user/database/marker/domain/owners are
    the existing fixture-compatible fields. Their values are private synthetic
    state; never serialize the manager, engines, cases, config or helper object.
    """

    __slots__ = (
        "_q", "_p", "_sources", "_targets", "_control", "_engines",
        "_created", "_create_attempted", "_database_oid", "_marker_set",
        "_retained", "_retain_reason", "_state", "_closed", "_dropped",
        "_owned_task", "_drop_sent", "admin", "runtime", "cases",
        "session", "user", "_database", "_marker", "domain", "supervisor",
        "host", "registered", "owners",
    )

    def __init__(self, url_values, *, quarantine_helpers, process_helpers):
        _require(not any(hasattr(self, name) for name in RetainedScannerFixture.__slots__))
        _require(type(url_values) in (tuple, list) and len(url_values) == 5)
        _require(all(type(value) is str and value for value in url_values))
        failed = False
        try:
            sources = tuple(quarantine_helpers.make_url(value) for value in url_values)
        except Exception:
            failed = True
        if failed:
            raise RetainedFixtureError("media_scan_fixture_invalid") from None
        for source, role in zip(sources, EXPECTED_URL_ROLES, strict=True):
            _require((source.drivername, source.host, source.port,
                      source.database, source.username, dict(source.query))
                     == ("postgresql+asyncpg", "127.0.0.1", 55432,
                         "messenger_platform_test", role, {}))
        self._q, self._p = quarantine_helpers, process_helpers
        self._sources = sources
        self._database = "mp_media_quarantine_" + uuid4().hex
        self._marker = "synthetic-media-" + uuid4().hex
        _require(re.fullmatch(r"mp_media_quarantine_[a-f0-9]{32}", self.database) is not None)
        _require(re.fullmatch(r"synthetic-media-[a-f0-9]{32}", self.marker) is not None)
        self._targets = tuple(source.set(database=self.database).render_as_string(hide_password=False)
                              for source in sources)
        self._control = None
        self._engines = []
        self._created = self._create_attempted = self._marker_set = False
        self._database_oid = None
        self._retained = False
        self._retain_reason = None
        self._state = "new"
        self._closed = self._dropped = self._drop_sent = False
        self._owned_task = None
        self.admin = self.runtime = None
        self.cases = []
        self.session = self.user = None
        self.domain = self.supervisor = self.host = None
        self.registered = []
        self.owners = []

    def __repr__(self):
        return "<RetainedScannerFixture private>"

    def __copy__(self):
        raise TypeError("media_scan_fixture_private")

    def __deepcopy__(self, memo):
        raise TypeError("media_scan_fixture_private")

    def __reduce_ex__(self, protocol):
        raise TypeError("media_scan_fixture_private")

    def __getstate__(self):
        raise TypeError("media_scan_fixture_private")

    @property
    def retained(self):
        return self._retained

    @property
    def database(self):
        return self._database

    @property
    def marker(self):
        return self._marker

    @property
    def retain_reason(self):
        return self._retain_reason

    @property
    def database_oid(self):
        return self._database_oid

    @property
    def state(self):
        return self._state

    @property
    def closed(self):
        """Local engine/control cleanup complete; use dropped for DB outcome."""
        return self._closed

    @property
    def dropped(self):
        return self._dropped

    @property
    def operation_pending(self):
        return self._owned_task is not None and not self._owned_task.done()

    def retain(self, reason):
        _require(type(reason) is str and reason in _REASONS)
        self._retained = True
        if self._retain_reason is None:
            self._retain_reason = reason

    async def _await_owned(self, task):
        """Repeated caller cancellation never cancels the one owned operation.

        Root still owns outer deadlines/supervision. Alembic's existing owned
        to_thread call must settle before this method propagates cancellation;
        returning while its thread could write is not a cleanup completion.
        """
        original_cancel = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as error:
                if original_cancel is None:
                    original_cancel = error
                if not self._drop_sent:
                    self.retain("cancelled")
            except Exception:
                break
        if original_cancel is not None:
            if not task.cancelled():
                try:
                    task.result()
                except BaseException:
                    pass
            raise original_cancel
        return task.result()

    async def _control_identity(self):
        row = await self._control.fetchrow(
            "SELECT current_database() AS database,current_user::text AS actor,"
            "session_user::text AS login")
        _require(row is not None and (row["database"], row["actor"], row["login"])
                 == ("postgres", "postgres", "postgres"),
                 "media_scan_fixture_state")

    async def _database_record(self):
        return await self._control.fetchrow(
            "SELECT oid::bigint AS oid,pg_get_userbyid(datdba)::text AS owner,"
            "shobj_description(oid,'pg_database') AS marker "
            "FROM pg_database WHERE datname=$1", self.database)

    def _check_record(self, record):
        if record is None or self._database_oid is None:
            self.retain("identity_unproven")
            return False
        if record["oid"] != self._database_oid:
            self.retain("oid_changed")
            return False
        if record["marker"] != self.marker or record["owner"] != "postgres":
            self.retain("marker_changed")
            return False
        return True

    async def _new_control(self):
        source = self._sources[0]
        control = await self._q.asyncpg.connect(
            host="127.0.0.1", port=55432, database="postgres",
            user="postgres", password=source.password, timeout=5, command_timeout=30)
        self._control = control
        await self._control_identity()

    def _migration_config(self):
        config = self._q.Config()
        config.set_main_option("script_location", str(self._q.ROOT / "apps/api/migrations"))
        config.set_main_option("sqlalchemy.url", self._targets[0].replace("%", "%%"))
        config.set_main_option("runtime_role", self._sources[1].username)
        return config

    async def prepare_process(self):
        _require(not self.operation_pending, "media_scan_fixture_busy")
        _require(self._state == "new" and not self._closed and not self._retained,
                 "media_scan_fixture_state")
        self._state = "preparing"
        task = asyncio.create_task(self._prepare_process_owned(), name="owned-scan-store-fixture-prepare")
        self._owned_task = task
        try:
            return await self._await_owned(task)
        finally:
            if task.done():
                self._owned_task = None

    async def _prepare_process_owned(self):
        failed = False
        try:
            await self._new_control()
            _require(await self._control.fetchval("SELECT count(*) FROM pg_roles WHERE rolname=$1",
                                                  SCANNER_ROLE) == 0,
                     "media_scan_fixture_state")
            self._create_attempted = True
            await self._control.execute('CREATE DATABASE "' + self.database + '"')
            self._created = True
            record = await self._database_record()
            _require(record is not None and type(record["oid"]) is int and record["oid"] > 0
                     and record["owner"] == "postgres", "media_scan_fixture_state")
            self._database_oid = record["oid"]
            # Both names are generated fixed-alphabet literals; no supplied SQL.
            await self._control.execute('COMMENT ON DATABASE "' + self.database + '" IS \'' + self.marker + "'")
            self._marker_set = True
            _require(self._check_record(await self._database_record()), "media_scan_fixture_state")
            await self._control.execute('ALTER DATABASE "' + self.database + '" SET statement_timeout=\'15000ms\'')
            await self._control.execute('ALTER DATABASE "' + self.database + '" SET lock_timeout=\'5000ms\'')
            config = self._migration_config()
            await asyncio.to_thread(self._q.command.upgrade, config, "0028")
            self.admin = self._q.make_engine(self._targets[0], pool_size=4, max_overflow=0)
            self._engines.append(self.admin)
            self.runtime = self._q.make_engine(self._targets[1], pool_size=3, max_overflow=0)
            self._engines.append(self.runtime)
            await self._seed_0028()
            await self._upgrade_0029(config)
            await self._upgrade_process_0030()
            self._state = "prepared"
        except asyncio.CancelledError:
            self.retain("cancelled")
            self._state = "failed"
            raise
        except Exception:
            self.retain("setup_failed")
            self._state = "failed"
            failed = True
        if failed:
            # Raise outside the raw-error handler; do not retain an exception
            # containing a credential-bearing Alembic config/driver statement.
            raise RetainedFixtureError("media_scan_fixture_setup_failed") from None
        return self

    async def _seed_0028(self):
        """Exact seed operations from the frozen quarantine fixture."""
        q = self._q
        email = self.marker + "@example.invalid"
        demos = [await q.create_demo(self.admin, name="Synthetic quarantine " + suffix, email=email)
                 for suffix in ("A", "B")]
        for demo in demos:
            demo.pop("api_key", None)
        self.user, self.session = UUID(demos[0]["user_id"]), uuid4()
        _require(UUID(demos[1]["user_id"]) == self.user, "media_scan_fixture_state")
        async with q.AsyncSession(self.admin) as session, session.begin():
            now = await session.scalar(q.sa.select(q.sa.func.clock_timestamp()))
            await session.execute(q.identity.sessions.insert().values(
                id=self.session, user_id=self.user, verifier="d" * 64,
                csrf_verifier="e" * 64, created_at=now, last_seen_at=now,
                expires_at=now + timedelta(hours=1), mfa_verified=True))
            for demo in demos:
                tenant, account = UUID(demo["tenant_id"]), UUID(demo["account_id"])
                member = (await session.execute(q.sa.select(q.m.memberships).where(
                    q.m.memberships.c.tenant_id == tenant,
                    q.m.memberships.c.user_id == self.user))).mappings().one()
                await session.execute(q.m.memberships.update().where(
                    q.m.memberships.c.id == member["id"]).values(all_accounts=True))
                await session.execute(q.bm.subscriptions.update().where(
                    q.bm.subscriptions.c.tenant_id == tenant).values(storage_bytes_limit=16 * 1024 * 1024))
                conversation = uuid4()
                await session.execute(q.cm.conversations.insert().values(
                    id=conversation, tenant_id=tenant, account_id=account,
                    destination_kind="chat", destination_id="synthetic-media-" + uuid4().hex, synthetic=True))
                actor = {"user_id": str(self.user), "session_id": str(self.session),
                         "membership_id": str(member["id"]),
                         "membership_generation": member["access_generation"],
                         "mfa_generation": 0, "recovery_generation": 0,
                         "authenticated_at_us": q._us(now), "cookie_hash": "a" * 64}
                self.cases.append({"tenant": tenant, "account": account,
                                   "conversation": conversation, "actor": actor})
            second_account, second_conversation = uuid4(), uuid4()
            await session.execute(q.m.accounts.insert().values(
                id=second_account, tenant_id=self.cases[0]["tenant"],
                name="Synthetic second quarantine account", connector_type="simulator", status="connected"))
            subscription = (await session.execute(q.sa.select(q.bm.subscriptions).where(
                q.bm.subscriptions.c.tenant_id == self.cases[0]["tenant"]).with_for_update())).mappings().one()
            await q.activate_account_slot(session, subscription, second_account, now)
            await session.execute(q.cm.conversations.insert().values(
                id=second_conversation, tenant_id=self.cases[0]["tenant"], account_id=second_account,
                destination_kind="chat", destination_id="synthetic-media-" + uuid4().hex, synthetic=True))
            self.cases.append({**self.cases[0], "account": second_account,
                               "conversation": second_conversation})
            await session.execute(q.sa.text("SET CONSTRAINTS ALL IMMEDIATE"))

    async def _upgrade_0029(self, config):
        q = self._q
        async with self.admin.connect() as connection:
            _require(await connection.scalar(q.sa.text("SELECT current_database()")) == self.database,
                     "media_scan_fixture_state")
            old_tables = await q._table_names(connection)
            baseline = await q._fingerprints(connection, old_tables)
            functions = await q._old_functions(connection)
            _require(len(functions) == 12, "media_scan_fixture_state")
        await self.admin.dispose()
        await self.runtime.dispose()
        await asyncio.to_thread(q.command.upgrade, config, "0029")
        async with self.admin.connect() as connection:
            _require(await connection.scalar(q.sa.text("SELECT version_num FROM alembic_version")) == "0029",
                     "media_scan_fixture_state")
            _require(await q._fingerprints(connection, old_tables) == baseline,
                     "media_scan_fixture_state")
            after_functions = await q._old_functions(connection)
            _require(all(row in after_functions for row in functions), "media_scan_fixture_state")
            for table in q.media.ALL_TABLES:
                _require(await connection.scalar(q.sa.select(q.sa.func.count()).select_from(table)) == 0,
                         "media_scan_fixture_state")

    async def _upgrade_process_0030(self):
        q, p = self._q, self._p
        async with self.admin.connect() as connection:
            old_tables = await q._table_names(connection)
            rows = await q._fingerprints(connection, old_tables)
            functions = await p._function_bodies(connection)
            _require(len(functions) == 43, "media_scan_fixture_state")
        # Qualified helper disposes both pools and upgrades exact0030, not head.
        await p._upgrade(self)
        async with self.admin.connect() as connection:
            _require(await connection.scalar(q.sa.text("SELECT version_num FROM public.alembic_version")) == "0030",
                     "media_scan_fixture_state")
            _require(await q._fingerprints(connection, old_tables) == rows,
                     "media_scan_fixture_state")
            after = await p._function_bodies(connection)
            _require(all(after.get(name) == digest for name, digest in functions.items()),
                     "media_scan_fixture_state")
        self.domain, self.supervisor, self.host, self.registered = uuid4(), uuid4(), uuid4(), []
        _require(await p._supervisor(self, "media_process_domain_activate", expected=None, new=self.domain)
                 == {"activated": True, "domain_id": str(self.domain)}, "media_scan_fixture_state")
        self.owners = [await p._register(self), await p._register(self)]

    async def close(self, *, role_absent=False):
        """Return True only for complete local cleanup and confirmed DB absence.

        retain() or a missing explicit assertion causes only engine/control
        release, and False. A positive assertion is not trusted alone: role
        absence is independently queried. Unexpected backends are retained,
        never terminated. Root must settle its external store/SQL tasks first.
        """
        _require(type(role_absent) is bool)
        _require(not self.operation_pending, "media_scan_fixture_busy")
        if self._closed:
            return not self._retained and (self._dropped or not self._create_attempted)
        if not role_absent:
            self.retain("role_absence_unproven")
        task = asyncio.create_task(self._close_owned(role_absent), name="owned-scan-store-fixture-close")
        self._owned_task = task
        try:
            return await self._await_owned(task)
        finally:
            if task.done():
                self._owned_task = None

    async def _close_owned(self, role_absent):
        self._state = "closing"
        failed = False
        try:
            disposed = await asyncio.gather(*(engine.dispose() for engine in self._engines),
                                            return_exceptions=True)
            if any(isinstance(result, BaseException) for result in disposed):
                self.retain("engine_cleanup_failed")
                failed = True
            if self._create_attempted and not self._retained:
                if not self._created or self._database_oid is None or not self._marker_set:
                    self.retain("identity_unproven")
                else:
                    if self._control is None or self._control.is_closed():
                        await self._new_control()
                    await self._control_identity()
                    if await self._control.fetchval("SELECT count(*) FROM pg_roles WHERE rolname=$1",
                                                     SCANNER_ROLE) != 0 or not role_absent:
                        self.retain("role_absence_unproven")
                    elif self._check_record(await self._database_record()):
                        remaining = await self._control.fetchval(
                            "SELECT count(*) FROM pg_stat_activity WHERE datid=$1", self._database_oid)
                        if remaining != 0:
                            self.retain("backend_present")
                        else:
                            # Recheck identity immediately before the sole DROP.
                            # PostgreSQL rejects a newly arrived backend because
                            # there is deliberately no FORCE or termination.
                            record = await self._database_record()
                            if self._check_record(record) and not self._retained:
                                self._drop_sent = True
                                await self._control.execute('DROP DATABASE "' + self.database + '"')
                                self._dropped = True
                                _require(await self._database_record() is None, "media_scan_fixture_state")
            elif not self._create_attempted:
                # No CREATE was dispatched: no target resource existed for us.
                self._dropped = False
        except asyncio.CancelledError:
            self.retain("database_cleanup_unknown" if self._drop_sent else "cancelled")
            failed = True
        except Exception:
            self.retain("database_cleanup_unknown" if self._drop_sent else "cleanup_failed")
            failed = True
        control_closed = self._control is None
        if self._control is not None:
            try:
                await self._control.close(timeout=5)
                control_closed = self._control.is_closed()
                if not control_closed:
                    self.retain("control_cleanup_failed")
                    failed = True
            except BaseException:
                self.retain("control_cleanup_failed")
                failed = True
        self._closed = control_closed and not failed
        self._state = "retained" if self._retained else "closed" if self._closed else "failed"
        if failed:
            raise RetainedFixtureError("media_scan_fixture_cleanup_failed") from None
        return self._closed and not self._retained and (self._dropped or not self._create_attempted)
