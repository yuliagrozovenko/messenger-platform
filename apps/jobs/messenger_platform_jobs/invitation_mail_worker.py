"""Dedicated bounded invitation mail process using only tenant runtime privileges."""
import argparse
import asyncio
import os
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import DBAPIError

from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.identity_mail import build_transport, MailDeliveryError
from messenger_platform_api.inbox_follow_mail import FollowMailDispatcher, follow_mail_configured
from messenger_platform_api.invitation_mail import InvitationMailDispatcher
from messenger_platform_api.main import assert_runtime_role
from messenger_platform_api.models import worker_assignments
from .scheduler import TenantScheduler


async def run(args):
    settings = Settings.from_env()
    # This process does not connect to the identity/admin database, even if a
    # caller mistakenly supplies their URLs. The local runner excludes them.
    tenants = {UUID(value.strip()) for value in (args.tenants or os.getenv("WORKER_TENANT_IDS", "")).split(",") if value.strip()}
    if not tenants and not settings.worker_group:
        raise RuntimeError("invitation_worker_assignment_required")
    engine = make_engine(settings.database_url, pool_size=4, max_overflow=0)
    try:
        transport = build_transport(settings)
        async with engine.connect() as connection:
            await assert_runtime_role(connection)
        dispatcher = InvitationMailDispatcher(engine, settings, transport)
        follow_mail = FollowMailDispatcher(engine, settings, transport) if follow_mail_configured(settings) else None
        assigned = set(tenants)

        async def discover():
            nonlocal assigned
            try:
                async with AsyncSession(engine) as session, session.begin():
                    await session.execute(text("SELECT set_config('app.worker_group',:group,true)"), {"group": settings.worker_group})
                    assigned = set((await session.execute(select(worker_assignments.c.tenant_id)
                        .where(worker_assignments.c.enabled))).scalars()) | tenants
            except DBAPIError:
                if args.once:
                    raise RuntimeError("invitation_mail_storage_unavailable") from None
                print("invitation_mail assignment_storage_unavailable")
            return assigned

        async def turn(tenant):
            try:
                invited = await dispatcher.deliver_one(tenant)
                followed = await follow_mail.deliver_one(tenant) if follow_mail else False
                return invited or followed
            except DBAPIError:
                if args.once:
                    raise RuntimeError("invitation_mail_storage_unavailable") from None
                print("invitation_mail storage_unavailable")
                await asyncio.sleep(2)
                return False

        if args.once:
            # A bounded sequential diagnostic; repeat to process more messages.
            for tenant in await discover():
                await turn(tenant)
        else:
            await TenantScheduler(discover, turn, concurrency=4, tick=0.5, max_idle=5).run()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenants")
    parser.add_argument("--once", action="store_true")
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass
    except MailDeliveryError as exc:
        raise SystemExit(f"invitation_mail {exc.code}") from None


if __name__ == "__main__":
    main()
