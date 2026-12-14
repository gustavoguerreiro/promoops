"""Closed-loop load test against the running Compose stack (spec 7a, FR-7a-2).

    uv run --env-file .env python scripts/perf/load.py [--clients 8] [--seconds 20]

Each scenario runs N concurrent clients for a fixed time after a short warm-up; every client sends its next
request when the previous one returns. It reports throughput and latency percentiles, measured end to end on
this machine, and nothing else: no extrapolation.
"""

import argparse
import asyncio
import os
import platform
import statistics
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from promoops.clients.inventory_mcp import (
    ClientCredentials,
    connect_inventory_mcp,
    fetch_client_credentials_token,
)

API = "http://localhost:8000"
TOKEN_URL = "http://localhost:8180/realms/promoops/protocol/openid-connect/token"  # noqa: S105 - a URL
SKUS = ["MUG-200-WHT", "WB-100-BLUE", "PEN-300-BLK", "BAG-600-GRY", "TUM-500-NAVY"]


@dataclass
class Result:
    name: str
    latencies_ms: list[float]
    errors: int
    seconds: float

    def row(self) -> str:
        lat = sorted(self.latencies_ms)
        q = statistics.quantiles(lat, n=100) if len(lat) >= 100 else None

        def pct(p: int) -> str:
            return f"{q[p - 1]:.1f}" if q else "n/a"

        rps = len(lat) / self.seconds
        return f"| {self.name} | {len(lat)} | {self.errors} | {rps:.1f} | {pct(50)} | {pct(95)} | {pct(99)} |"


async def run_scenario(
    name: str,
    clients: int,
    seconds: float,
    make_client: Callable[
        [], Awaitable[tuple[Callable[[int], Awaitable[None]], Callable[[], Awaitable[None]]]]
    ],
    warmup: float = 3.0,
) -> Result:
    latencies: list[float] = []
    errors = 0
    start_measuring = time.perf_counter() + warmup
    stop = start_measuring + seconds

    async def worker(i: int) -> None:
        nonlocal errors
        call, close = await make_client()
        try:
            n = 0
            while time.perf_counter() < stop:
                t0 = time.perf_counter()
                try:
                    await call(i + n)
                    ok = True
                except Exception:  # noqa: BLE001 - counted, not raised
                    ok = False
                t1 = time.perf_counter()
                if t0 >= start_measuring:
                    if ok:
                        latencies.append((t1 - t0) * 1000)
                    else:
                        errors += 1
                n += 1
        finally:
            await close()

    await asyncio.gather(*(worker(i) for i in range(clients)))
    return Result(name, latencies, errors, seconds)


def password_token(user: str) -> str:
    resp = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "username": user,
            "password": os.environ["DEMO_USERS_PASSWORD"],
            "scope": "agent:run inventory:read orders:read logistics:read orders:approve audit:read",
        },
        auth=("promoops-e2e-login", os.environ["E2E_LOGIN_CLIENT_SECRET"]),
    )
    resp.raise_for_status()
    return str(resp.json()["access_token"])


def http_scenario(
    path_for: Callable[[int], str], token: str
) -> Callable[[], Awaitable[tuple[Callable[[int], Awaitable[None]], Callable[[], Awaitable[None]]]]]:
    async def make() -> tuple[Callable[[int], Awaitable[None]], Callable[[], Awaitable[None]]]:
        http = httpx.AsyncClient(base_url=API, headers={"Authorization": f"Bearer {token}"}, timeout=30)

        async def call(i: int) -> None:
            (await http.get(path_for(i))).raise_for_status()

        return call, http.aclose

    return make


def mcp_scenario(
    token: str,
) -> Callable[[], Awaitable[tuple[Callable[[int], Awaitable[None]], Callable[[], Awaitable[None]]]]]:
    async def make() -> tuple[Callable[[int], Awaitable[None]], Callable[[], Awaitable[None]]]:
        ctx = connect_inventory_mcp("http://localhost:8101/mcp", token)
        client = await ctx.__aenter__()

        async def call(i: int) -> None:
            await client.check_stock_availability(SKUS[i % len(SKUS)], 500 + (i % 7) * 250)

        async def close() -> None:
            await ctx.__aexit__(None, None, None)

        return call, close

    return make


def _commit() -> str:
    out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False)  # noqa: S607
    return out.stdout.strip()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--seconds", type=float, default=20.0)
    args = parser.parse_args()

    agent = ClientCredentials(
        TOKEN_URL, "promoops-demo-agent", os.environ["DEMO_AGENT_CLIENT_SECRET"], "inventory:read"
    )
    mcp_token = await fetch_client_credentials_token(agent)
    human = password_token("olivia.ops")

    scenarios = [
        ("MCP check_stock_availability (NFR-07)", mcp_scenario(mcp_token)),
        (
            "API GET /api/v1/inventory/availability",
            http_scenario(
                lambda i: (
                    f"/api/v1/inventory/availability?sku={SKUS[i % len(SKUS)]}&quantity={500 + (i % 7) * 250}"
                ),
                human,
            ),
        ),
        ("API GET /api/v1/overview (dashboard)", http_scenario(lambda i: "/api/v1/overview", human)),
        (
            "API GET /api/v1/audit/tool-invocations?limit=200",
            http_scenario(lambda i: "/api/v1/audit/tool-invocations?limit=200", human),
        ),
    ]
    commit = await asyncio.to_thread(_commit)
    print(
        f"commit {commit}, {platform.system()} {platform.release()}, {os.cpu_count()} logical CPUs, "
        f"{args.clients} concurrent clients, {args.seconds:g} s per scenario after a 3 s warm-up\n"
    )
    print("| Scenario | Requests | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |")
    print("|---|---|---|---|---|---|---|")
    for name, make in scenarios:
        result = await run_scenario(name, args.clients, args.seconds, make)
        print(result.row(), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
