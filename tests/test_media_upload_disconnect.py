"""Real TCP EOF releases the exact observed lease before its stored deadline.

One zero-body-after-100 case reuses the qualified owned-clone/TCP fixtures
unchanged. The client keeps its socket open until SQL observes generation 1 held,
then closes only that socket. Polling returns only on actual exact-lease idle
state/counters, never on elapsed time. Retry uses the original ticket and real
HTTPX TCP body, producing one generation-2 encrypted commit and scan job.

Fresh public legacy/media audits use the actual asyncpg driver in distinct
READ ONLY REPEATABLE READ snapshots. Fingerprints cover all 95 tables including
the revision. The failed attempt may change only the three receive-history,
allocation and media-meter tables; public source audits validate their business
state, without claiming field-level preservation inside those three tables.
No server kill, partial-read, dead-process reaper,
memory, scanner or production claim is made. Root alone executes this source.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import h11
import sqlalchemy as sa

from test_media_storage_checker import backup, checker
from test_media_storage_quarantine import _fingerprints, quarantine_scratch as _quarantine_fixture
from test_media_upload_http import BODY, _assert_ciphertext_decrypts, _body, _public, _status, _usage
from test_media_upload_tcp import (
    media_tcp_case as _media_tcp_case_fixture, media_tcp_server as _media_tcp_server_fixture,
)


quarantine_scratch = _quarantine_fixture
media_tcp_server = _media_tcp_server_fixture
media_tcp_case = _media_tcp_case_fixture
_DIMENSIONS = ("payload_reserved", "payload_retained", "metadata_reserved", "metadata_retained",
    "objects", "pending", "jobs", "receives")
_HISTORY_TABLES = {"media_receive_controls", "media_storage_allocations", "media_resource_usage"}


def _checks_enabled():
    if not __debug__:
        raise RuntimeError("media_disconnect_checks_disabled")


# Refuse optimized mode at collection, before the SQL-owning scratch fixture.
# Imports above perform no database operations or child-process startup.
_checks_enabled()


@dataclass(repr=False)
class HeldLease:
    lease_id: UUID
    generation: int
    deadline: datetime


async def _audit_snapshot(case):
    async with asyncio.timeout(8), case.fixture.admin.connect() as connection, connection.begin():
        # Must be the first statement in this newly owned transaction.
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        counts = await backup.counts(driver)
        if len(counts) != 95 or counts.get("alembic_version") != 1:
            raise AssertionError("media_disconnect_table_inventory_mismatch")
        tables = tuple(counts)
        before = await _fingerprints(connection, tables=tables)
        await backup.verify_collaboration_resource_meter(driver)
        result = await checker.verify_media_storage_resource_meter(driver, require_nonempty=True)
        if result != {"schema_head": "0029", "objects_checked": 1, "canonical_policy": 1}:
            raise AssertionError("media_disconnect_public_source_audit_mismatch")
        if await _fingerprints(connection, tables=tables) != before:
            raise AssertionError("media_disconnect_audit_changed_rows")
        if (not driver.is_in_transaction() or await driver.fetchval("SHOW transaction_read_only") != "on"
                or await driver.fetchval("SHOW transaction_isolation") != "repeatable read"):
            raise AssertionError("media_disconnect_audit_snapshot_changed")
        return before


async def _audit(case):
    try:
        return await _audit_snapshot(case)
    except Exception:
        # The unchanged legacy audit can raise bare assertions; do not expose
        # an unexpected source row or SQL diagnostic through that old path.
        raise AssertionError("media_disconnect_bounded_public_audit_failed") from None


async def _observe(case, upload_id):
    # The statement is read-only and returns controls, booleans and counters.
    # Stored actor/cookie, tickets, ciphertext and nonces never enter evidence.
    arrays = ",".join("ARRAY["+",".join(alias+"."+name for name in _DIMENSIONS)+"] AS "+label
        for alias, label in (("allocation", "allocation"), ("measured", "measurement"), ("source", "source")))
    statement = sa.text("""SELECT control.state,control.lease_id,control.generation,control.deadline,
        clock_timestamp() AS observed_at,upload.state AS upload_state,upload.version,upload.declared_bytes,
        upload.committed_at IS NOT NULL AS committed,upload.terminal_at IS NOT NULL AS terminal,
        (upload.tenant_id=:tenant AND upload.account_id=:account AND upload.conversation_id=:conversation
         AND upload.uploader_user_id=:user AND upload.uploader_membership_id=:membership
         AND control.tenant_id=upload.tenant_id AND control.account_id=upload.account_id
         AND control.conversation_id=upload.conversation_id AND control.session_id=upload.uploader_session_id
         AND session.user_id=upload.uploader_user_id) AS exact_scope,
        session.held AS session_held,session.measured_held AS session_measured,
        (SELECT coalesce(sum(held),0) FROM public.media_receive_sessions WHERE user_id=upload.uploader_user_id) AS user_held,
        (SELECT coalesce(sum(measured_held),0) FROM public.media_receive_sessions WHERE user_id=upload.uploader_user_id) AS user_measured,
        (SELECT coalesce(sum(held),0) FROM public.media_receive_sessions) AS global_held,
        (SELECT coalesce(sum(measured_held),0) FROM public.media_receive_sessions) AS global_measured,
        (SELECT count(*) FROM public.media_receive_controls WHERE state='held') AS held_controls,
        (SELECT coalesce(sum(receives),0) FROM public.media_tenant_usage) AS global_receives,
        (SELECT coalesce(sum(receives),0) FROM public.media_source_usage) AS global_source_receives,
        tenant.receives AS tenant_receives,
        (SELECT count(*) FROM public.media_blobs WHERE upload_id=upload.id) AS blobs,
        (SELECT count(*) FROM public.media_scan_jobs WHERE upload_id=upload.id) AS jobs,"""+arrays+"""
        FROM public.media_uploads upload JOIN public.media_receive_controls control ON control.upload_id=upload.id
        JOIN public.media_receive_sessions session ON session.session_id=upload.uploader_session_id
        JOIN public.media_storage_allocations allocation ON allocation.upload_id=upload.id
        JOIN public.media_storage_measurements measured ON measured.upload_id=upload.id
        JOIN public.media_source_usage source ON source.tenant_id=upload.tenant_id
        JOIN public.media_tenant_usage tenant ON tenant.tenant_id=upload.tenant_id
        WHERE upload.id=:upload""")
    async with case.fixture.admin.connect() as connection:
        row = (await connection.execute(statement, {"upload": UUID(upload_id), "tenant": case.tenant,
            "account": case.account, "conversation": case.conversation, "user": case.user,
            "membership": case.membership})).mappings().one()
    if row["exact_scope"] is not True:
        raise AssertionError("media_disconnect_original_scope_mismatch")
    return row


def _expect_counts(row, held, *, committed=False):
    names = ("session_held", "session_measured", "user_held", "user_measured", "global_held", "global_measured",
        "held_controls", "global_receives", "global_source_receives", "tenant_receives")
    if any(row[name] != held for name in names):
        raise AssertionError("media_disconnect_exact_receive_counters_mismatch")
    # One live attempt occupies one of the existing global-per-user/session two
    # slots; this test does not independently exercise the third-attempt limit.
    if row["global_held"] > 2 or row["user_held"] > 2 or row["session_held"] > 2:
        raise AssertionError("media_disconnect_receive_bound_exceeded")
    dimensions = tuple(row["allocation"])
    if dimensions != tuple(row["measurement"]) or dimensions != tuple(row["source"]):
        raise AssertionError("media_disconnect_source_charge_mismatch")
    expected = (0, len(BODY)) if committed else (len(BODY), 0)
    if (dimensions[:2] != expected or sum(dimensions[2:4]) != 65536
            or dimensions[4:] != (1, 0 if committed else 1, 1 if committed else 0, held)
            or row["declared_bytes"] != len(BODY) or row["terminal"]
            or row["blobs"] != int(committed) or row["jobs"] != int(committed)
            or row["committed"] is not committed
            or row["upload_state"] != ("quarantined" if committed else "reserved")
            or row["version"] != (2 if committed else 1)):
        raise AssertionError("media_disconnect_reserved_or_committed_state_mismatch")


async def _poll_control(case, upload_id, state, *, previous=None):
    try:
        async with asyncio.timeout(3):
            while True:
                row = await _observe(case, upload_id)
                if row["state"] == state:
                    if state == "held":
                        if row["generation"] != 1 or row["lease_id"] is None or row["deadline"] <= row["observed_at"]:
                            raise AssertionError("media_disconnect_initial_held_lease_invalid")
                        _expect_counts(row, 1)
                        return HeldLease(UUID(str(row["lease_id"])), 1, row["deadline"])
                    if previous is None:
                        raise AssertionError("media_disconnect_original_lease_missing")
                    if state == "idle":
                        if (UUID(str(row["lease_id"])) != previous.lease_id or row["generation"] != previous.generation
                                or row["deadline"] != previous.deadline or row["observed_at"] >= previous.deadline):
                            raise AssertionError("media_disconnect_release_identity_or_deadline_mismatch")
                        _expect_counts(row, 0)
                    elif state == "committed":
                        if (row["generation"] != 2 or row["lease_id"] is None
                                or UUID(str(row["lease_id"])) == previous.lease_id):
                            raise AssertionError("media_disconnect_retry_lease_not_new_generation")
                        _expect_counts(row, 0, committed=True)
                    else:
                        raise AssertionError("media_disconnect_target_state_invalid")
                    return
                # Schedule another real fresh SQL observation; elapsed time is
                # never sufficient to report held, idle or committed.
                await asyncio.sleep(0.025)
    except Exception:
        raise AssertionError("media_disconnect_bounded_control_witness_failed") from None


async def _close_socket(writer):
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 1)
    except OSError:
        pass
    except TimeoutError:
        raise AssertionError("media_disconnect_owned_socket_close_timeout") from None


async def _open_until_continue(case, path, ticket):
    writer = None
    try:
        async with asyncio.timeout(3):
            request = case.client.build_request("PUT", path, content=b"", headers={
                "Content-Type": "application/octet-stream", "Content-Length": str(len(BODY)),
                "X-Media-Upload-Ticket": ticket, "Expect": "100-continue", "Connection": "close"})
            protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=16384)
            headers = protocol.send(h11.Request(method=b"PUT", target=request.url.raw_path, headers=request.headers.raw))
            if len(headers) > 16384:
                raise AssertionError("media_disconnect_request_headers_unbounded")
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", case.server.port,
                limit=16384), 2)
            # This is the only write: no Data, EndOfMessage or write_eof occurs.
            writer.write(headers)
            await writer.drain()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(16384))
                elif isinstance(event, h11.InformationalResponse) and event.status_code == 100:
                    return reader, writer
                else:
                    raise AssertionError("media_disconnect_real_continue_missing")
    except asyncio.CancelledError:
        if writer is not None:
            await _close_socket(writer)
        raise
    except Exception:
        if writer is not None:
            await _close_socket(writer)
        raise AssertionError("media_disconnect_bounded_continue_exchange_failed") from None


async def test_tcp_eof_releases_exact_held_lease_then_original_ticket_commits_generation_two(media_tcp_case):
    case = media_tcp_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-tcp-disconnect"})
    _status(reserved, 201)
    value = reserved.json()
    _public(value, allow_ticket=True)
    upload_id, ticket = value["upload_id"], value["upload_ticket"]
    value = None
    path = f"/v1/media/uploads/{upload_id}/content"
    before = await _audit(case)
    reader, writer = await _open_until_continue(case, path, ticket)
    try:
        held = await _poll_control(case, upload_id, "held")
        if reader.at_eof() or writer.is_closing():
            raise AssertionError("media_disconnect_socket_closed_before_held_witness")
    finally:
        # Only this request socket closes. The actual API child remains alive
        # and its qualified fixture must later prove graceful lifespan drain.
        await _close_socket(writer)
    await _poll_control(case, upload_id, "idle", previous=held)
    after_release = await _audit(case)
    if set(after_release) != set(before):
        raise AssertionError("media_disconnect_table_set_changed")
    changed = {name for name in before if before[name] != after_release[name]}
    if changed != _HISTORY_TABLES:
        raise AssertionError("media_disconnect_unexpected_failed_attempt_row_changes")
    usage = await _usage(case)
    assert usage[0] == len(BODY) and usage[1] == 0 and usage[2]+usage[3] == 65536
    response = await case.client.put(path, content=BODY,
        headers={"Content-Type": "application/octet-stream", "X-Media-Upload-Ticket": ticket})
    _status(response, 202)
    _public(response.json())
    assert response.json()["state"] == "quarantined" and response.json()["version"] == 2
    await _poll_control(case, upload_id, "committed", previous=held)
    await _assert_ciphertext_decrypts(case, upload_id)
    await _audit(case)
    usage = await _usage(case)
    assert usage[0] == 0 and usage[1] == len(BODY) and usage[2]+usage[3] == 65536
