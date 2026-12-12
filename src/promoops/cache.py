"""Read-through Redis cache for typed results (spec 5, FR-5-4).

- Values are Pydantic models serialised to JSON, so a cached result keeps its own `retrieved_at`: freshness
  shown to users stays honest.
- Redis is an optimisation, never a dependency: any Redis error degrades to a direct load.
- Keys are built from validated identifiers only (callers pass patterns-checked values).
- Single-flight per key within a process: concurrent misses share one upstream load (review R5-07).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from promoops import telemetry

logger = logging.getLogger(__name__)


class ReadThroughCache:
    def __init__(self, redis: Any | None, *, namespace: str = "promoops:cache") -> None:
        self._redis = redis
        self._ns = namespace
        self.hits = 0
        self.misses = 0
        self._inflight: dict[str, asyncio.Lock] = {}

    async def get_or_load[M: BaseModel](
        self, key: str, ttl_seconds: int, model: type[M], loader: Callable[[], Awaitable[M]]
    ) -> M:
        full = f"{self._ns}:{key}"
        cached = await self._read(full, key, model)
        if cached is not None:
            return cached
        lock = self._inflight.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                # Whoever waited for the lock finds the value the first caller just stored. This second look
                # is not a new lookup for the metrics: the caller's lookup was already counted.
                cached = await self._read(full, key, model, count=False)
                if cached is not None:
                    return cached
                return await self._load(full, key, ttl_seconds, loader)
        finally:
            if not lock.locked():
                self._inflight.pop(key, None)

    async def _read[M: BaseModel](
        self, full: str, key: str, model: type[M], *, count: bool = True
    ) -> M | None:
        """Each lookup is counted once, as hit, miss or error (review R6a-10)."""
        if self._redis is None:
            if count:
                telemetry.record_cache("miss")
            return None
        try:
            raw = await self._redis.get(full)
        except Exception:  # noqa: BLE001 - degrade to a direct load
            logger.warning("cache_unavailable", extra={"key": key})
            if count:
                telemetry.record_cache("error")
            return None
        if raw is not None:
            try:
                value = model.model_validate_json(raw)
            except ValueError:
                logger.warning("cache_entry_invalid", extra={"key": key})
            else:
                self.hits += 1
                if count:
                    telemetry.record_cache("hit")
                logger.info("cache_hit", extra={"key": key})
                return value
        if count:
            telemetry.record_cache("miss")
        return None

    async def _load[M: BaseModel](
        self, full: str, key: str, ttl_seconds: int, loader: Callable[[], Awaitable[M]]
    ) -> M:
        self.misses += 1
        value = await loader()
        if self._redis is not None:
            try:
                await self._redis.set(full, value.model_dump_json(), ex=ttl_seconds)
            except Exception:  # noqa: BLE001 - caching is best effort
                logger.warning("cache_unavailable", extra={"key": key})
        logger.info("cache_miss", extra={"key": key})
        return value
