"""Actual0030 backup routing on two separately owned marked scratch clones.

Real approved catalogues and SQL source checks are never replaced. These gates
cover snapshot/preservation routing and ordinary-to-paid rollback routing only.
The small fixture lacks the full financial/realtime dataset required for all five
restore callbacks. No encrypted artifact, HTTP session, native death, operational
restore or scanner readiness is qualified here. All actors/events are synthetic.
"""
from __future__ import annotations

import asyncio
import importlib
import sys
from uuid import uuid4

import asyncpg
import pytest
import sqlalchemy as sa

from messenger_platform_api import (
    conversation_models as conversations, inbox_collaboration_models as inbox, models,
)
from messenger_platform_api.inbox_realtime import _lock_feed_budget
from test_billing_payment_migration import ROOT, _scope
from test_media_process_metadata import _snapshot
from test_media_process_restore_probe import (
    ROLES, _ObservedConnection, _owned_driver, _seed_retained_paid_note,
)
from test_media_process_source import _positive_historical_source, backup
from test_media_process_storage import (
    process_scratch as process_scratch, quarantine_scratch as quarantine_scratch,
)


_PROCESS = ('media_process_domain', 'media_process_owners', 'media_receive_ownership')


@pytest.fixture
def actual_catalogue():
    scripts = str(ROOT / 'scripts')
    sys.path.insert(0, scripts)
    try:
        catalogue = importlib.import_module('media_process_0030_check')
        source = importlib.import_module('media_process_0030_source')
        assert catalogue.PINS_APPROVED is True and source.catalog.PINS_APPROVED is True
        yield catalogue
    finally:
        sys.path.remove(scripts)


async def _seed_required_sources(fixture):
    await _positive_historical_source(fixture)
    historical = await _snapshot(fixture)
    revision, note_revision = await _seed_retained_paid_note(fixture)
    tenant = revision['tenant_id']
    # The ordinary backup phase requires retained immutable mention evidence.
    # Charge its real counter through the narrow RPC, retaining every FK/guard.
    async with _scope(fixture.runtime, tenant=tenant) as session:
        await session.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await session.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        await session.execute(sa.select(models.accounts.c.id).where(models.accounts.c.tenant_id == tenant,
            models.accounts.c.id == revision['account_id']).with_for_update(key_share=True))
        await session.execute(sa.select(conversations.conversations.c.id).where(
            conversations.conversations.c.tenant_id == tenant,
            conversations.conversations.c.id == revision['conversation_id']).with_for_update())
        member = (await session.execute(sa.select(models.memberships).where(models.memberships.c.tenant_id == tenant,
            models.memberships.c.id == revision['actor_membership_id']).with_for_update(read=True))).mappings().one()
        assert member['revoked_at'] is None and member['user_id'] == revision['actor_user_id']
        note = (await session.execute(sa.select(inbox.note_revisions.c.note_id, inbox.note_revisions.c.version)
            .where(inbox.note_revisions.c.id == note_revision, inbox.note_revisions.c.tenant_id == tenant))).one()
        await session.execute(sa.text('SELECT * FROM public.inbox_storage_prepare(:tenant)'), {'tenant': tenant})
        await session.execute(sa.text('SELECT * FROM public.inbox_storage_charge(:tenant,0,0,0,1)'), {'tenant': tenant})
        await session.execute(inbox.note_mentions.insert().values(id=uuid4(), tenant_id=tenant,
            account_id=revision['account_id'], conversation_id=revision['conversation_id'], note_id=note.note_id,
            version=note.version, target_membership_id=member['id'], target_membership_generation=member['access_generation'],
            target_user_id=member['user_id'], synthetic=True))
        await session.execute(sa.text('SET CONSTRAINTS ALL IMMEDIATE'))
    # Preservation invokes the real realtime meter, which requires a budget row.
    # The production initializer creates an honest zero-occupancy budget; no
    # stream/event/connection/presence or nonempty realtime proof is invented.
    async with _scope(fixture.runtime, tenant=tenant) as session:
        await session.execute(sa.text("SET LOCAL statement_timeout='5s'"))
        await session.execute(sa.text("SET LOCAL lock_timeout='1s'"))
        await _lock_feed_budget(session, tenant)
    before = await _snapshot(fixture)
    assert before['head'] == '0030' and len(before['rows']) == 98
    assert {table: before['rows'][table] for table in _PROCESS} == {
        table: historical['rows'][table] for table in _PROCESS}
    return before, note_revision


async def collect_snapshot(driver, catalogue):
    """Assemble a real saved manifest inside the caller's RO RR snapshot."""
    assert driver.is_in_transaction() is True
    assert await driver.fetchval('SHOW transaction_read_only') == 'on'
    assert await driver.fetchval('SHOW transaction_isolation') == 'repeatable read'
    counts = await backup.counts(driver)
    assert len(counts) == 98 and all(counts.get(table, 0) > 0 for table in catalogue.TABLES)
    checker, storage = await backup.verify_storage_snapshot(driver, ROLES, counts)
    assert checker.schema_revision == '0030' and checker.protected_tables == catalogue.TABLES
    assert len(checker.protected_tables) == 19 and checker.requires_readonly_snapshot is True
    administrator = await driver.fetchval('SELECT current_user')
    financial = await backup.financial_protections(driver)
    backup.validate_financial_protections(financial, administrator, ROLES)
    collaboration = await backup.collaboration_protections(driver, ROLES)
    backup.validate_collaboration_protections(collaboration, administrator, ROLES, storage_authority=True)
    realtime = await backup.realtime_protections(driver, ROLES)
    backup.validate_realtime_protections(realtime, administrator, ROLES)
    await backup.verify_realtime_resource_meter(driver)
    return {'schema_revision': '0030', 'table_counts': counts,
        'table_fingerprints': await backup.fingerprints(driver, counts),
        'payment_protections': await backup.payment_protections(driver),
        'payment_scope_counts': await backup.payment_scope_counts(driver),
        'financial_protections': financial, 'collaboration_protections': collaboration,
        'realtime_protections': realtime, 'storage_protections': storage}


async def _preservation(driver, expected):
    async with driver.transaction(isolation='repeatable_read', readonly=True):
        checker = await backup.verify_snapshot_preservation(driver, ROLES, expected, exact_catalogs=True)
        assert checker.schema_revision == '0030' and len(checker.protected_tables) == 19
    assert driver.is_in_transaction() is False


class _ObservedTransaction:
    """Forward real transactions; record only acknowledgement order and phase."""

    def __init__(self, owner, transaction, phase):
        self.owner, self.transaction, self.phase = owner, transaction, phase

    async def _started(self):
        if self.phase == 'paid':
            assert self.owner.ordinary_rollbacks == 1
            self.owner.paid_starts += 1
        self.owner.events.append(('start', self.phase))

    async def start(self):
        result = await self.transaction.start()
        await self._started()
        return result

    async def rollback(self):
        result = await self.transaction.rollback()
        self.owner.events.append(('rollback', self.phase))
        if self.phase == 'ordinary':
            assert self.owner.driver.is_in_transaction() is False
            self.owner.ordinary_rollbacks += 1
        return result

    async def __aenter__(self):
        result = await self.transaction.__aenter__()
        await self._started()
        return result

    async def __aexit__(self, *error):
        result = await self.transaction.__aexit__(*error)
        self.owner.events.append(('exit', self.phase))
        return result


class _ObservedRoutingConnection(_ObservedConnection):
    def __init__(self, driver):
        super().__init__(driver)
        self.events, self.ordinary_rollbacks, self.paid_starts = [], 0, 0
        self.ordinary_runtime_purge_denials = 0

    def transaction(self, **options):
        if self.driver.is_in_transaction():
            phase = 'savepoint'
        elif not options:
            phase = 'ordinary'
        elif options.get('readonly') is not True:
            phase = 'paid'
        else:
            phase = 'readonly'
        return _ObservedTransaction(self, self.driver.transaction(**options), phase)

    async def fetchrow(self, statement, *arguments):
        try:
            return await super().fetchrow(statement, *arguments)
        except asyncpg.InsufficientPrivilegeError:
            if statement == 'SELECT * FROM public.inbox_purge_expired($1,1)':
                self.ordinary_runtime_purge_denials += 1
            raise


async def _actual_storage(fixture, catalogue):
    before, _ = await _seed_required_sources(fixture)
    try:
        async with _owned_driver(fixture) as driver:
            async with driver.transaction(isolation='repeatable_read', readonly=True):
                expected = await collect_snapshot(driver, catalogue)
            await _preservation(driver, expected)
            async with driver.transaction(isolation='repeatable_read', readonly=True):
                checker, raw = await backup.verify_storage_snapshot(driver, ROLES, expected['table_counts'],
                    manifest_revision=expected['schema_revision'], saved=expected['storage_protections'])
                assert checker.schema_revision == '0030' and raw == expected['storage_protections']
            await _preservation(driver, expected)
    finally:
        assert await _snapshot(fixture) == before, 'media_process_backup_storage_all98_changed'


async def _actual_rollback(fixture, catalogue):
    before, note_revision = await _seed_required_sources(fixture)
    try:
        async with _owned_driver(fixture) as driver:
            async with driver.transaction(isolation='repeatable_read', readonly=True):
                expected = await collect_snapshot(driver, catalogue)
            await _preservation(driver, expected)
            observed = _ObservedRoutingConnection(driver)
            await backup.verify_collaboration_rollback_probes(observed, ROLES[0], schema_revision='0030', restricted_roles=ROLES)
            assert driver.is_in_transaction() is False
            assert observed.ordinary_rollbacks == 1 and observed.paid_starts == 1
            assert observed.events.index(('rollback', 'ordinary')) < observed.events.index(('start', 'paid'))
            assert observed.ordinary_runtime_purge_denials == 1 and observed.runtime_purge_denials == 1
            assert len(observed.purges) == 2 and observed.purges[0][0] >= 1 and observed.purges[0][1] > 0
            assert observed.purges[1] == (0, 0)
            for states in observed.protected.values():
                assert len(states) >= 6 and all(value == states[0] for value in states)
            assert all(int(value) > 0 for value in observed.protected['media'][0][2:])
            assert await driver.fetchval('SELECT EXISTS(SELECT 1 FROM public.inbox_note_revisions WHERE id=$1 '
                'AND body IS NOT NULL AND body_purged_at IS NULL)', note_revision) is True
            await _preservation(driver, expected)
    finally:
        assert await _snapshot(fixture) == before, 'media_process_backup_rollback_all98_changed'


async def test_actual0030_backup_storage_capture_and_saved_manifest_preserve_all98_and_five_catalogues(
        process_scratch, actual_catalogue):
    try:
        await _actual_storage(process_scratch, actual_catalogue)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise AssertionError('media_process_backup_storage_actual_gate_failed') from None


async def test_actual0030_backup_ordinary_rollback_precedes_paid_purge_and_preserves_all98_and_five_catalogues(
        process_scratch, actual_catalogue):
    try:
        await _actual_rollback(process_scratch, actual_catalogue)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise AssertionError('media_process_backup_rollback_actual_gate_failed') from None
