"""One owned local simulator incoming event for the real browser inbox rehearsal."""
import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import make_url

from local import environment


async def run(args):
    from messenger_platform_api import models as m
    from messenger_platform_api.config import Settings
    from messenger_platform_api.db import make_engine, tenant_session
    from messenger_platform_api.provider_inbox import IncomingText, ingest_event, issue_connector_credential
    from messenger_platform_api.security import utcnow

    env = environment()
    url = make_url(env["DATABASE_URL"])
    if (env.get("APP_ENV") != "development" or url.host != "127.0.0.1" or url.port != 55432
            or url.database != "messenger_platform"):
        raise RuntimeError("owned_local_development_database_required")
    engine = make_engine(env["DATABASE_URL"], pool_size=2, max_overflow=0)
    settings = Settings(database_url=env["DATABASE_URL"], environment="development",
        encryption_key=env["APP_ENCRYPTION_KEY"])
    try:
        async with tenant_session(engine, args.tenant) as session:
            account = (await session.execute(select(m.accounts).where(m.accounts.c.id == args.account)
                )).mappings().first()
            if account is None or account["connector_type"] != "simulator" or account["status"] != "connected":
                raise RuntimeError("connected_owned_simulator_required")
            generation = account["generation"]
        grant = await issue_connector_credential(engine, settings, tenant_id=args.tenant,
            account_id=args.account, generation=generation)
        event = IncomingText(provider_event_id=str(args.event_id), provider_message_id=str(args.event_id),
            provider_chat_id="synthetic-inbox-" + str(args.event_id), occurred_at=utcnow(),
            text="Synthetic inbox incoming " + str(args.event_id))
        result = await ingest_event(engine, settings, grant["token"], event)
        if result["state"] not in ("processed", "duplicate_message"):
            raise RuntimeError("synthetic_incoming_not_projected")
        contact_id = None
        if args.seed_user_reference:
            # A reference fixture is not authenticated-person evidence or
            # simulator user-send support. It exists to prove contact isolation.
            from messenger_platform_api.inbox import ensure_conversation
            async with tenant_session(engine, args.tenant) as session:
                await session.execute(select(m.accounts).where(m.accounts.c.id == args.account)
                    .with_for_update(key_share=True))
                thread = await ensure_conversation(session, tenant_id=args.tenant, account_id=args.account,
                    destination_kind="user", destination_id="synthetic-user-" + str(args.event_id), synthetic=True)
                contact_id = str(thread["primary_contact_id"])
        print(json.dumps({"state": result["state"], "message_id": result["message_id"],
            "contact_id": contact_id, "synthetic": True, "external_provider_contacted": False}))
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    parser.add_argument("--account", type=UUID, required=True)
    parser.add_argument("--event-id", type=UUID, required=True)
    parser.add_argument("--seed-user-reference", action="store_true")
    args = parser.parse_args()
    # environment() supplies import paths when launched directly by Playwright.
    import sys
    import os
    env = environment()
    sys.path[:0] = env["PYTHONPATH"].split(os.pathsep)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
