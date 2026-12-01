"""Read-only0030 restore snapshot qualification, separate from readiness.

The caller authorizes the target/marker and owns one stable READ ONLY RR or
serializable transaction. It supplies the full independent, head-free Inbox
reconstructor, such as verify_collaboration_resource_meter. A legacy public
0029 wrapper is not a suitable callback. No transaction, connection, role,
environment, file, key, domain activation or recovery operation is owned here.

Historical recovery database OID/name, dead owners and held bindings are source
evidence. Successful structural qualification never makes a restored copy ready
or proves any process dead. Paid cleanup/purge rollback probes, complete saved
row/catalog comparison and encrypted restoration remain separate caller gates.
"""
from __future__ import annotations

import re

import media_process_0030_check as catalogue
import media_process_0030_source as source


__all__ = ['StorageRestore0030Error', 'verify_storage_snapshot_0030']

_CATALOG_COUNTS = ('tables', 'functions', 'triggers', 'policies', 'constraints', 'indexes', 'columns')
_SOURCE_FIELDS = frozenset({'schema_head', 'objects_checked', 'canonical_policy',
    'process_owners_checked', 'receive_bindings_checked', 'recovery_domains_checked'})
_RESERVED_ROLES = frozenset({'messenger_inbox_maintenance', 'messenger_inbox_realtime_maintenance',
    'messenger_media_storage_owner', 'messenger_media_maintenance', 'messenger_media_supervisor'})
_TRANSACTION_IDENTITY = """SELECT pg_catalog.pg_backend_pid() AS backend_pid,
    current_user::text AS administrator,l.virtualtransaction::text AS virtual_transaction
    FROM pg_catalog.pg_locks l WHERE l.pid=pg_catalog.pg_backend_pid()
    AND l.locktype='virtualxid' AND l.mode='ExclusiveLock' AND l.granted
    AND l.virtualxid=l.virtualtransaction"""


class StorageRestore0030Error(ValueError):
    """Fixed private codes only; no SQL, connection, row or callback details."""


def _require(condition, code):
    if condition is not True:
        raise StorageRestore0030Error(code)


def _arguments(reconstruct_source, manifest_revision, administrator, restricted_roles, normalize_check,
        require_nonempty, require_ownership_nonempty, maintenance_login):
    _require(__debug__, 'media_process_restore_checks_disabled')
    _require(type(manifest_revision) is str and manifest_revision == '0030', 'media_process_restore_schema_revision')
    _require(type(require_nonempty) is bool and type(require_ownership_nonempty) is bool
        and type(maintenance_login) is bool and callable(reconstruct_source) and callable(normalize_check),
        'media_process_restore_arguments_invalid')
    _require(type(restricted_roles) in (list, tuple) and len(restricted_roles) == 4
        and all(type(role) is str and re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', role) for role in restricted_roles),
        'media_process_restore_arguments_invalid')
    roles = tuple(restricted_roles)
    _require(roles[0] == 'messenger_runtime' and len(set(roles)) == 4 and not set(roles) & _RESERVED_ROLES,
        'media_process_restore_arguments_invalid')
    _require(type(administrator) is str and administrator != '' and '\0' not in administrator
        and administrator not in {*roles, *_RESERVED_ROLES}, 'media_process_restore_arguments_invalid')
    try:
        _require(len(administrator.encode('utf-8')) <= 63, 'media_process_restore_arguments_invalid')
    except UnicodeError:
        raise StorageRestore0030Error('media_process_restore_arguments_invalid') from None
    return roles


async def _snapshot_identity(connection, administrator):
    _require(connection.is_in_transaction() is True, 'media_process_restore_snapshot_required')
    _require(await connection.fetchval('SHOW transaction_isolation') in {'repeatable read', 'serializable'}
        and await connection.fetchval('SHOW transaction_read_only') == 'on', 'media_process_restore_snapshot_required')
    heads = await connection.fetch('SELECT version_num FROM public.alembic_version ORDER BY version_num')
    _require(len(heads) == 1 and type(heads[0]['version_num']) is str and heads[0]['version_num'] == '0030',
        'media_process_restore_schema_revision')
    rows = await connection.fetch(_TRANSACTION_IDENTITY)
    _require(len(rows) == 1, 'media_process_restore_snapshot_identity')
    row = rows[0]
    _require(type(row['backend_pid']) is int and row['backend_pid'] > 0
        and type(row['virtual_transaction']) is str
        and re.fullmatch(r'[0-9]+/[0-9]+', row['virtual_transaction']) is not None
        and row['administrator'] == administrator, 'media_process_restore_snapshot_identity')
    # This read observes the caller's existing virtual transaction. It neither
    # assigns a transaction xid nor acquires an application/process row lock.
    return row['backend_pid'], row['virtual_transaction'], row['administrator']


def _catalogue_counts(result, maintenance_login):
    _require(type(result) is dict and set(result) == {*_CATALOG_COUNTS, 'schema_head',
        'maintenance_login', 'supervisor_login'} and result['schema_head'] == '0030',
        'media_process_restore_catalogue_result')
    _require(result['maintenance_login'] is maintenance_login and result['supervisor_login'] is False
        and all(type(result[name]) is int and result[name] > 0 for name in _CATALOG_COUNTS),
        'media_process_restore_catalogue_result')
    return {'catalog_' + name + '_checked': result[name] for name in _CATALOG_COUNTS}


def _source_counts(result, require_nonempty, require_ownership_nonempty):
    _require(type(result) is dict and set(result) == _SOURCE_FIELDS and result['schema_head'] == '0030'
        and all(type(result[name]) is int and result[name] >= 0 for name in _SOURCE_FIELDS - {'schema_head'})
        and result['canonical_policy'] == 1 and result['recovery_domains_checked'] == 1,
        'media_process_restore_source_result')
    _require(not require_nonempty or result['objects_checked'] > 0, 'media_process_restore_nonempty_required')
    _require(not require_ownership_nonempty or (
        result['process_owners_checked'] > 0 and result['receive_bindings_checked'] > 0),
        'media_process_restore_ownership_nonempty_required')
    return dict(result)


async def verify_storage_snapshot_0030(connection, reconstruct_source, *, manifest_revision, administrator,
        restricted_roles, normalize_check, require_nonempty, require_ownership_nonempty, maintenance_login=False):
    """Qualify exact0030 catalogue, full Inbox and media/ownership in one snapshot.

    Both nonempty flags are mandatory actual bools. ``require_nonempty`` applies
    to retained media objects. ``require_ownership_nonempty`` additionally needs
    owners and bindings: full restore qualification must explicitly enable it;
    a structural source check may explicitly disable it. Neither flag changes
    historical state or supplies operational restore authorization.

    The complete Inbox callback must return None on success and preserve the
    caller transaction. Nested savepoints are permitted. A backend/virtual-xid
    witness rejects a callback that ends/reopens the original transaction even
    if the new transaction has the same isolation, read-only mode and head.
    Only counts/policy/head leave this function. Original timeout/cancellation
    propagate; all other failure channels use fixed private diagnostics.
    """
    try:
        roles = _arguments(reconstruct_source, manifest_revision, administrator, restricted_roles, normalize_check,
            require_nonempty, require_ownership_nonempty, maintenance_login)
        _require(catalogue.PINS_APPROVED is True, 'media_process_catalog_pins_not_approved')
        identity = await _snapshot_identity(connection, administrator)
        captured = await catalogue.storage_protections(connection, roles)
        checked = catalogue.validate_storage_protections(captured, administrator, roles,
            normalize_check=normalize_check, maintenance_login=maintenance_login)
        catalogue_counts = _catalogue_counts(checked, maintenance_login)
        try:
            reconstructed = await reconstruct_source(connection)
        except TimeoutError:
            raise
        except Exception:
            raise StorageRestore0030Error('media_process_restore_inbox_source_invalid') from None
        _require(reconstructed is None, 'media_process_restore_inbox_source_result')
        _require(await _snapshot_identity(connection, administrator) == identity,
            'media_process_restore_snapshot_changed')
        audited = await source.verify_media_process_storage_resource_meter(connection, require_nonempty=require_nonempty)
        result = _source_counts(audited, require_nonempty, require_ownership_nonempty)
        _require(await _snapshot_identity(connection, administrator) == identity,
            'media_process_restore_snapshot_changed')
        return {**result, **catalogue_counts}
    except StorageRestore0030Error:
        raise
    except TimeoutError:
        raise
    except catalogue.StorageValidationError:
        raise StorageRestore0030Error('media_process_restore_catalogue_invalid') from None
    except source.SourceValidationError:
        raise StorageRestore0030Error('media_process_restore_source_invalid') from None
    except Exception:
        raise StorageRestore0030Error('media_process_restore_unavailable') from None
