"""Run two owned local mail workers against only this project's test PostgreSQL.

Default invocation prints a plan, without reading credentials or creating data.
Use --run to verify physical processes, split DB roles and durable local output.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
for relative in ("apps/api", "apps/jobs", "packages/contracts/src", "packages/common/src"):
    sys.path.insert(0, str(ROOT / relative))


async def run():
    from datetime import timedelta
    from cryptography.fernet import Fernet
    from sqlalchemy import delete, func, insert, select
    from sqlalchemy.engine import make_url
    from local import environment, local_mail_environment, local_python_runtime
    from messenger_platform_api import models as m, identity_models as im
    from messenger_platform_api.config import Settings
    from messenger_platform_api.db import make_engine
    from messenger_platform_api.identity import digest
    from messenger_platform_api.identity_mail import enqueue_token
    from messenger_platform_api.invitation_mail import mail_values
    from messenger_platform_api.security import utcnow

    env = environment()
    if env.get("APP_ENV") != "development":
        raise RuntimeError("only_project_local_development_allowed")
    for key in ("DATABASE_URL", "IDENTITY_DATABASE_URL", "DATABASE_ADMIN_URL"):
        url = make_url(env[key])
        if url.host != "127.0.0.1" or url.port != 55432 or url.database != "messenger_platform":
            raise RuntimeError("only_project_loopback_database_allowed")
        env[key] = url.set(database="messenger_platform_test").render_as_string(hide_password=False)

    run_id, user_id, tenant_id, invitation_id, token_id = [uuid4() for _ in range(5)]
    folder = ROOT / "work" / "mail-worker-smoke" / run_id.hex
    folder.mkdir(parents=True, exist_ok=False)
    checkpoint, report_path = folder / "fixtures.fernet", folder / "report.json"
    env["WORKER_GROUP"] = "mail-smoke-" + run_id.hex
    env.pop("WORKER_TENANT_IDS", None)
    settings = Settings(database_url=env["DATABASE_URL"], identity_database_url=env["IDENTITY_DATABASE_URL"],
        environment="test", encryption_key=env["APP_ENCRYPTION_KEY"], development_mail_dir=str(folder / "mail"))
    admin = make_engine(env["DATABASE_ADMIN_URL"], pool_size=2, max_overflow=0)
    children, logs, setup_started = [], [], False
    report = {"run_id": run_id.hex, "synthetic_only": True, "external_email": False,
        "status": "starting", "cleanup": "pending", "owned_process_count": 2}
    try:
        async with admin.begin() as connection:
            # Also require a quiescent initial queue. The child itself is scoped
            # to our user ID, including adoption of pre-outbox notifications, so
            # unrelated work queued after this check cannot be dispatched.
            pending = await connection.scalar(select(func.count()).select_from(im.email_outbox)
                .where(im.email_outbox.c.state.in_(("pending", "delivering"))))
            if pending:
                raise RuntimeError("identity_test_mail_queue_must_be_empty")
            setup_started = True
            recipient = f"mail-smoke-{run_id.hex}@example.com"
            now, expires = utcnow(), utcnow() + timedelta(minutes=30)
            token = token_id.hex + "." + secrets.token_urlsafe(32)
            invitation_token = f"inv_{tenant_id.hex}_{invitation_id.hex}_{secrets.token_hex(32)}"
            await connection.execute(insert(m.users).values(id=user_id, email=recipient))
            await connection.execute(insert(m.workspaces).values(id=tenant_id, name="Synthetic mail smoke",
                created_by_user_id=user_id, region="local"))
            await connection.execute(insert(m.memberships).values(id=uuid4(), tenant_id=tenant_id, user_id=user_id,
                role="owner", all_accounts=True, account_ids=[]))
            await connection.execute(insert(m.worker_assignments).values(tenant_id=tenant_id,
                worker_group=env["WORKER_GROUP"], enabled=True))
            await connection.execute(insert(im.tokens).values(id=token_id, user_id=user_id, purpose="verify_email",
                verifier=digest(token), expires_at=expires))
            await enqueue_token(connection, settings, recipient, "verify_email", token)
            await connection.execute(insert(m.invitations).values(id=invitation_id, tenant_id=tenant_id,
                email=recipient, verifier=digest(invitation_token), role="billing_viewer", all_accounts=False,
                account_ids=[], invited_by_user_id=user_id, expires_at=expires,
                **mail_values(settings, tenant_id, invitation_id, recipient, invitation_token, expires)))
            ids = dict(user_id=str(user_id), tenant_id=str(tenant_id), invitation_id=str(invitation_id))
            checkpoint.write_bytes(Fernet(settings.encryption_key.encode()).encrypt(json.dumps(ids).encode()))
        report["started_at"] = now.isoformat()
        for role, module in (("identitymail", "identity_mail_worker"), ("invitationmail", "invitation_mail_worker")):
            child_env = local_mail_environment(env, role)
            child_env.update(APP_ENV="test", DEVELOPMENT_MAIL_DIR=str(folder / "mail"))
            executable, child_env = local_python_runtime(child_env)
            log = (folder / f"{role}.log").open("wb")
            logs.append(log)
            arguments = [executable, "-m", "messenger_platform_jobs." + module, "--once"]
            if role == "identitymail":
                arguments.extend(["--user-id", str(user_id)])
            child = await asyncio.create_subprocess_exec(*arguments,
                cwd=ROOT, env=child_env, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            children.append(child)
        await asyncio.wait_for(asyncio.gather(*(child.wait() for child in children)), timeout=45)
        report["process_exit_codes"] = [child.returncode for child in children]
        if any(child.returncode != 0 for child in children):
            raise RuntimeError("mail_worker_process_failed")
        async with admin.connect() as connection:
            identity_row = (await connection.execute(select(im.email_outbox).where(
                im.email_outbox.c.user_id == user_id))).mappings().one()
            invitation_row = (await connection.execute(select(m.invitations).where(
                m.invitations.c.id == invitation_id))).mappings().one()
        if (identity_row["state"] != "delivered" or invitation_row["mail_state"] != "delivered"
                or identity_row["payload_ciphertext"] is not None or invitation_row["mail_ciphertext"] is not None):
            raise RuntimeError("durable_delivery_not_finalized")
        mail_files = list((folder / "mail").glob("*.json"))
        payloads = [json.loads(path.read_text(encoding="utf-8")) for path in mail_files]
        if (len(payloads) != 2 or {item["purpose"] for item in payloads} != {"verify_email", "workspace_invitation"}
                or any(item["recipient"] != recipient or item["synthetic_delivery"] is not True for item in payloads)
                or {item["token"] for item in payloads} != {token, invitation_token}):
            raise RuntimeError("local_mail_payload_mismatch")
        report.update(status="passed", durable_deliveries=2, local_mail_files=2, terminal_ciphertexts_cleared=True)
    except Exception as exc:
        report.update(status="failed", error_type=type(exc).__name__)
        raise RuntimeError("local_mail_worker_smoke_failed; inspect aggregate report") from None
    finally:
        for child in children:
            if child.returncode is None:
                try:
                    child.kill()
                except ProcessLookupError:
                    pass
            await child.wait()
        for log in logs:
            log.close()
        try:
            if setup_started:
                # All physical owned children have exited before exact-ID cleanup.
                # Also clean these IDs after an uncertain setup COMMIT; the
                # encrypted checkpoint was written before that COMMIT began.
                async with admin.begin() as connection:
                    await connection.execute(delete(m.invitations).where(m.invitations.c.id == invitation_id))
                    await connection.execute(delete(m.worker_assignments).where(m.worker_assignments.c.tenant_id == tenant_id))
                    await connection.execute(delete(m.memberships).where(m.memberships.c.tenant_id == tenant_id))
                    await connection.execute(delete(m.workspaces).where(m.workspaces.c.id == tenant_id))
                    await connection.execute(delete(m.users).where(m.users.c.id == user_id))
            report["cleanup"] = "own_fixture_ids_removed"
            checkpoint.unlink(missing_ok=True)
        except Exception as exc:
            report.update(status="failed", cleanup="checkpoint_retained", cleanup_error_type=type(exc).__name__)
        await admin.dispose()
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
    if report["cleanup"] != "own_fixture_ids_removed":
        raise RuntimeError("local_mail_worker_cleanup_failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        print(json.dumps({"mode": "plan_only", "scope": "project test PostgreSQL; two owned local mail workers",
            "real_email": False, "planned_deliveries": 2}))
    else:
        asyncio.run(run())
