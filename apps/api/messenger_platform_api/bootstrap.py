"""Explicit local-only synthetic owner/workspace/account/key bootstrap.

No passwords, production admin identity, or real provider sessions are created.
The one-time API secret is written to a caller-selected local file, never stdout.
"""
import argparse
import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from .db import make_engine, set_tenant
from .models import users, workspaces, memberships, accounts, api_keys, quotas, audit
from .security import create_api_key, utcnow

DEFAULT_ACTIONS = ["accounts:read", "messages:send", "messages:read", "events:read", "usage:read", "webhooks:write", "webhooks:read"]


async def create_demo(engine, *, name="Simulator workspace", email=None, send_limit=10000):
    user_id, tenant_id, account_id, key_id = (uuid4() for _ in range(4))
    token, verifier = create_api_key(tenant_id, key_id)
    async with AsyncSession(engine) as session, session.begin():
        await set_tenant(session, tenant_id)
        existing = None
        if email:
            existing = await session.scalar(select(users.c.id).where(users.c.email == email))
        if existing:
            user_id = existing
        else:
            await session.execute(insert(users).values(id=user_id, email=email or f"demo-{user_id}@example.invalid"))
        await session.execute(insert(workspaces).values(id=tenant_id, name=name))
        membership_id = uuid4()
        await session.execute(insert(memberships).values(id=membership_id, tenant_id=tenant_id, user_id=user_id, role="owner"))
        await session.execute(insert(accounts).values(id=account_id, tenant_id=tenant_id,
            name="Synthetic simulator", connector_type="simulator", status="connected"))
        await session.execute(insert(api_keys).values(id=key_id, tenant_id=tenant_id,
            verifier=verifier, prefix="mp_" + key_id.hex[:12], account_ids=[account_id], actions=DEFAULT_ACTIONS,
            expires_at=utcnow() + timedelta(days=30)))
        # This admin-only fixture also seeds old-revision migration rehearsals.
        # Only a database with the new foundation gets period/allocation state.
        has_billing = await session.scalar(text("SELECT to_regclass('public.billing_subscriptions') IS NOT NULL"))
        if has_billing:
            from .billing_entitlements import activate_account_slot, init_subscription
            from .billing_models import LEGACY_PLAN_ID
            now = await session.scalar(select(func.clock_timestamp()))
            subscription, _ = await init_subscription(session, tenant_id, owner_membership_id=membership_id,
                send_limit=send_limit, account_slot_limit=1000, operator_seat_limit=1000,
                billing_mode="legacy_synthetic", state="active", kind="legacy_synthetic",
                plan_version_id=LEGACY_PLAN_ID, duration=timedelta(days=30), now=now)
            await activate_account_slot(session, subscription, account_id, now)
        else:
            await session.execute(insert(quotas).values(tenant_id=tenant_id, send_limit=send_limit))
        await session.execute(insert(audit).values(id=uuid4(), tenant_id=tenant_id,
            action="development.bootstrap", object_id=user_id))
    return {"user_id": str(user_id), "tenant_id": str(tenant_id), "account_id": str(account_id),
            "api_key_id": str(key_id), "api_key": token, "synthetic": True}


async def run(args):
    if os.getenv("APP_ENV") not in ("development", "test"):
        raise RuntimeError("Bootstrap requires explicit APP_ENV=development or test")
    target = Path(args.output).resolve()
    if target.exists():
        raise RuntimeError("Output exists; bootstrap never overwrites an existing workspace credential file")
    engine = make_engine(os.environ["DATABASE_ADMIN_URL"])
    try:
        demo = await create_demo(engine, name=args.name, email=args.email)
        target.parent.mkdir(parents=True, exist_ok=True)
        # x prevents a concurrent invocation from overwriting a credential file.
        with target.open("x", encoding="utf-8") as output:
            json.dump(demo, output, indent=2)
        if os.name != "nt":
            target.chmod(0o600)
        print(f"Synthetic demo created; credentials saved to {target}. Treat this file as a secret.")
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--name", default="Simulator workspace")
    parser.add_argument("--email")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
