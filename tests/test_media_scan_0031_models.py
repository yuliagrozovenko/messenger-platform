"""Pure0031 metadata composition controls against the independent catalogue.

Columns, non-CHECK constraints and physical-index shapes come from the pinned
independent PostgreSQL18 capture. CHECK names come from that capture; CHECK text
is compared with the authority SQL, without pretending to reproduce PostgreSQL
expression rewriting. This is not an actual migrate --check or security audit.
"""
from __future__ import annotations

import builtins
import gzip
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


_ROOT = Path(__file__).resolve().parents[1]
_MODULE = _ROOT / "apps/api/messenger_platform_api/_media_scan_0031/models.py"
_PACKAGE = _ROOT / "apps/api/messenger_platform_api"
_TABLES = {
    "media_scan_controls", "media_scan_claims", "media_scan_structural_results",
    "media_scan_antivirus_results", "media_scan_projections",
}
_GZIP_SHA = "bb1cf39a131e19803ad592ec61c37e99e0fd7affdd5a213e11b85a5f97a6e054"
_JSON_SHA = "5f1732a131a562b81481201cbb50d88c9c7696339bd906f95b7dd35328188282"
_DIALECT = postgresql.dialect()


def _load_draft():
    spec = importlib.util.spec_from_file_location("_scanner_models_" + uuid4().hex, _MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def draft():
    return _load_draft()


@pytest.fixture(scope="module")
def previous():
    namespace = "_scanner_previous_metadata_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(namespace, _PACKAGE / "__init__.py",
        submodule_search_locations=[str(_PACKAGE)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[namespace] = package
    try:
        spec.loader.exec_module(package)
        schema = importlib.import_module(namespace + ".schema")
        yield SimpleNamespace(schema=schema,
            tenant=importlib.import_module(namespace + ".models"),
            identity=importlib.import_module(namespace + ".identity_models"))
    finally:
        for name in tuple(sys.modules):
            if name == namespace or name.startswith(namespace + "."):
                sys.modules.pop(name, None)


@pytest.fixture(scope="module")
def capture():
    raw = (_ROOT / "tests/fixtures/media_scan_0031_local_catalogue.json.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == _GZIP_SHA
    expanded = gzip.decompress(raw)
    assert len(expanded) == 6772558 and hashlib.sha256(expanded).hexdigest() == _JSON_SHA
    document = json.loads(expanded)
    assert document["format_version"] == 1
    assert document["source_capture_sha256"] == "329da06a0a6fc2c0031f308d45eac38d8a103f6b3b41a74131329093b99ac0af"
    return document["local"]


def _clone(metadata):
    result = sa.MetaData()
    for table in metadata.tables.values():
        table.to_metadata(result)
    return result


def _table_shape(table):
    # to_metadata can recreate set-held constraints in a different declaration
    # order. Compare ordered columns and sorted constraint/index DDL, not an
    # incidental CREATE TABLE constraint order. Compilation must not disable a
    # constraint's later CREATE TABLE emission as AddConstraint normally can.
    return (
        tuple(str(sa.schema.CreateColumn(column).compile(dialect=_DIALECT)) for column in table.c),
        tuple(sorted(_tokens(str(sa.schema.AddConstraint(constraint,
            isolate_from_table=False).compile(dialect=_DIALECT))) for constraint in table.constraints)),
        tuple(sorted(_tokens(str(sa.schema.CreateIndex(index).compile(dialect=_DIALECT)))
            for index in table.indexes)),
    )


def _shape(metadata):
    return {name: _table_shape(table) for name, table in metadata.tables.items()}


def _tokens(text):
    # Preserve quoted literal contents; only irrelevant inter-token spaces go.
    return tuple(re.findall(r"'(?:''|[^'])*'|[A-Za-z_][A-Za-z0-9_]*|[0-9]+|<>|<=|>=|::|[^\s]", text))


def test_import_creates_no_tables_engines_or_application_imports(monkeypatch):
    original_import = builtins.__import__

    def closed_import(name, *args, **kwargs):
        if name == "messenger_platform_api" or name.startswith("messenger_platform_api."):
            raise AssertionError("draft_imported_application_registry")
        return original_import(name, *args, **kwargs)

    def forbidden(*args, **kwargs):
        raise AssertionError("draft_import_created_resource")

    monkeypatch.setattr(builtins, "__import__", closed_import)
    monkeypatch.setattr(sa, "Table", forbidden)
    monkeypatch.setattr(sa, "MetaData", forbidden)
    monkeypatch.setattr(sa, "create_engine", forbidden)
    module = _load_draft()
    assert set(module.TABLE_NAMES) == _TABLES
    assert callable(module.compose_scanner_metadata)


def test_complete_previous_registry_is_copied_without_global_registration(draft, previous):
    source = previous.schema.metadata
    before = _shape(source)
    original_tables = dict(source.tables)
    tenant_names = set(previous.tenant.metadata.tables)
    identity_names = set(previous.identity.metadata.tables)
    assert len(source.tables) == 97 and not _TABLES & set(source.tables)
    combined = draft.compose_scanner_metadata(source)
    second = draft.compose_scanner_metadata(source)
    assert combined is not source and second is not source and second is not combined
    assert len(combined.tables) == len(second.tables) == 102
    assert set(combined.tables) == set(source.tables) | _TABLES
    assert dict(source.tables) == original_tables and _shape(source) == before
    assert set(previous.tenant.metadata.tables) == tenant_names
    assert set(previous.identity.metadata.tables) == identity_names
    assert not _TABLES & (tenant_names | identity_names)
    for name, table in source.tables.items():
        copied = combined.tables[name]
        assert copied is not table and copied is not second.tables[name]
        assert _table_shape(copied) == before[name]
        assert all(copied.c[column.name] is not column for column in table.c)
    for table in combined.tables.values():
        assert table.metadata is combined and table.schema is None
        for foreign_key in table.foreign_keys:
            assert foreign_key.column.table.metadata is combined


def test_all_76_columns_match_independent_capture_order_type_nullability_and_absence_of_defaults(
        draft, previous, capture):
    combined = draft.compose_scanner_metadata(previous.schema.metadata)
    rows = [row for row in capture["columns"] if row["relname"] in _TABLES]
    assert len(rows) == 76 and sum(not row["attnotnull"] for row in rows) == 4
    for name in sorted(_TABLES):
        expected = sorted((row for row in rows if row["relname"] == name), key=lambda row: row["attnum"])
        table = combined.tables[name]
        assert [column.name for column in table.c] == [row["attname"] for row in expected]
        for column, row in zip(table.c, expected, strict=True):
            assert column.type.compile(dialect=_DIALECT).lower() == row["datatype"]
            assert column.nullable is not row["attnotnull"]
            assert row["default_expression"] is None and row["generated"] == ""
            assert column.default is None and column.server_default is None
            assert column.computed is None and column.identity is None
        assert "SERIAL" not in str(sa.schema.CreateTable(table).compile(dialect=_DIALECT))


def test_all_47_named_constraints_match_frozen_scope_keys_and_fk_deferral(draft, previous, capture):
    combined = draft.compose_scanner_metadata(previous.schema.metadata)
    expected = {row["conname"]: row for row in capture["constraints"]
        if row["relname"] in _TABLES and row["kind"] != "n"}
    actual = {constraint.name: constraint for name in _TABLES for constraint in combined.tables[name].constraints}
    assert len(expected) == len(actual) == 47 and set(actual) == set(expected)
    assert sum(row["kind"] == "f" for row in expected.values()) == 19
    assert sum(row["kind"] == "c" for row in expected.values()) == 15
    for name, constraint in actual.items():
        row = expected[name]
        assert constraint.table.name == row["relname"] and row["convalidated"] is True
        assert bool(constraint.deferrable) is row["condeferrable"]
        assert (constraint.initially == "DEFERRED") is row["condeferred"]
        if isinstance(constraint, sa.CheckConstraint):
            assert row["kind"] == "c"
            continue  # PostgreSQL rewrites CHECK expressions; text tested below.
        rendered = str(sa.schema.AddConstraint(constraint, isolate_from_table=False).compile(dialect=_DIALECT))
        prefix = f"ALTER TABLE {row['relname']} ADD CONSTRAINT {name} "
        assert rendered.startswith(prefix)
        assert _tokens(rendered.removeprefix(prefix)) == _tokens(row["definition"])
        if isinstance(constraint, sa.ForeignKeyConstraint):
            assert row["kind"] == "f" and row["referenced_schema"] == "public"
            assert constraint.referred_table.name == row["referenced_table"]
            assert constraint.referred_table.metadata is combined
            assert constraint.use_alter is False and constraint.onupdate is None and constraint.ondelete is None


def test_every_check_keeps_exact_authority_text_and_complete_captured_names(draft, previous):
    from messenger_platform_api import media_scan_0031_sql as authority

    combined = draft.compose_scanner_metadata(previous.schema.metadata)
    for name in _TABLES:
        statement = next(value for value in authority.SCHEMA_SQL if value.startswith(f"CREATE TABLE public.{name} ("))
        constraints = [value for value in combined.tables[name].constraints if isinstance(value, sa.CheckConstraint)]
        assert statement.count("CONSTRAINT ck_") == len(constraints)
        for constraint in constraints:
            assert f"CONSTRAINT {constraint.name} CHECK({constraint.sqltext})" in statement


def test_all_15_physical_index_shapes_include_exact_13_backing_keys_and_two_partial_indexes(
        draft, previous, capture):
    combined = draft.compose_scanner_metadata(previous.schema.metadata)
    actual = {}
    for name in _TABLES:
        table = combined.tables[name]
        for constraint in table.constraints:
            if isinstance(constraint, (sa.PrimaryKeyConstraint, sa.UniqueConstraint)):
                actual[constraint.name] = (name, True, tuple(constraint.columns.keys()), ())
        for index in table.indexes:
            where = index.dialect_options["postgresql"]["where"]
            actual[index.name] = (name, bool(index.unique), tuple(index.columns.keys()),
                _tokens(str(where.compile(dialect=_DIALECT,
                    compile_kwargs={"include_table": False}))) if where is not None else ())
    rows = [row for row in capture["indexes"] if row["tablename"] in _TABLES]
    assert len(rows) == len(actual) == 15
    for row in rows:
        match = re.fullmatch(r"CREATE (UNIQUE )?INDEX ([a-z0-9_]+) ON public\.([a-z0-9_]+) "
            r"USING btree \(([^)]+)\)(?: WHERE (.+))?", row["indexdef"])
        assert match is not None
        unique, name, table, columns, where = match.groups()
        assert name == row["indexname"] and table == row["tablename"]
        assert actual[name] == (table, bool(unique), tuple(columns.split(", ")), _tokens(where or ""))


@pytest.mark.parametrize("occupied", [
    "media_scan_controls", "ck_media_scan_claim_time", "fk_media_scan_antivirus_structural",
    "media_scan_antivirus_results_job_id_generation_observation__key", "ix_media_scan_control_projection",
])
@pytest.mark.parametrize("kind", ["table", "constraint", "index"])
def test_reserved_names_refuse_without_mutating_source(draft, previous, occupied, kind):
    source = _clone(previous.schema.metadata)
    if kind == "table":
        sa.Table(occupied, source, sa.Column("id", sa.Integer, primary_key=True))
    elif kind == "constraint":
        source.tables["media_scan_jobs"].append_constraint(sa.CheckConstraint("true", name=occupied))
    else:
        sa.Index(occupied, source.tables["media_scan_jobs"].c.id)
    before = _shape(source)
    identities = dict(source.tables)
    with pytest.raises(ValueError, match="^media_scan_metadata_name_collision$"):
        draft.compose_scanner_metadata(source)
    assert dict(source.tables) == identities and _shape(source) == before


def test_composed_input_is_not_silently_reused_or_extended(draft, previous):
    composed = draft.compose_scanner_metadata(previous.schema.metadata)
    before = _shape(composed)
    with pytest.raises(ValueError, match="^media_scan_metadata_name_collision$"):
        draft.compose_scanner_metadata(composed)
    assert len(composed.tables) == 102 and _shape(composed) == before


def test_late_projection_construction_failure_keeps_all_original_registries_unchanged(draft, previous, monkeypatch):
    source = previous.schema.metadata
    before = _shape(source)
    tenant_names = set(previous.tenant.metadata.tables)
    identity_names = set(previous.identity.metadata.tables)
    original = draft._constraints
    failure = RuntimeError("late_projection_metadata_failure")
    visited = []

    def fail_projection(name, *args):
        visited.append(name)
        if name == "media_scan_projections":
            raise failure
        return original(name, *args)

    monkeypatch.setattr(draft, "_constraints", fail_projection)
    with pytest.raises(RuntimeError) as raised:
        draft.compose_scanner_metadata(source)
    assert raised.value is failure and visited == list(draft.TABLE_NAMES)
    assert _shape(source) == before and not _TABLES & set(source.tables)
    assert set(previous.tenant.metadata.tables) == tenant_names
    assert set(previous.identity.metadata.tables) == identity_names


@pytest.mark.parametrize("convention", [{}, {"ix": "ix_%(column_0_label)s"}])
def test_empty_and_standard_default_naming_conventions_are_accepted(draft, previous, convention):
    source = _clone(previous.schema.metadata)
    source.naming_convention = convention
    assert len(draft.compose_scanner_metadata(source).tables) == 102


@pytest.mark.parametrize("mutation,error", [
    ("missing_table", "media_scan_metadata_parent_missing"),
    ("missing_column", "media_scan_metadata_parent_missing"),
    ("wrong_type", "media_scan_metadata_parent_type"),
    ("emulated_uuid", "media_scan_metadata_parent_type"),
    ("nullable_target", "media_scan_metadata_parent_type"),
    ("missing_key", "media_scan_metadata_parent_key"),
    ("deferrable_key", "media_scan_metadata_parent_key"),
    ("custom_convention", "media_scan_metadata_custom_naming_convention"),
    ("default_schema", "media_scan_metadata_public_unqualified_required"),
    ("qualified_table", "media_scan_metadata_public_unqualified_required"),
])
def test_incompatible_parent_or_metadata_is_refused_before_copy(draft, previous, monkeypatch, mutation, error):
    source = _clone(previous.schema.metadata)
    jobs = source.tables["media_scan_jobs"]
    if mutation == "missing_table":
        source.remove(jobs)
    elif mutation == "missing_column":
        source.remove(jobs)
        sa.Table("media_scan_jobs", source, sa.Column("other", sa.Uuid, primary_key=True))
    elif mutation == "wrong_type":
        jobs.c.id.type = sa.Text()
    elif mutation == "emulated_uuid":
        jobs.c.id.type = sa.Uuid(native_uuid=False)
    elif mutation == "nullable_target":
        jobs.c.id.nullable = True
    elif mutation == "missing_key":
        jobs.constraints.remove(jobs.primary_key)
    elif mutation == "deferrable_key":
        jobs.primary_key.deferrable = True
    elif mutation == "custom_convention":
        source.naming_convention = {"ck": "changed_%(constraint_name)s"}
    elif mutation == "default_schema":
        source.schema = "public"
    elif mutation == "qualified_table":
        sa.Table("unrelated", source, sa.Column("id", sa.Integer), schema="public")
    identities = dict(source.tables)

    def forbidden_copy(*args, **kwargs):
        raise AssertionError("refusal_started_copying")

    monkeypatch.setattr(sa.Table, "to_metadata", forbidden_copy)
    with pytest.raises(ValueError, match=f"^{error}$"):
        draft.compose_scanner_metadata(source)
    assert dict(source.tables) == identities


@pytest.mark.parametrize("source", [None, {}, object()])
def test_metadata_type_is_explicit(draft, source):
    with pytest.raises(TypeError, match="^media_scan_metadata_required$"):
        draft.compose_scanner_metadata(source)
