"""Pure scanner backup routing and archive boundary controls."""

import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCANNER_MODULE = "media_scan_0031_backup"


def load_script(name, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = spec_from_file_location(f"_scanner_backup_cli_test_{name}", SCRIPTS / (name + ".py"))
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cli(monkeypatch):
    # A legacy import or invocation must work even if the scanner module is absent.
    monkeypatch.setitem(sys.modules, SCANNER_MODULE, None)
    backup = load_script("backup_restore_check", monkeypatch)
    legacy = AsyncMock(name="legacy_runner")
    monkeypatch.setattr(backup, "run", legacy)
    return SimpleNamespace(backup=backup, legacy=legacy)


@pytest.fixture
def scanner_backup(monkeypatch):
    return load_script(SCANNER_MODULE, monkeypatch)


def stub_scanner(monkeypatch):
    module = ModuleType(SCANNER_MODULE)
    module.ScannerBackupError = RuntimeError
    module.run_scanner_backup = AsyncMock(return_value={"schema_revision": "0031"})
    monkeypatch.setitem(sys.modules, SCANNER_MODULE, module)
    return module.run_scanner_backup


class ForbiddenEnvironment:
    @property
    def environ(self):
        pytest.fail("Argument validation must precede scanner environment access")


def test_no_arguments_run_legacy_backup_without_importing_scanner(cli, monkeypatch):
    monkeypatch.setattr(cli.backup, "os", ForbiddenEnvironment())

    cli.backup.main([])

    cli.legacy.assert_awaited_once_with()


def test_explicit_scanner_backup_receives_profile_paths_environment_and_reconstructor(cli, monkeypatch, tmp_path):
    scanner = stub_scanner(monkeypatch)
    settings = {"SCANNER_BACKUP_SOURCE_ADMIN_URL": "synthetic_only"}
    monkeypatch.setattr(cli.backup, "os", SimpleNamespace(environ=settings))
    pg_bin, artifacts = tmp_path / "postgres tools", tmp_path / "backup artifacts"

    cli.backup.main(["--scanner-0031", "--source-profile", "restored",
        "--pg-bin", str(pg_bin), "--artifacts", str(artifacts)])

    scanner.assert_awaited_once_with(environment=settings, pg_bin=pg_bin, directory=artifacts,
        reconstruct_inbox=cli.backup.verify_collaboration_resource_meter,
        collect_foundation=cli.backup.collect_scanner_backup_foundation, source_profile="restored")
    assert scanner.await_args.kwargs["environment"] is settings
    cli.legacy.assert_not_called()


@pytest.mark.parametrize("arguments", [
    ["--source-profile", "restored"],
    ["--pg-bin", "tools"],
    ["--artifacts", "backup"],
    ["--scanner-0031", "--source-profile", "unqualified"],
    ["--scanner-0031", "--pg-bin"],
    ["--scanner-0031", "--artifacts"],
])
def test_bad_arguments_exit_before_either_runner_or_environment(cli, monkeypatch, arguments):
    scanner = stub_scanner(monkeypatch)
    monkeypatch.setattr(cli.backup, "os", ForbiddenEnvironment())

    with pytest.raises(SystemExit) as refused:
        cli.backup.main(arguments)

    assert refused.value.code == 2
    cli.legacy.assert_not_called()
    scanner.assert_not_called()


@pytest.mark.parametrize(("target", "port", "database"), [
    (False, 55432, "mp_media_quarantine_" + "a" * 32),
    (True, 55433, "postgres"),
])
def test_endpoint_accepts_only_the_bound_loopback_address_shape(scanner_backup, target, port, database):
    key = scanner_backup.RESTORE_URL if target else scanner_backup.SOURCE_URL
    settings = {key: f"postgresql+asyncpg://postgres:synthetic%25password@127.0.0.1:{port}/{database}"}

    url = scanner_backup._endpoint(settings, key, target=target)

    assert (url.host, url.port, url.username, url.database) == ("127.0.0.1", port, "postgres", database)


@pytest.mark.parametrize(("target", "value"), [
    (False, "not-a-postgresql-url"),
    (False, "postgresql+asyncpg://postgres:synthetic@192.0.2.1:55432/messenger_platform"),
    (False, "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55432/messenger_platform_test"),
    (False, "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55432/messenger_platform?host=other.invalid"),
    (True, "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55433/messenger_platform"),
])
def test_endpoint_refuses_wrong_authority_or_malformed_value_with_fixed_diagnostic(scanner_backup, target, value):
    key = scanner_backup.RESTORE_URL if target else scanner_backup.SOURCE_URL

    with pytest.raises(scanner_backup.ScannerBackupError, match="^scanner_backup_endpoint_invalid$"):
        scanner_backup._endpoint({key: value}, key, target=target)


def manifest_for(dump):
    return {"format_version": 1, "kind": "scanner-0031-local-rehearsal", "source_cluster": "42",
        "snapshot": {"schema_revision": "0031"}, "dump_sha256": hashlib.sha256(dump).hexdigest()}


def test_reopen_authenticates_saved_archive_and_rejects_bit_flip(scanner_backup, tmp_path):
    path, key = tmp_path / "synthetic.fernet", Fernet(Fernet.generate_key())
    dump = b"PGDMP inert synthetic archive bytes"
    manifest = manifest_for(dump)
    scanner_backup._seal(path, key, dump, manifest)
    encrypted = path.read_bytes()

    assert scanner_backup._reopen(path, key, manifest) == (dump, manifest, hashlib.sha256(encrypted).hexdigest())

    changed = bytearray(encrypted)
    offset = len(changed) // 2
    changed[offset] = ord("A") if changed[offset] != ord("A") else ord("B")
    path.write_bytes(changed)
    with pytest.raises(scanner_backup.ScannerBackupError, match="^scanner_backup_archive_invalid$"):
        scanner_backup._reopen(path, key, manifest)


def test_authenticated_archive_still_requires_manifest_dump_digest(scanner_backup, tmp_path):
    path, key = tmp_path / "synthetic.fernet", Fernet(Fernet.generate_key())
    manifest = manifest_for(b"PGDMP synthetic expected bytes")
    scanner_backup._seal(path, key, b"PGDMP synthetic different bytes", manifest)

    with pytest.raises(scanner_backup.ScannerBackupError, match="^scanner_backup_archive_invalid$"):
        scanner_backup._reopen(path, key, manifest)
