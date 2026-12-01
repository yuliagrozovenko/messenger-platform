"""Pure exact-head routing with synthetic modules; no database or environment."""
from dataclasses import FrozenInstanceError
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


_PATH = Path(__file__).resolve().parents[1]/"scripts/storage_schema_dispatch.py"
_SPEC = importlib.util.spec_from_file_location("storage_schema_dispatch_tests", _PATH)
dispatch = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = dispatch
_SPEC.loader.exec_module(dispatch)


@pytest.fixture
def routing(monkeypatch):
    old = SimpleNamespace(TABLES=dispatch._OLD_TABLES, storage_protections=AsyncMock(name="old_catalog"),
        validate_storage_protections=Mock(name="old_validate"), verify_storage_resource_meter=AsyncMock(name="old_audit"))
    new = SimpleNamespace(TABLES=(*dispatch._OLD_TABLES, *dispatch._MEDIA_TABLES), PINS_APPROVED=True,
        storage_protections=AsyncMock(name="new_catalog"), validate_storage_protections=Mock(name="new_validate"),
        verify_media_storage_resource_meter=AsyncMock(name="new_audit"))
    modules = {"inbox_storage_check": old, "media_storage_0029_check": new}
    importer = Mock(side_effect=modules.__getitem__)
    monkeypatch.setattr(dispatch, "import_module", importer)
    return SimpleNamespace(old=old, new=new, importer=importer)


@pytest.mark.parametrize(("revision", "module_name", "count"), [
    ("0028", "inbox_storage_check", 4), ("0029", "media_storage_0029_check", 16),
])
def test_selects_one_exact_checker_without_running_it(routing, revision, module_name, count):
    selected = dispatch.select_storage_checker(revision, manifest_revision=revision)
    module = routing.old if revision == "0028" else routing.new
    routing.importer.assert_called_once_with(module_name)
    assert selected.schema_revision == revision and len(selected.protected_tables) == count
    assert selected.requires_readonly_snapshot is (revision == "0029")
    assert selected.collect is module.storage_protections and selected.validate is module.validate_storage_protections
    assert selected.verify_source is getattr(module, "verify_storage_resource_meter" if revision == "0028" else "verify_media_storage_resource_meter")
    for candidate in (routing.old, routing.new):
        candidate.storage_protections.assert_not_called()
        candidate.validate_storage_protections.assert_not_called()


@pytest.mark.parametrize("revision", [None, True, 28, b"0028", "", "0027", "0031", "head", " 0028", "0029\n", "００２９"])
def test_unknown_or_noncanonical_head_cannot_fall_through_to_any_checker(routing, revision):
    with pytest.raises(dispatch.StorageSchemaDispatchError, match="^storage_schema_revision_unsupported$"):
        dispatch.select_storage_checker(revision)
    routing.importer.assert_not_called()


@pytest.mark.parametrize(("actual", "manifest"), [("0028", "0029"), ("0029", "0028")])
def test_manifest_mismatch_fails_before_import(routing, actual, manifest):
    with pytest.raises(dispatch.StorageSchemaDispatchError, match="^storage_schema_revision_mismatch$"):
        dispatch.select_storage_checker(actual, manifest_revision=manifest)
    routing.importer.assert_not_called()


@pytest.mark.parametrize("manifest", [False, "head", "0029\n", "0031"])
def test_invalid_manifest_is_rejected_independently_of_valid_database_head(routing, manifest):
    with pytest.raises(dispatch.StorageSchemaDispatchError, match="^storage_schema_revision_unsupported$"):
        dispatch.select_storage_checker("0029", manifest_revision=manifest)
    routing.importer.assert_not_called()


@pytest.mark.parametrize("approved", [False, None, 1, "true"])
def test_unapproved0029_does_not_import_or_use0028(routing, approved):
    routing.new.PINS_APPROVED = approved
    with pytest.raises(dispatch.StorageSchemaDispatchError, match="^media_catalog_pins_not_approved$"):
        dispatch.select_storage_checker("0029")
    routing.importer.assert_called_once_with("media_storage_0029_check")
    routing.old.storage_protections.assert_not_called()
    routing.old.verify_storage_resource_meter.assert_not_called()


def test_unapproved_new_pins_do_not_break_unchanged0028_checkpoint(routing):
    routing.new.PINS_APPROVED = False
    selected = dispatch.select_storage_checker("0028")
    routing.importer.assert_called_once_with("inbox_storage_check")
    assert selected.verify_source is routing.old.verify_storage_resource_meter


def test_missing0029_module_is_private_failure_with_no_retry(routing):
    routing.importer.side_effect = ImportError("synthetic private import detail")
    with pytest.raises(dispatch.StorageSchemaDispatchError) as error:
        dispatch.select_storage_checker("0029")
    assert str(error.value) == "storage_schema_checker_unavailable"
    assert error.value.__cause__ is None and error.value.__suppress_context__
    routing.importer.assert_called_once_with("media_storage_0029_check")


@pytest.mark.parametrize("mutation", ["wrong_tables", "missing_collect", "invalid_validate", "missing_audit"])
def test_incomplete0029_interface_cannot_be_treated_as_legacy(routing, mutation):
    if mutation == "wrong_tables":
        routing.new.TABLES = routing.old.TABLES
    elif mutation == "missing_collect":
        del routing.new.storage_protections
    elif mutation == "invalid_validate":
        routing.new.validate_storage_protections = False
    else:
        del routing.new.verify_media_storage_resource_meter
    with pytest.raises(dispatch.StorageSchemaDispatchError, match="^storage_schema_checker_interface_invalid$"):
        dispatch.select_storage_checker("0029")
    routing.importer.assert_called_once_with("media_storage_0029_check")


@pytest.mark.asyncio
async def test_checker_rejection_propagates_without_legacy_retry(routing):
    failure = ValueError("synthetic catalog rejection")
    routing.new.storage_protections.side_effect = failure
    selected = dispatch.select_storage_checker("0029", manifest_revision="0029")
    with pytest.raises(ValueError) as error:
        await selected.collect(object(), ["synthetic_runtime"])
    assert error.value is failure
    routing.old.storage_protections.assert_not_called()
    routing.importer.assert_called_once_with("media_storage_0029_check")


def test_adapter_is_immutable_and_does_not_repr_private_callbacks(routing):
    selected = dispatch.select_storage_checker("0029")
    with pytest.raises(FrozenInstanceError):
        selected.schema_revision = "0028"
    assert "new_catalog" not in repr(selected) and "AsyncMock" not in repr(selected)
