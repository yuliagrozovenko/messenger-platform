"""Frozen schema-only policy packaging; no ignored evidence or application SQL."""
import ast
import hashlib
from pathlib import Path

import pytest

from messenger_platform_api._media_scan_previous import checks, validate_0030

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "apps/api/messenger_platform_api/_media_scan_previous"
ORIGINS = {
    "0028": ("inbox_storage_0028_catalog.py", "79368d8eb6bfeb13b589b8cfcb5aeec00051dc775b77f1961416fb02e1a86616"),
    "0029": ("media_storage_0029_catalog.py", "d71fd8f03d9623f386f75cc73ec917fd69aed34d46fba2a6177882426a1d6401"),
    "0030": ("media_process_0030_catalog.py", "7ea7bc38e603c788cb5f9c39db10cb3a73bc3c13cab73210a55c40bb8103744b"),
}


@pytest.mark.parametrize("version", ORIGINS)
def test_literal_catalogues_preserve_reviewed_lf_source_bytes(version):
    filename, expected = ORIGINS[version]
    # .gitattributes stores LF. The reviewed0029 working source contains6794
    # CRLFs; normalize only source line endings, preserving literal contents
    # and every other byte. A fresh checkout must pass the same source guard.
    origin = (ROOT / "scripts" / filename).read_bytes().replace(b"\r\n", b"\n")
    packaged = (PACKAGE / ("catalog_" + version + ".py")).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(origin).hexdigest() == hashlib.sha256(packaged).hexdigest() == expected
    assert packaged == origin


def test_complete_frozen_sync_validator_ast_only_changes_catalogue_import_paths():
    original = (ROOT / "scripts/media_process_0030_check.py").read_bytes()
    assert hashlib.sha256(original).hexdigest() == "cf17662b1284f80d067650e3cd6a6da446db3f6bbef6a286ccc8d519ba7c2ee0"
    old = ast.parse(original.decode("utf-8"))
    new = ast.parse((PACKAGE / "validate_0030.py").read_text(encoding="utf-8"))
    # Prefix ends before the first async collector. Constants, class, docstring
    # and all seventeen pure functions remain exact. No live collector proxy.
    prefix = old.body[:next(i for i, node in enumerate(old.body) if isinstance(node, ast.AsyncFunctionDef))]
    for node in prefix:
        if isinstance(node, ast.ImportFrom):
            mapping = {"inbox_storage_0028_catalog": "catalog_0028", "media_storage_0029_catalog": "catalog_0029",
                "media_process_0030_catalog": "catalog_0030"}
            assert node.module in mapping
            node.module, node.level = mapping[node.module], 1
    assert [ast.dump(node) for node in prefix] == [ast.dump(node) for node in new.body]
    assert sum(isinstance(node, ast.FunctionDef) for node in new.body) == 17
    assert validate_0030.PINS_APPROVED is True


def test_bounded_boolean_parser_functions_preserve_frozen_ast():
    old = ast.parse((ROOT / "scripts/backup_restore_check.py").read_text(encoding="utf-8"))
    new = ast.parse((PACKAGE / "checks.py").read_text(encoding="utf-8"))
    names = {"_boolean_parts", "canonical_check_definition"}
    originals = {node.name: ast.dump(node) for node in old.body if isinstance(node, ast.FunctionDef) and node.name in names}
    packaged = {node.name: ast.dump(node) for node in new.body if isinstance(node, ast.FunctionDef)}
    assert originals == packaged and set(packaged) == names


def test_normalizer_flattens_associative_nodes_and_preserves_mixed_precedence():
    normalize = checks.canonical_check_definition
    assert normalize("CHECK ((a AND b) AND c)") == normalize("CHECK (a AND b AND c)")
    assert normalize("CHECK (a OR (b OR c))") == normalize("CHECK (a OR b OR c)")
    assert normalize("CHECK ((a OR b) AND c)") != normalize("CHECK (a OR (b AND c))")
    assert normalize("CHECK (name = 'A AND (B OR C)' AND ok)") != normalize("CHECK (name = 'A' AND (B OR C) AND ok)")
    for definition in ("CHECK (CASE WHEN a THEN b ELSE c END)", "CHECK (value = E'x')", "UNSUPPORTED", "CHECK ((a AND b)"):
        assert normalize(definition) == definition


def test_packaged_validator_keeps_actual_head_and_approval_gate():
    groups = """schema_head tables functions triggers policies constraints indexes columns privileges
    column_privileges function_privileges role_state function_acls table_acls column_acls default_acls
    schema_acls nonpublic_owner_acls principal_table_privileges principal_column_privileges
    principal_function_privileges principal_schema_privileges principal_default_acls principal_object_acls
    principal_ownership revision_protections table_storage parameter_acls ownership_boundary
    principal_sequence_privileges principal_extra_acls""".split()
    actual = {group: [] for group in groups}
    actual["schema_head"] = "0031"
    with pytest.raises(validate_0030.StorageValidationError) as caught:
        validate_0030.validate_storage_protections(actual, "synthetic_admin",
            ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress"),
            normalize_check=checks.canonical_check_definition)
    assert caught.value.args == ("media_catalog_shape",)


def test_closed_literal_pin_gate_is_checked_before_any_actual_catalogue(monkeypatch):
    monkeypatch.setattr(validate_0030, "PINS_APPROVED", False)
    with pytest.raises(validate_0030.StorageValidationError) as caught:
        validate_0030.validate_storage_protections(None, "synthetic_admin", (), normalize_check=None)
    assert caught.value.args == ("media_process_catalog_pins_not_approved",)
