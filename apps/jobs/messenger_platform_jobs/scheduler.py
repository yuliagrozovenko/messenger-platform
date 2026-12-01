"""Bounded fair tenant turns; a full worker does not starve later assignments."""
import asyncio
from collections import deque
import math


class TenantScheduler:
    def __init__(self, discover, turn, *, concurrency=32, tick=0.25, refresh=1, max_idle=1):
        if concurrency < 1 or any(not math.isfinite(value) or value <= 0 for value in (tick, refresh, max_idle)):
            raise ValueError("scheduler budgets must be positive and finite")
        self.discover, self.turn = discover, turn
        self.concurrency, self.tick, self.refresh = concurrency, tick, refresh
        self.max_idle = max(tick, max_idle)

    async def run(self):
        active, ready, assigned = {}, deque(), set()
        idle_due, idle_delay = {}, {}
        next_refresh = 0
        try:
            while True:
                now = asyncio.get_running_loop().time()
                if now >= next_refresh:
                    latest = set(await self.discover())
                    ready = deque(tenant for tenant in ready if tenant in latest)
                    ready.extend(sorted(latest - assigned, key=str))
                    for tenant in assigned - latest:
                        idle_due.pop(tenant, None)
                        idle_delay.pop(tenant, None)
                    for tenant in active.keys() - latest:
                        task = active.pop(tenant)
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    assigned = latest
                    now = asyncio.get_running_loop().time()
                    next_refresh = now + self.refresh
                for tenant, task in list(active.items()):
                    if task.done():
                        worked = task.result()  # Programming errors must remain visible.
                        del active[tenant]
                        if tenant in assigned:
                            if worked:
                                idle_delay.pop(tenant, None)
                                ready.append(tenant)
                            else:
                                delay = min(self.max_idle, idle_delay.get(tenant, self.tick / 2) * 2)
                                idle_delay[tenant] = delay
                                idle_due[tenant] = now + delay
                for tenant, due in list(idle_due.items()):
                    if due <= now:
                        del idle_due[tenant]
                        ready.append(tenant)
                while ready and len(active) < self.concurrency:
                    tenant = ready.popleft()
                    if tenant in assigned and tenant not in active:
                        active[tenant] = asyncio.create_task(self.turn(tenant))
                # Busy work returns to the fair queue immediately. Only empty
                # tenants back off; a fixed global tick would cap throughput at
                # concurrency/tick even when every task had already completed.
                deadline = min(next_refresh, min(idle_due.values(), default=next_refresh))
                timeout = max(0, deadline - asyncio.get_running_loop().time())
                if active:
                    await asyncio.wait(active.values(), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                else:
                    await asyncio.sleep(timeout)
        finally:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
