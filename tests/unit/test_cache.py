"""Read-through cache (spec 5, FR-5-4): honest freshness, and Redis is never a dependency."""

from datetime import UTC, datetime

from pydantic import BaseModel

from promoops.cache import ReadThroughCache


class Result(BaseModel):
    value: int
    retrieved_at: datetime


class FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.fail = fail

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise ConnectionError("redis down")
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.store[key], self.ttls[key] = value, ex


class Loader:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> Result:
        self.calls += 1
        return Result(value=self.calls, retrieved_at=datetime(2026, 12, 11, 12, 0, self.calls, tzinfo=UTC))


async def test_second_read_is_served_from_cache_with_original_retrieved_at() -> None:
    redis, load = FakeRedis(), Loader()
    cache = ReadThroughCache(redis)
    first = await cache.get_or_load("orders:open", 30, Result, load)
    second = await cache.get_or_load("orders:open", 30, Result, load)
    assert load.calls == 1 and second == first
    # The cached value still says when the upstream system was actually read.
    assert second.retrieved_at == datetime(2026, 12, 11, 12, 0, 1, tzinfo=UTC)
    assert redis.ttls == {"promoops:cache:orders:open": 30}
    assert (cache.hits, cache.misses) == (1, 1)


async def test_keys_do_not_collide() -> None:
    cache, load = ReadThroughCache(FakeRedis()), Loader()
    a = await cache.get_or_load("order-status:PO-1", 60, Result, load)
    b = await cache.get_or_load("order-status:PO-2", 60, Result, load)
    assert (a.value, b.value, load.calls) == (1, 2, 2)


async def test_redis_failure_degrades_to_direct_load() -> None:
    cache, load = ReadThroughCache(FakeRedis(fail=True)), Loader()
    assert (await cache.get_or_load("k", 30, Result, load)).value == 1
    assert (await cache.get_or_load("k", 30, Result, load)).value == 2


async def test_corrupt_entry_is_ignored_and_replaced() -> None:
    redis, load = FakeRedis(), Loader()
    redis.store["promoops:cache:k"] = '{"value": "not-a-number"}'
    cache = ReadThroughCache(redis)
    assert (await cache.get_or_load("k", 30, Result, load)).value == 1
    assert Result.model_validate_json(redis.store["promoops:cache:k"]).value == 1


async def test_no_redis_configured() -> None:
    cache, load = ReadThroughCache(None), Loader()
    await cache.get_or_load("k", 30, Result, load)
    await cache.get_or_load("k", 30, Result, load)
    assert load.calls == 2


async def test_concurrent_misses_share_one_load() -> None:
    import asyncio

    calls = 0

    async def slow() -> Result:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return Result(value=calls, retrieved_at=datetime(2026, 12, 11, tzinfo=UTC))

    cache = ReadThroughCache(FakeRedis())
    results = await asyncio.gather(*(cache.get_or_load("orders:open", 30, Result, slow) for _ in range(5)))
    assert calls == 1 and {r.value for r in results} == {1}
