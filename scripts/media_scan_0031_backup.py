"""Rehearse an authenticated 0031 backup on two distinct local PostgreSQL clusters."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
from uuid import uuid4
import zipfile

import asyncpg
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from media_scan_0031_backup_snapshot import BackupSnapshot0031Error, verify_backup_snapshot_0031
from messenger_platform_api._media_scan_0031.shared_policy import _LOGIN, _ROLES


SOURCE_URL = "SCANNER_BACKUP_SOURCE_ADMIN_URL"
RESTORE_URL = "SCANNER_BACKUP_RESTORE_ADMIN_URL"
KEY_FILE = "SCANNER_BACKUP_KEY_FILE"
_SCAN_ROLE = "messenger_media_scanner"
_SOURCE_NAME = re.compile(r"(?:messenger_platform|mp_media_quarantine_[a-f0-9]{32})\Z", re.ASCII)
_SYSTEM_DATABASES = ("postgres", "template0", "template1")
_MAX_DUMP = 64 * 1024 * 1024
_MAX_MANIFEST = 1024 * 1024
_TIMEZONE = "Asia/Novosibirsk"
_DATABASE = """SELECT oid::bigint AS oid, datname AS name, pg_get_userbyid(datdba) AS owner,
    shobj_description(oid,'pg_database') AS marker, pg_encoding_to_char(encoding) AS encoding,
    datlocprovider::text AS provider, datcollate AS collation, datctype AS ctype,
    datlocale AS locale, daticurules AS icu_rules, datcollversion AS collation_version
    FROM pg_catalog.pg_database WHERE datname=$1"""
_LOCALE_KEYS = ("encoding", "provider", "collation", "ctype", "locale", "icu_rules", "collation_version")


class ScannerBackupError(RuntimeError):
    """Fixed diagnostic without connection strings or raw PostgreSQL output."""


def _require(condition, code):
    if condition is not True:
        raise ScannerBackupError(code)


def _endpoint(environment, key, *, target):
    try:
        url = make_url(environment[key])
    except (ArgumentError, KeyError, ValueError, TypeError, AttributeError):
        raise ScannerBackupError("scanner_backup_endpoint_invalid") from None
    _require(url.drivername == "postgresql+asyncpg" and url.host == "127.0.0.1" and url.username == "postgres"
        and type(url.port) is int and 1024 <= url.port <= 65535 and bool(url.password) and not url.query
        and type(url.database) is str and (url.database == "postgres" if target else _SOURCE_NAME.fullmatch(url.database) is not None),
        "scanner_backup_endpoint_invalid")
    return url


@asynccontextmanager
async def _connect(url, *, readonly=True):
    connection = await asyncpg.connect(host=url.host, port=url.port, user=url.username, password=url.password,
        database=url.database, ssl=False, timeout=5, statement_cache_size=0, server_settings={
            "default_transaction_read_only": "on" if readonly else "off", "search_path": "pg_catalog,public",
            "statement_timeout": "2000ms", "lock_timeout": "1000ms", "TimeZone": _TIMEZONE,
            "application_name": "messenger_scanner_backup_0031",
        })
    try:
        yield connection
    finally:
        await connection.close()


async def _witness(connection, url):
    row = await connection.fetchrow("""SELECT current_database(),session_user,current_user,inet_server_port(),
        current_setting('server_version_num'),system_identifier::text FROM pg_catalog.pg_control_system()""")
    _require(row is not None and tuple(row)[:5] == (url.database, "postgres", "postgres", url.port, "180006")
        and row["system_identifier"].isascii() and row["system_identifier"].isdigit(), "scanner_backup_server_identity")
    return row["system_identifier"]


async def _database(connection, name):
    row = await connection.fetchrow(_DATABASE, name)
    _require(row is not None and row["name"] == name and row["owner"] == "postgres" and row["encoding"] == "UTF8",
        "scanner_backup_database_identity")
    return dict(row)


async def _scanner_oid(connection):
    oid = await connection.fetchval("SELECT oid::bigint FROM pg_catalog.pg_roles WHERE rolname=$1 AND NOT rolcanlogin", _SCAN_ROLE)
    _require(type(oid) is int and oid > 0, "scanner_backup_role_identity")
    return oid


def _native_environment(url):
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if key in os.environ}
    return dict(env, PGHOST=url.host, PGPORT=str(url.port), PGUSER=url.username, PGPASSWORD=url.password,
        PGCLIENTENCODING="UTF8", PGSSLMODE="disable", PGCONNECT_TIMEOUT="5",
        PGAPPNAME="messenger_scanner_backup_0031")


async def _pg_command(executable, args, url, *, payload=None):
    process = await asyncio.create_subprocess_exec(str(executable), *args, env=_native_environment(url),
        stdin=asyncio.subprocess.PIPE if payload is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    if payload is not None:
        output, _ = await process.communicate(payload)
        _require(process.returncode == 0 and not output, "scanner_backup_pg_restore_failed")
        return None

    output = bytearray()
    size = 0
    while chunk := await process.stdout.read(65536):
        size += len(chunk)
        if size <= _MAX_DUMP:
            output.extend(chunk)
    _require(await process.wait() == 0 and 0 < size <= _MAX_DUMP and output.startswith(b"PGDMP"),
        "scanner_backup_pg_dump_failed")
    return bytes(output)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _write(path, contents):
    with path.open("xb") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def _seal(path, key, dump, manifest):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as bundle:
        bundle.writestr("database.dump", dump)
        bundle.writestr("manifest.json", _json(manifest))
    _write(path, key.encrypt(packed.getvalue()))


def _reopen(path, key, manifest):
    try:
        _require(path.stat().st_size <= 2 * (_MAX_DUMP + _MAX_MANIFEST), "scanner_backup_archive_invalid")
        encrypted = path.read_bytes()
        with zipfile.ZipFile(io.BytesIO(key.decrypt(encrypted))) as bundle:
            entries = bundle.infolist()
            _require(len(entries) == 2 and {item.filename for item in entries} == {"database.dump", "manifest.json"}
                and all(item.compress_type == zipfile.ZIP_STORED for item in entries)
                and bundle.getinfo("database.dump").file_size <= _MAX_DUMP
                and bundle.getinfo("manifest.json").file_size <= _MAX_MANIFEST, "scanner_backup_archive_invalid")
            saved = json.loads(bundle.read("manifest.json"))
            dump = bundle.read("database.dump")
        _require(_json(saved) == _json(manifest) and saved["format_version"] == 1
            and saved["snapshot"]["schema_revision"] == "0031"
            and dump.startswith(b"PGDMP") and hashlib.sha256(dump).hexdigest() == saved["dump_sha256"],
            "scanner_backup_archive_invalid")
        return dump, saved, hashlib.sha256(encrypted).hexdigest()
    except Exception:
        raise ScannerBackupError("scanner_backup_archive_invalid") from None


async def _observe(connection, database, role_oid, *, reconstruct_inbox, profile, deadline, saved=None):
    try:
        return await verify_backup_snapshot_0031(connection, administrator="postgres", expected_database=database["name"],
            expected_database_oid=database["oid"], expected_role_oid=role_oid, deadline=deadline,
            reconstruct_inbox=reconstruct_inbox, profile=profile, saved=saved)
    except BackupSnapshot0031Error as error:
        raise ScannerBackupError(str(error)) from None


async def _foundation(connection, collect_foundation):
    try:
        return await collect_foundation(connection)
    except Exception:
        raise ScannerBackupError("scanner_backup_foundation_invalid") from None


async def _capture_source(url, *, executable, reconstruct_inbox, collect_foundation, profile, deadline):
    async with _connect(url) as connection, connection.transaction(isolation="repeatable_read", readonly=True):
        cluster = await _witness(connection, url)
        database = await _database(connection, url.database)
        role_oid = await _scanner_oid(connection)
        foundation = await _foundation(connection, collect_foundation)
        capture = await _observe(connection, database, role_oid, reconstruct_inbox=reconstruct_inbox,
            profile=profile, deadline=deadline)
        snapshot = await connection.fetchval("SELECT pg_catalog.pg_export_snapshot()")
        _require(type(snapshot) is str and re.fullmatch(r"[A-F0-9]{8}-[A-F0-9]{8}-[0-9]+", snapshot) is not None,
            "scanner_backup_snapshot_export_invalid")
        dump = await _pg_command(executable, ("--format=custom", "--snapshot=" + snapshot, "--dbname=" + url.database), url)
    return cluster, database, role_oid, capture["evidence"], foundation, dump


async def _assert_quiescent(connection):
    await connection.execute("SELECT pg_catalog.pg_stat_clear_snapshot()")
    _require(await connection.fetchval("SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE backend_type='client backend' "
        "AND pid<>pg_backend_pid()") == 0, "scanner_backup_target_other_clients")


async def _roles(connection):
    return [dict(row) for row in await connection.fetch("""SELECT oid::bigint,rolname::text AS name,rolcanlogin AS login,
        shobj_description(oid,'pg_authid') AS marker FROM pg_catalog.pg_roles
        WHERE left(rolname,3)<>'pg_' ORDER BY rolname""")]


async def _database_names(connection):
    return tuple(await connection.fetchval("SELECT array_agg(datname::text ORDER BY datname) FROM pg_catalog.pg_database"))


async def _prepare_target(url, source_cluster, source_database, run_id, path):
    name = "mp_restore_scan_" + run_id
    marker = "scanner-backup-" + run_id
    async with _connect(url, readonly=False) as control:
        cluster = await _witness(control, url)
        _require(cluster != source_cluster, "scanner_backup_restore_cluster_matches_source")
        await _assert_quiescent(control)
        roles = await _roles(control)
        _require([row["name"] for row in roles] == ["postgres"] and await _database_names(control) == _SYSTEM_DATABASES,
            "scanner_backup_restore_cluster_not_empty")
        template = await _database(control, "template1")
        _require(all(template[field] == source_database[field] for field in _LOCALE_KEYS), "scanner_backup_restore_locale_mismatch")
        _write(path, _json({"database": name, "marker": marker, "cluster": cluster, "port": url.port}))

        await control.execute(f'CREATE DATABASE "{name}"')
        await control.execute(f'COMMENT ON DATABASE "{name}" IS \'{marker}\'')
        database = await _database(control, name)
        _require(database["marker"] == marker and all(database[field] == template[field] for field in _LOCALE_KEYS),
            "scanner_backup_restore_database_unowned")
        async with control.transaction():
            for role in sorted(_ROLES):
                login = "LOGIN" if role in _LOGIN else "NOLOGIN"
                await control.execute(f'CREATE ROLE "{role}" {login} NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE '
                    'NOREPLICATION NOBYPASSRLS')
                await control.execute(f'COMMENT ON ROLE "{role}" IS \'{marker}\'')
        created = [row for row in await _roles(control) if row["name"] != "postgres"]
        _require({row["name"] for row in created} == _ROLES and all(row["marker"] == marker
            and row["login"] is (row["name"] in _LOGIN) for row in created), "scanner_backup_restore_roles_unowned")
        _write(path.with_suffix(".owned.json"), _json({"database": database, "roles": created, "cluster": cluster}))
    return cluster, database, created, roles


async def _remove_target(url, cluster, database, roles, original_roles):
    async with _connect(url, readonly=False) as control:
        _require(await _witness(control, url) == cluster, "scanner_backup_server_identity")
        await _assert_quiescent(control)
        _require(await _database(control, database["name"]) == database
            and await _roles(control) == sorted([*roles, *original_roles], key=lambda row: row["name"]),
            "scanner_backup_restore_cleanup_identity")
        role_oids = [role["oid"] for role in roles]
        foreign = await control.fetchval("""SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_shdepend
            WHERE refclassid='pg_catalog.pg_authid'::regclass AND refobjid=ANY($1::oid[]) AND dbid<>$2::oid)
            OR EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members WHERE roleid=ANY($1::oid[])
                OR member=ANY($1::oid[]) OR grantor=ANY($1::oid[]))
            OR EXISTS(SELECT 1 FROM pg_catalog.pg_db_role_setting WHERE setrole=ANY($1::oid[]))""",
            role_oids, database["oid"])
        _require(foreign is False, "scanner_backup_restore_cleanup_dependencies")
        await control.execute('DROP DATABASE "' + database["name"] + '"')
        _require(await control.fetchval("SELECT count(*) FROM pg_catalog.pg_database WHERE datname=$1 OR oid=$2::oid",
            database["name"], database["oid"]) == 0, "scanner_backup_restore_drop_unconfirmed")
        async with control.transaction():
            await _assert_quiescent(control)
            _require(await _roles(control) == sorted([*roles, *original_roles], key=lambda row: row["name"]),
                "scanner_backup_restore_cleanup_identity")
            for role in roles:
                await control.execute('DROP ROLE "' + role["name"] + '"')
        _require(await _roles(control) == original_roles and await _database_names(control) == _SYSTEM_DATABASES,
            "scanner_backup_restore_role_drop_unconfirmed")


async def _roundtrip(source, target, key, pg_bin, directory, reconstruct_inbox, collect_foundation, source_profile):
    run_id = uuid4().hex
    deadline = asyncio.get_running_loop().time() + 120
    pg_dump, pg_restore = (pg_bin / file for file in ("pg_dump.exe", "pg_restore.exe"))
    _require(pg_dump.is_file() and pg_restore.is_file(), "scanner_backup_pg_tools_missing")
    source_cluster, source_database, source_role, before, foundation, dump = await _capture_source(source,
        executable=pg_dump, reconstruct_inbox=reconstruct_inbox, collect_foundation=collect_foundation,
        profile=source_profile, deadline=deadline)
    manifest = {"format_version": 1, "kind": "scanner-0031-local-rehearsal", "source_cluster": source_cluster,
        "dump_sha256": hashlib.sha256(dump).hexdigest(), "snapshot": before, "foundation": foundation}
    archive = directory / (run_id + ".fernet")
    _seal(archive, key, dump, manifest)
    dump, saved, archive_sha = _reopen(archive, key, manifest)

    plan = directory / (run_id + ".target.json")
    cluster, database, roles, original_roles = await _prepare_target(target, source_cluster, source_database, run_id, plan)
    restore_url = target.set(database=database["name"])
    await _pg_command(pg_restore, ("--exit-on-error", "--single-transaction", "--dbname=" + restore_url.database),
        restore_url, payload=dump)
    role_oid = next(row["oid"] for row in roles if row["name"] == _SCAN_ROLE)
    async with _connect(restore_url) as connection, connection.transaction(isolation="repeatable_read", readonly=True):
        _require(await _witness(connection, restore_url) == cluster
            and await _database(connection, restore_url.database) == database and await _scanner_oid(connection) == role_oid,
            "scanner_backup_restore_database_unowned")
        restored = await _observe(connection, database, role_oid, reconstruct_inbox=reconstruct_inbox,
            profile="restored", deadline=deadline, saved=saved["snapshot"])
        _require((await _foundation(connection, collect_foundation))["restore"] == saved["foundation"]["restore"],
            "scanner_backup_restore_foundation_changed")

    async with _connect(source) as connection, connection.transaction(isolation="repeatable_read", readonly=True):
        _require(await _witness(connection, source) == source_cluster
            and await _database(connection, source.database) == source_database and await _scanner_oid(connection) == source_role,
            "scanner_backup_source_identity_changed")
        after = await _observe(connection, source_database, source_role, reconstruct_inbox=reconstruct_inbox,
            profile=source_profile, deadline=deadline)
        _require(after["evidence"] == before and await _foundation(connection, collect_foundation) == foundation,
            "scanner_backup_source_changed")

    await _remove_target(target, cluster, database, roles, original_roles)
    verified = restored["evidence"]
    report = {"backup_id": run_id, "schema_revision": "0031", "archive_sha256": archive_sha,
        "table_count": len(verified["table_counts"]), "row_count": sum(verified["table_counts"].values()),
        "scanner": verified["source"], "catalogue_families": 40, "foundation_catalogues": 4, "distinct_clusters": True,
        "source_preserved": True, "restored_operational": verified["domain"]["operational"], "target_removed": True}
    _write(directory / (run_id + ".report.json"), _json(report))
    return report


async def run_scanner_backup(*, environment, pg_bin, directory, reconstruct_inbox, collect_foundation, source_profile="installation"):
    """Execute one local roundtrip, retaining a marked target on failure."""
    _require(__debug__ and source_profile in {"installation", "restored"}, "scanner_backup_options_invalid")
    source, target = (_endpoint(environment, key, target=is_target) for key, is_target in
        ((SOURCE_URL, False), (RESTORE_URL, True)))
    _require(source.port != target.port, "scanner_backup_restore_endpoint_matches_source")
    try:
        path = Path(environment[KEY_FILE]).resolve(strict=True)
        _require(path.is_file() and path.stat().st_size <= 128, "scanner_backup_key_invalid")
        key = Fernet(path.read_bytes().strip())
    except Exception:
        raise ScannerBackupError("scanner_backup_key_invalid") from None
    Path(directory).mkdir(parents=True, exist_ok=True)
    worker = asyncio.create_task(_roundtrip(source, target, key, Path(pg_bin), Path(directory), reconstruct_inbox,
        collect_foundation, source_profile))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()
        raise
