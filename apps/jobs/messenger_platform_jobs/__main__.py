import argparse
import asyncio
import os
from uuid import UUID
from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_platform_api.config import Settings
from messenger_platform_api.db import make_engine
from messenger_platform_api.main import assert_runtime_role
from .worker import Worker
from messenger_platform_api.models import worker_assignments
from .scheduler import TenantScheduler


async def run(args):
    settings = Settings.from_env()
    tenant_ids = [UUID(value.strip()) for value in (args.tenants or os.getenv("WORKER_TENANT_IDS", "")).split(",") if value.strip()]
    if not tenant_ids and not settings.worker_group:
        raise RuntimeError("Provide explicit --tenants UUID,UUID or WORKER_TENANT_IDS; worker has no global tenant bypass")
    engine = make_engine(settings.database_url)
    worker = None
    try:
        async with engine.connect() as connection:
            await assert_runtime_role(connection)
        worker = Worker(engine, settings)
        if worker.billing_payment_service:
            await worker.billing_payment_service.initialize()
        if worker.inbox_retention:
            await worker.inbox_retention.initialize()
        if worker.inbox_realtime_retention:
            await worker.inbox_realtime_retention.initialize()
        async def tenant_turn(tenant):
            try:
                compacted = await worker.inbox_realtime_retention.turn(tenant) if worker.inbox_realtime_retention else False
                maintained = await worker.maintain_billing(tenant)
                payments = await worker.maintain_payments(tenant, raise_on_failure=args.once)
                sent = await worker.process_one(tenant)
                delivered = await worker.deliver_one(tenant)
                verified = await worker.verify_one(tenant)
                escalated = await worker.maintain_first_reply(tenant)
                retained = await worker.inbox_retention.turn(tenant) if worker.inbox_retention else False
                return sent or delivered or verified or maintained or payments or retained or compacted or escalated
            except HTTPException as exc:
                if exc.status_code != 503 or exc.detail != "inbox_stream_unavailable":
                    raise
                print("jobs inbox_feed_backpressure; bounded retry")
                if args.once:
                    raise RuntimeError("jobs inbox_feed_backpressure") from None
                await asyncio.sleep(2)
            except TimeoutError:
                print("jobs bounded_operation_timeout; retrying tenant turn")
                if args.once:
                    raise RuntimeError("jobs bounded_operation_timeout") from None
                await asyncio.sleep(2)
            except DBAPIError:
                # Durable claims survive cancellation/storage faults; avoid payload logs.
                print("jobs storage_unavailable; retrying tenant turn")
                if args.once:
                    raise RuntimeError("jobs storage_unavailable") from None
                await asyncio.sleep(2)

        last_assignment = set(tenant_ids)
        async def discover():
            nonlocal last_assignment
            try:
                # Only the configured group is visible via an explicit RLS read policy.
                async with AsyncSession(engine) as session,session.begin():
                    await session.execute(text("SELECT set_config('app.worker_group',:group,true)"),{"group":settings.worker_group})
                    last_assignment=set((await session.execute(select(worker_assignments.c.tenant_id)
                        .where(worker_assignments.c.enabled))).scalars()) | set(tenant_ids)
            except DBAPIError:
                if args.once:
                    raise RuntimeError("jobs assignment_storage_unavailable") from None
                print("jobs assignment_storage_unavailable; keeping last assignments")
            return last_assignment
        if args.once:
            semaphore = asyncio.Semaphore(32)
            async def bounded_turn(tenant):
                async with semaphore:
                    await tenant_turn(tenant)
            await asyncio.gather(*(bounded_turn(tenant) for tenant in await discover()))
            return
        await TenantScheduler(discover, tenant_turn).run()
    finally:
        if worker and worker.billing_payment_service:
            await worker.billing_payment_service.close()
        if worker and worker.inbox_retention:
            await worker.inbox_retention.close()
        if worker and worker.inbox_realtime_retention:
            await worker.inbox_realtime_retention.close()
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Run only the synthetic local durable jobs worker")
    parser.add_argument("--tenants")
    parser.add_argument("--once", action="store_true")
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
