import asyncio
from collections import Counter

import pytest

from messenger_platform_jobs.scheduler import TenantScheduler


async def test_fairness_more_tenants_than_slots_and_slow_tenant():
    visited, concurrent = Counter(), Counter()
    complete, blocked = asyncio.Event(), asyncio.Event()
    maximum = 0

    async def discover():
        return range(40)

    async def turn(tenant):
        nonlocal maximum
        concurrent[tenant] += 1
        maximum = max(maximum, sum(concurrent.values()))
        assert concurrent[tenant] == 1
        try:
            visited[tenant] += 1
            if tenant == 0:
                await blocked.wait()
            else:
                await asyncio.sleep(0.001)
            if len(visited) == 40:
                complete.set()
        finally:
            concurrent[tenant] -= 1

    task = asyncio.create_task(TenantScheduler(discover, turn, concurrency=2, tick=0.001).run())
    try:
        await asyncio.wait_for(complete.wait(), 3)
        assert maximum == 2
        assert visited[0] == 1 and len(visited) == 40
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert sum(concurrent.values()) == 0


async def test_assignment_removal_cancels_old_turn_and_runs_new_assignment():
    assigned = {1}
    entered, cancelled, new_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def discover():
        return assigned.copy()

    async def turn(tenant):
        if tenant == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        else:
            new_entered.set()

    task = asyncio.create_task(TenantScheduler(discover, turn, concurrency=1, tick=0.001, refresh=0.005).run())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assigned.clear()
        assigned.add(2)
        await asyncio.wait_for(new_entered.wait(), 1)
        assert cancelled.is_set()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_busy_tenants_wake_on_completion_without_waiting_for_idle_tick():
    visited = Counter()
    completed = asyncio.Event()

    async def discover():
        return range(45)

    async def turn(tenant):
        visited[tenant] += 1
        if len(visited) == 45 and min(visited.values()) >= 3:
            completed.set()
        return True

    # A one-second empty-tenant delay must not limit actual ready work.
    task = asyncio.create_task(TenantScheduler(discover, turn, concurrency=2, tick=1).run())
    try:
        await asyncio.wait_for(completed.wait(), 0.5)
        assert max(visited.values()) - min(visited.values()) <= 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_idle_backoff_is_bounded_and_resets_after_work():
    times = []
    complete = asyncio.Event()

    async def discover():
        return {1}

    async def turn(tenant):
        times.append(asyncio.get_running_loop().time())
        if len(times) == 6:
            complete.set()
        return len(times) == 4

    task = asyncio.create_task(TenantScheduler(discover, turn, tick=0.04, max_idle=0.08).run())
    try:
        await asyncio.wait_for(complete.wait(), 1)
        gaps = [later-earlier for earlier, later in zip(times, times[1:])]
        assert gaps[0] >= 0.035 and min(gaps[1:3]) >= 0.075
        assert gaps[3] < 0.04  # A worked turn wakes immediately.
        assert 0.035 <= gaps[4] < 0.08  # Its next empty turn restarts the backoff.
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.parametrize("kwargs", [{"tick": 0}, {"refresh": -1}, {"max_idle": float("inf")}])
def test_scheduler_rejects_unbounded_or_spin_polling_configuration(kwargs):
    with pytest.raises(ValueError):
        TenantScheduler(None, None, **kwargs)
