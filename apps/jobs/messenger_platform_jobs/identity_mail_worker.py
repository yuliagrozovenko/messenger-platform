"""Dedicated identity-role mail process; one physical delivery at a time."""
import argparse
import asyncio
import os
from time import monotonic
from uuid import UUID

from sqlalchemy.exc import DBAPIError

from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.identity import assert_identity_role
from messenger_platform_api.identity_mail import (
    IdentityMailDispatcher, MailDeliveryError, adopt_pending_notifications, build_transport,
)


def worker_settings():
    # Deliberately never inspect DATABASE_URL/DATABASE_ADMIN_URL. This process
    # can only connect via the dedicated non-owner identity URL.
    url = os.getenv("IDENTITY_DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("identity_mail_database_not_configured")
    return Settings(database_url=url, identity_database_url=url,
        environment=os.getenv("APP_ENV", "production"),
        encryption_key=os.getenv("APP_ENCRYPTION_KEY", ""),
        development_mail_dir=os.getenv("DEVELOPMENT_MAIL_DIR", ""),
        identity_mail_transport=os.getenv("IDENTITY_MAIL_TRANSPORT", "local"),
        allow_smtp_identity_email=os.getenv("ALLOW_SMTP_IDENTITY_EMAIL") == "1")


async def run(args):
    settings = worker_settings()
    transport = build_transport(settings)
    engine = make_engine(settings.identity_database_url, pool_size=2, max_overflow=0)
    try:
        async with engine.connect() as connection:
            await assert_identity_role(connection)
        dispatcher = IdentityMailDispatcher(engine, settings, transport)
        next_adoption = 0
        while True:
            try:
                if monotonic() >= next_adoption:
                    await adopt_pending_notifications(engine, settings, user_id=args.user_id)
                    next_adoption = monotonic() + 30
                worked = await dispatcher.deliver_one(user_id=args.user_id)
            except DBAPIError:
                if args.once:
                    raise RuntimeError("identity_mail_storage_unavailable") from None
                print("identity_mail storage_unavailable", flush=True)
                worked = False
            if args.once:
                return
            await asyncio.sleep(0 if worked else 2)
    finally:
        await engine.dispose()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--user-id", type=UUID,
        help="Diagnostic user scope; requires --once and also scopes legacy adoption")
    args = parser.parse_args(argv)
    if args.user_id is not None and not args.once:
        parser.error("--user-id requires --once")
    return args


def main():
    try:
        asyncio.run(run(parse_args()))
    except KeyboardInterrupt:
        pass
    except MailDeliveryError as exc:
        raise SystemExit(f"identity_mail {exc.code}") from None
    except (RuntimeError, DBAPIError):
        raise SystemExit("identity_mail configuration_or_storage_unavailable") from None


if __name__ == "__main__":
    main()
