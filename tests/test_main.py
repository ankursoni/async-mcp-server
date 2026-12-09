"""Unit tests for the worker lifespan in app.main (no database or server)."""

import asyncio

from app.main import worker_lifespan


class _FakeProvider:
    def __init__(self, provider_type: str):
        self.provider_type = provider_type
        self.started = asyncio.Event()
        self.cancelled = False

    async def run(self) -> None:
        self.started.set()
        try:
            await asyncio.Event().wait()  # a worker runs until cancelled
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class _FakeRepository:
    def __init__(self):
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_lifespan_starts_one_worker_per_provider_and_stops_them():
    providers = [_FakeProvider("a"), _FakeProvider("b")]
    repository = _FakeRepository()

    async with worker_lifespan(providers, repository)(server=None) as state:
        assert state == {}
        await asyncio.wait_for(
            asyncio.gather(*(p.started.wait() for p in providers)), timeout=1
        )
        assert not repository.closed

    assert all(p.cancelled for p in providers)
    assert repository.closed


async def test_lifespan_shuts_down_cleanly_when_a_worker_already_failed():
    class _Broken(_FakeProvider):
        async def run(self) -> None:
            raise RuntimeError("worker crashed")

    healthy = _FakeProvider("ok")
    repository = _FakeRepository()

    async with worker_lifespan([_Broken("bad"), healthy], repository)(server=None):
        await asyncio.wait_for(healthy.started.wait(), timeout=1)

    assert healthy.cancelled
    assert repository.closed
