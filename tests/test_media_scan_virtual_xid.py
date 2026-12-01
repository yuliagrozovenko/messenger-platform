"""Regression for canonical PostgreSQL18 virtual-XID wire syntax.

Fake connections neither query PostgreSQL nor attest a real transaction or
snapshot. Zero is a valid process number; a live local XID must be positive.
"""
import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

from messenger_platform_api._media_scan_0031 import capture_supplement as supplement


COLLECTOR = Path(__file__).resolve().parents[1] / "scripts/media_scan_0031_capture.py"
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")


@pytest.fixture
def collector():
    spec = importlib.util.spec_from_file_location("zero_proc_collector_current", COLLECTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def legacy_scope(virtual_xid):
    return {"database_name": "owned_clone", "administrator": "postgres", "backend_pid": 100,
        "isolation": "repeatable read", "read_only": "on", "schemas": ["pg_catalog", "public"],
        "snapshot": "10:12:", "virtual_xids": [virtual_xid], "database_oid": 42,
        "statement_ms": 2000, "lock_ms": 1000, "encoding": "UTF8", "timezone": "UTC"}


def supplement_scope(virtual_xid):
    return {**legacy_scope(virtual_xid), "login": "postgres", "role_oid": 77}


class Connection:
    def __init__(self, module, scope, *, restart=False):
        self.module = module
        self.scope = scope
        self.restart = restart
        self.scope_reads = 0
        self.calls = []

    def is_in_transaction(self):
        return True

    async def fetch(self, query, *arguments):
        self.calls.append(query)
        if "pg_current_snapshot()::text AS snapshot" in query:
            self.scope_reads += 1
            value = deepcopy(self.scope)
            if self.restart and self.scope_reads == 2:
                value["virtual_xids"] = ["0/5"]
            return [value]
        if query == "SELECT version_num FROM public.alembic_version ORDER BY version_num":
            return [{"version_num": "0031"}]
        if query in (supplement._INDEX_SQL, supplement._DEPENDENCY_SQL, supplement._SETTING_SQL):
            return []
        raise AssertionError("unexpected fake read")


@pytest.mark.parametrize("virtual_xid", ["0/1", "0/4", "0/42", "1/1", "123/456"])
def test_canonical_procnumber_and_positive_local_xid_accepted(collector, virtual_xid):
    async def exercise():
        value = await collector._scope(Connection(collector, legacy_scope(virtual_xid)), "postgres", "owned_clone")
        assert value["virtual_xids"] == [virtual_xid]

    asyncio.run(exercise())
    supplement._scope_valid(supplement_scope(virtual_xid), "postgres", "owned_clone")


@pytest.mark.parametrize("virtual_xid", ["00/4", "01/4", "+0/4", "-0/4", "0/0", "0/04",
    "0/+4", "0/-4", "0/4\n", "٠/4", "0/４", "0/", "/4"])
def test_noncanonical_or_nonpositive_local_xid_rejected(collector, virtual_xid):
    async def exercise():
        with pytest.raises(collector.CatalogCaptureError, match="^media_scan_catalog_scope$"):
            await collector._scope(Connection(collector, legacy_scope(virtual_xid)), "postgres", "owned_clone")

    asyncio.run(exercise())
    with pytest.raises(supplement.ScannerSupplementCaptureError, match="^media_scan_supplement_capture_invalid$"):
        supplement._scope_valid(supplement_scope(virtual_xid), "postgres", "owned_clone")


def test_zero_proc_does_not_weaken_legacy_restart_witness(collector, monkeypatch):
    async def fake_capture(connection, roles):
        return {name: ("0031" if name == "schema_head" else []) for name in collector.CATALOGUE_GROUPS}

    monkeypatch.setattr(collector, "_capture_catalogue", fake_capture)
    connection = Connection(collector, legacy_scope("0/4"), restart=True)

    async def exercise():
        with pytest.raises(collector.CatalogCaptureError, match="^media_scan_catalog_scope_changed$"):
            await collector.storage_protections(connection, ROLES, administrator="postgres", expected_database="owned_clone")
        assert connection.scope_reads == 2

    asyncio.run(exercise())


def test_zero_proc_does_not_weaken_supplement_restart_witness():
    connection = Connection(supplement, supplement_scope("0/4"), restart=True)

    async def exercise():
        with pytest.raises(supplement.ScannerSupplementCaptureError, match="^media_scan_supplement_capture_invalid$"):
            await supplement.capture_scanner_installation_supplement(connection, administrator="postgres",
                expected_database="owned_clone", deadline=asyncio.get_running_loop().time() + 20)
        assert connection.scope_reads == 2

    asyncio.run(exercise())
