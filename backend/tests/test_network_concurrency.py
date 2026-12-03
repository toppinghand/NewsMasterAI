import asyncio
from concurrent.futures import ThreadPoolExecutor
from itertools import count

import pytest
from pydantic import ValidationError

from backend.app import db, metrics, scheduler, workspace


@pytest.fixture
def settings_db(tmp_path):
    prior = db.DATA_DIR, db.engine
    db.configure(tmp_path)
    workspace.init()
    try:
        yield
    finally:
        metrics.set_outbound_limit(metrics.DEFAULT_OUTBOUND_LIMIT)
        db.engine.dispose()
        db.DATA_DIR, db.engine = prior


def set_workers(workers):
    return workspace.patch_settings(workspace.Settings(network_workers=workers))


def test_48_simultaneous_loopback_connections_share_cap_and_shrink(settings_db):
    with pytest.raises(ValidationError):
        workspace.Settings(network_workers=49)

    async def exercise():
        entered = asyncio.Queue()
        closed = asyncio.Queue()

        async def echo(reader, writer):
            tag = await reader.readline()
            writer.write(tag)
            await writer.drain()
            await reader.read()
            writer.close()
            await writer.wait_closed()
            await closed.put(tag)

        async with await asyncio.start_server(echo, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            release = [asyncio.Event() for _ in range(51)]

            async def request(i, service):
                async with metrics.outbound(service):
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    try:
                        tag = f"{i}\n".encode()
                        writer.write(tag)
                        await writer.drain()
                        assert await reader.readline() == tag
                        await entered.put(i)
                        await release[i].wait()
                    finally:
                        writer.close()
                        await writer.wait_closed()

            pending = [
                asyncio.create_task(request(i, "openai" if i < 48 else "bark"))
                for i in range(50)
            ]
            # 老库默认出站 4，同时保持 3 个调度工作位。
            initial = {await entered.get() for _ in range(4)}
            assert initial == set(range(4)) and workspace.settings()["network_workers"] == 3
            assert entered.empty()
            assert (await asyncio.to_thread(set_workers, 48))["network_workers"] == 48
            assert {await entered.get() for _ in range(44)} == set(range(4, 48))
            assert entered.empty() and metrics.snapshot()["in_flight"] == 48

            pending[48].cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending[48]
            await asyncio.to_thread(set_workers, 2)
            for i in range(46):
                release[i].set()
            await asyncio.gather(*pending[:46])
            assert metrics.snapshot()["in_flight"] == 2 and entered.empty()
            release[46].set()
            assert await entered.get() == 49
            assert metrics.snapshot()["in_flight"] == 2
            pending.append(asyncio.create_task(request(50, "news")))
            for i in (47, 49, 50):
                release[i].set()
            await asyncio.gather(pending[47], pending[49], pending[50])
            assert await entered.get() == 50 and metrics.snapshot()["in_flight"] == 0
            for _ in range(50):
                await closed.get()

    asyncio.run(asyncio.wait_for(exercise(), 12))


def test_global_worker_setting_survives_restart_and_concurrent_saves(settings_db):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(set_workers, [1, 8, 16, 48]))
    saved = workspace.settings()["network_workers"]
    assert metrics._capacity == saved
    metrics.set_outbound_limit(4)
    workspace.init()
    assert metrics._capacity == saved


def test_scheduler_workers_drain_current_jobs_before_shrinking(settings_db, monkeypatch):
    ids = count(1)
    monkeypatch.setattr(scheduler, "claim", lambda: next(ids))

    async def exercise():
        runner = scheduler.Runner()
        runner.sample_due = float("inf")
        hold = asyncio.Event()
        runner.plan_task = runner.flush_task = asyncio.create_task(hold.wait())
        first, second = asyncio.Event(), asyncio.Event()
        entered = asyncio.Queue()

        async def execute(item):
            await entered.put(item)
            await (first if item <= 48 else second).wait()

        monkeypatch.setattr(scheduler, "execute", execute)
        set_workers(48)
        await runner.tick()
        assert {await entered.get() for _ in range(48)} == set(range(1, 49))
        set_workers(2)
        await runner.tick()
        first.set()
        assert {await entered.get() for _ in range(2)} == {49, 50}
        await asyncio.gather(*(task for slot, task in runner.active.items() if slot >= 2))
        assert entered.empty()
        runner.closed = True
        second.set()
        hold.set()
        await asyncio.gather(runner.plan_task, *runner.active.values())

    asyncio.run(asyncio.wait_for(exercise(), 10))
