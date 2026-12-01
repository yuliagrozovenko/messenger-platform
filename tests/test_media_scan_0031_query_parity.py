"""Literal-source parity and scripted readers; these are not PostgreSQL proof.

The independent RO capture is read as source only, never imported or invoked.
Empty metadata returned by the fake is deliberately invalid policy evidence;
successful query collection neither approves it nor witnesses a transaction.
"""
import ast
import asyncio
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from messenger_platform_api._media_scan_0031 import catalog_queries as queries


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = ROOT / "scripts/media_scan_0031_capture.py"
PACKAGED = ROOT / "apps/api/messenger_platform_api/_media_scan_0031/catalog_queries.py"
ORIGIN_SHA = "b8b0ad767e7366e8bc1424f960030f71620e8e699c4bb28e295b49f29e5bdf3e"
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
FUNCTIONS = ("_capture_catalogue", "_revision_protections", "_collect_core", "_capture_shared")
CONSTANTS = ("OWNER", "MAINTENANCE", "SUPERVISOR", "SCANNER", "PRINCIPALS", "OLD_TABLES",
    "MEDIA_TABLES", "PROCESS_TABLES", "SCANNER_TABLES", "TABLES", "CODECS", "CATALOGUE_GROUPS",
    "SHARED_GROUPS", "_NAME")


def _parsed(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def _definitions(tree):
    return {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _assignments(tree):
    return {node.targets[0].id: node for node in tree.body if isinstance(node, ast.Assign)
        and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}


class _Sync(ast.NodeTransformer):
    def visit_AsyncFunctionDef(self, node):
        node = self.generic_visit(node)
        return ast.FunctionDef(name=node.name, args=node.args, body=node.body,
            decorator_list=node.decorator_list, returns=node.returns,
            type_comment=node.type_comment, type_params=node.type_params)

    def visit_Await(self, node):
        return self.visit(node.value)


def _declared_removed_prefix():
    # The four executable statements are deliberately exact: no arbitrary
    # filtering of head literals, SQL, conditions or whole function bodies.
    return ast.parse('''async def _capture_catalogue(connection, restricted_roles):
    _require(connection.is_in_transaction(), "media_scan_catalog_snapshot_required")
    _require(await connection.fetchval("SHOW transaction_isolation") in {"repeatable read", "serializable"}
        and await connection.fetchval("SHOW transaction_read_only") == "on", "media_scan_catalog_snapshot_required")
    revisions = await connection.fetch("SELECT version_num FROM public.alembic_version ORDER BY version_num")
    _require(len(revisions) == 1 and revisions[0]["version_num"] == "0031", "media_scan_catalog_schema_head")
''').body[0].body


def test_independent_literal_origin_is_the_reviewed_source():
    assert hashlib.sha256(ORIGIN.read_bytes()).hexdigest() == ORIGIN_SHA
    assert queries.LITERAL_ORIGIN_SHA256 == ORIGIN_SHA
    assert queries.INTEGRATION_APPROVED is False


@pytest.mark.parametrize("name", FUNCTIONS)
def test_data_query_functions_are_exact_sync_extractions(name):
    original = deepcopy(_definitions(_parsed(ORIGIN))[name])
    packaged = _definitions(_parsed(PACKAGED))[name]
    assert isinstance(original, ast.AsyncFunctionDef)
    assert isinstance(packaged, ast.FunctionDef)
    if name == "_capture_catalogue":
        assert isinstance(original.body[0], ast.Expr) and isinstance(original.body[0].value, ast.Constant)
        removed = ast.Module(body=original.body[1:5], type_ignores=[])
        expected = ast.Module(body=_declared_removed_prefix(), type_ignores=[])
        assert ast.dump(removed) == ast.dump(expected)
        del original.body[1:5]
    converted = _Sync().visit(original)
    # This includes exact SQL strings, repeated numeric-dollar arguments,
    # casts, helper calls, object scopes, projections and nested array order.
    assert ast.dump(converted) == ast.dump(packaged)


@pytest.mark.parametrize("name", CONSTANTS)
def test_object_role_and_family_constants_preserve_literal_origin(name):
    assert ast.dump(_assignments(_parsed(ORIGIN))[name]) == ast.dump(_assignments(_parsed(PACKAGED))[name])


def test_role_expansion_is_unchanged():
    assert ast.dump(_definitions(_parsed(ORIGIN))["_roles"]) == ast.dump(_definitions(_parsed(PACKAGED))["_roles"])
    assert queries._roles(ROLES) == [*ROLES, "messenger_inbox_maintenance",
        "messenger_inbox_realtime_maintenance", "messenger_media_storage_owner",
        "messenger_media_maintenance", "messenger_media_supervisor", "messenger_media_scanner"]


def test_packaged_module_has_only_read_queries_and_no_runtime_source_imports():
    tree = _parsed(PACKAGED)
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert len(imports) == 1 and isinstance(imports[0], ast.Import)
    assert [item.name for item in imports[0].names] == ["re"]
    assert not any(isinstance(node, (ast.AsyncFunctionDef, ast.Await)) for node in ast.walk(tree))
    forbidden = {"connect", "execute", "exec_driver_sql", "begin", "commit", "rollback", "close",
        "terminate", "cancel", "is_in_transaction", "get_transaction"}
    assert not any(isinstance(node, ast.Attribute) and node.attr in forbidden for node in ast.walk(tree))
    data_functions = _definitions(tree)
    calls = [node for name in FUNCTIONS for node in ast.walk(data_functions[name]) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr in {"fetch", "fetchval"}]
    assert calls
    assert all(isinstance(node.args[0], ast.Constant) and type(node.args[0].value) is str
        and node.args[0].value.lstrip().startswith(("SELECT ", "WITH ")) for node in calls)


class Reader:
    def __init__(self, head="0030", failure=None):
        self.head, self.failure, self.calls = head, failure, []

    def _record(self, method, statement, arguments):
        self.calls.append((method, statement, arguments))
        if self.failure is not None:
            raise self.failure

    def fetch(self, statement, *arguments):
        self._record("fetch", statement, arguments)
        if statement.startswith("SELECT d.datname AS database_name,d.oid::bigint AS database_oid,"):
            return [{"database_name": "synthetic_clone", "database_oid": 42,
                "owner": "postgres", "datallowconn": True, "datconnlimit": -1}]
        return []

    def fetchval(self, statement, *arguments):
        self._record("fetchval", statement, arguments)
        if statement.startswith("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace"):
            return len(queries.TABLES)
        if statement == "SELECT version_num FROM public.alembic_version":
            return self.head
        raise AssertionError("unexpected scripted scalar query")


@pytest.mark.parametrize("head", ["0030", "0031"])
def test_raw_collection_preserves_real_observed_revision_and_complete_families(head):
    reader = Reader(head)
    local = queries.collect_local(reader, ROLES)
    shared = queries.collect_shared(reader, ROLES)
    assert set(local) == queries.CATALOGUE_GROUPS and len(local) == 31
    assert set(shared) == queries.SHARED_GROUPS and len(shared) == 6
    assert local["schema_head"] == head
    # Empty fake catalogues are not a validated installation or a DB snapshot.
    assert local["tables"] == [] and shared["role_flags"] == []
    assert all(statement.lstrip().startswith(("SELECT ", "WITH ")) for _, statement, _ in reader.calls)
    assert ("fetchval", "SELECT version_num FROM public.alembic_version", ()) in reader.calls


@pytest.mark.parametrize("roles", [None, (), [True],
    ("other_runtime", *ROLES[1:]), (ROLES[0], ROLES[0], *ROLES[2:])])
@pytest.mark.parametrize("collect", [queries.collect_local, queries.collect_shared])
def test_invalid_role_input_refuses_before_reading(roles, collect):
    reader = Reader()
    with pytest.raises(queries.CatalogQueryError, match="^media_scan_installation_queries_invalid$"):
        collect(reader, roles)
    assert reader.calls == []


@pytest.mark.parametrize("collect", [queries.collect_local, queries.collect_shared])
def test_driver_exception_text_is_not_exposed(collect):
    reader = Reader(failure=RuntimeError("synthetic_private_driver_text"))
    with pytest.raises(queries.CatalogQueryError) as caught:
        collect(reader, ROLES)
    assert caught.value.args == ("media_scan_installation_queries_invalid",)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("collect", [queries.collect_local, queries.collect_shared])
def test_caller_cancellation_propagates_without_cleanup(collect):
    failure = asyncio.CancelledError()
    reader = Reader(failure=failure)
    with pytest.raises(asyncio.CancelledError) as caught:
        collect(reader, ROLES)
    assert caught.value is failure and len(reader.calls) == 1
