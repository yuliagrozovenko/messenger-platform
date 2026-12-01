"""Exact0028/0029/0030 storage-checker selection for backup/restore controllers.

The caller reads and validates the source/restore head and supplies that exact
revision; a manifest comparison is explicit. Unknown revisions, missing modules,
unapproved0029/0030 pins and incompatible checker interfaces fail closed. No exception
selects an older checker. Imports execute no DDL, connection or environment reads.

This module does not authorize a database target, run migrations, project a0029
catalogue into0028, or replace Python Inbox reconstruction and rollback probes.
The unchanged0028 source audit has its original signature/zero-media premise;
the0029 audit accepts require_nonempty and needs a caller-owned read-only stable
snapshot.0030 uses its own catalogue module and separate source auditor, also
inside a caller-owned stable read-only snapshot. Controllers preserve each contract.
"""
from dataclasses import dataclass, field
from importlib import import_module
from typing import Callable


__all__ = ["StorageSchemaDispatchError", "StorageSchemaChecker", "select_storage_checker"]

_OLD_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges", "storage_cleanup_transitions")
_MEDIA_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots", "media_storage_admissions",
    "media_storage_allocations", "media_storage_measurements", "media_source_usage", "media_tenant_usage",
    "media_account_usage", "media_receive_controls", "media_receive_sessions")
_PROCESS_TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
_CHECKERS = {
    "0028": ("inbox_storage_check", _OLD_TABLES, "verify_storage_resource_meter"),
    "0029": ("media_storage_0029_check", (*_OLD_TABLES, *_MEDIA_TABLES), "verify_media_storage_resource_meter"),
    "0030": ("media_process_0030_check", (*_OLD_TABLES, *_MEDIA_TABLES, *_PROCESS_TABLES),
        "verify_media_process_storage_resource_meter"),
}


class StorageSchemaDispatchError(ValueError):
    """Fixed diagnostics never contain a supplied revision or import error."""


@dataclass(frozen=True)
class StorageSchemaChecker:
    """Immutable callbacks for one exact schema; none are executed by selection."""

    schema_revision: str
    protected_tables: tuple[str, ...]
    requires_readonly_snapshot: bool
    collect: Callable = field(repr=False)
    validate: Callable = field(repr=False)
    verify_source: Callable = field(repr=False)


def _revision(value):
    if type(value) is not str or value not in _CHECKERS:
        raise StorageSchemaDispatchError("storage_schema_revision_unsupported")
    return value


def select_storage_checker(schema_revision, *, manifest_revision=None):
    """Select only an exact supported head, optionally bound to a manifest head.

    ``None`` means no manifest was supplied during source capture. Restore callers
    must supply the validated manifest revision; differing/unknown revisions are
    rejected before importing any checker. The0029/0030 approval flag must be actual
    True, and that checker independently rechecks approval when it runs.
    """
    revision = _revision(schema_revision)
    if manifest_revision is not None and _revision(manifest_revision) != revision:
        raise StorageSchemaDispatchError("storage_schema_revision_mismatch")
    module_name, tables, audit_name = _CHECKERS[revision]
    try:
        module = import_module(module_name)
    except ImportError:
        raise StorageSchemaDispatchError("storage_schema_checker_unavailable") from None
    if revision == "0029" and getattr(module, "PINS_APPROVED", None) is not True:
        raise StorageSchemaDispatchError("media_catalog_pins_not_approved")
    if revision == "0030" and getattr(module, "PINS_APPROVED", None) is not True:
        raise StorageSchemaDispatchError("media_process_catalog_pins_not_approved")
    audit_module = module
    if revision == "0030":
        try:
            audit_module = import_module("media_process_0030_source")
        except ImportError:
            raise StorageSchemaDispatchError("storage_schema_checker_unavailable") from None
    collect = getattr(module, "storage_protections", None)
    validate = getattr(module, "validate_storage_protections", None)
    verify = getattr(audit_module, audit_name, None)
    if (getattr(module, "TABLES", None) != tables
            or not all(callable(callback) for callback in (collect, validate, verify))):
        raise StorageSchemaDispatchError("storage_schema_checker_interface_invalid")
    return StorageSchemaChecker(revision, tables, revision in {"0029", "0030"}, collect, validate, verify)
