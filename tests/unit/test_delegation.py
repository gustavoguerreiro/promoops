"""Spec 4a: token exchange source and the API's delegated agent routes (AC4a-04), with test JWTs and fakes."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from promoops.agent.delegation import StoredRun, StoredStep
from promoops.agent.orchestrator import AgentRunResult
from promoops.agent.toolbox import ExchangeTokenSource, ScopeNotGrantedError, TokenLifetimeError
from promoops.api.app import create_api_app
from promoops.db.models import AgentRun
from tests.agent_fakes import NOW
from tests.conftest import JwksServer, TokenFactory, make_settings, make_validator

API_AUD = "promoops-api"
URL = "/api/v1/agent/runs"


# ------------------------------------------------------------------------------------------- exchange


def exchanger(respond: Any, requests: list[httpx.Request] | None = None) -> ExchangeTokenSource:
    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return respond(request)

    return ExchangeTokenSource("http://kc.test/token", "promoops-agent", "agent-secret", "USER.TOKEN",
                               min_validity_seconds=150, transport=httpx.MockTransport(handler))  # fmt: skip


async def test_exchange_request_shape_and_success() -> None:
    requests: list[httpx.Request] = []
    body = {"access_token": "DELEGATED", "expires_in": 280, "scope": "orders:read"}
    token = await exchanger(lambda _: httpx.Response(200, json=body), requests).token_for("orders:read")
    assert token == "DELEGATED"
    form = dict(x.split("=", 1) for x in requests[0].content.decode().split("&"))
    assert form["grant_type"] == "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Atoken-exchange"
    assert form["subject_token"] == "USER.TOKEN" and form["scope"] == "orders%3Aread"
    assert requests[0].headers["Authorization"].startswith("Basic ")  # the agent authenticates itself


async def test_scope_not_granted_and_short_lifetime_are_refused() -> None:
    no_scope = {"access_token": "T", "expires_in": 280, "scope": ""}
    with pytest.raises(ScopeNotGrantedError) as exc:
        await exchanger(lambda _: httpx.Response(200, json=no_scope)).token_for("orders:read")
    assert exc.value.reason == "NOT_PERMITTED_FOR_USER"
    short = {"access_token": "T", "expires_in": 100, "scope": "orders:read"}
    with pytest.raises(TokenLifetimeError):
        await exchanger(lambda _: httpx.Response(200, json=short)).token_for("orders:read")
    with pytest.raises(httpx.HTTPStatusError):
        await exchanger(lambda _: httpx.Response(400, json={"error": "invalid_token"})).token_for(
            "orders:read"
        )


# ------------------------------------------------------------------------------------------- API routes


class FakeRunner:
    def __init__(self, *, block: asyncio.Event | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.block = block
        self.four_started = asyncio.Event()

    @property
    def timeout_seconds(self) -> float:
        return 120.0

    async def run(self, question: str, *, requested_by: str, subject_token: str) -> AgentRunResult:
        self.calls.append((question, requested_by, subject_token))
        if len(self.calls) >= 4:
            self.four_started.set()
        if self.block is not None:
            await self.block.wait()
        return AgentRunResult(run_id=uuid.uuid4(), question=question, status="completed", answer="ok",
                              mode="scripted", model="scripted-v1", provider_label="Scripted (simulated)",
                              started_at=NOW, estimated_cost_usd=Decimal("0"))  # fmt: skip


class FakeReader:
    def __init__(self) -> None:
        self.runs: dict[uuid.UUID, StoredRun] = {}

    def add(self, owner: str) -> uuid.UUID:
        run_id = uuid.uuid4()
        row = AgentRun(id=run_id, requested_by=owner, status="completed", answer="hi", mode="scripted",
                       provider_label="p", ungrounded_figures=[], unavailable_servers={}, model_turns=1,
                       tool_calls=0, input_tokens=0, output_tokens=0, estimated_cost_usd=Decimal("0"))  # fmt: skip
        self.runs[run_id] = StoredRun(row, [StoredStep(1, "model_turn", "scripted-v1", "end_turn", None, 3)])
        return run_id

    async def get(self, run_id: uuid.UUID, *, requested_by: str) -> StoredRun | None:
        stored = self.runs.get(run_id)
        return stored if stored and stored.run.requested_by == requested_by else None


@pytest.fixture
async def api(jwks: dict[str, Any]) -> AsyncIterator[tuple[httpx.AsyncClient, FakeRunner, FakeReader]]:
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    runner, reader = FakeRunner(), FakeReader()
    app = create_api_app(make_settings("postgresql+asyncpg://u:p@unused/db"), session_factory=async_sessionmaker(),
                         validator=make_validator(API_AUD, jwks_http), agent_runner=runner, agent_reader=reader)  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        yield client, runner, reader
    await jwks_http.aclose()


def user_token(make_token: TokenFactory, **kw: Any) -> str:
    args: dict[str, Any] = {"audience": [API_AUD, "promoops-agent"], "scope": "agent:run",
                            "subject": "rita-sub", "azp": "promoops-e2e-login"}  # fmt: skip
    return make_token(**{**args, **kw})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_delegated_run_uses_the_callers_identity_and_token(api: Any, make_token: TokenFactory) -> None:
    client, runner, _ = api
    token = user_token(make_token)
    resp = await client.post(URL, json={"question": "Can we ship?"}, headers=bearer(token))
    assert resp.status_code == 200 and resp.json()["status"] == "completed"
    assert runner.calls == [("Can we ship?", "user:rita-sub", token)]


@pytest.mark.parametrize(("kwargs", "status", "code"), [
    ({"scope": "inventory:read"}, 403, "FORBIDDEN"),
    ({"azp": "promoops-agent", "subject": "service-account-promoops-agent"}, 403, "HUMAN_TOKEN_REQUIRED"),
    ({"expires_in": 20}, 401, "TOKEN_EXPIRES_TOO_SOON"),
    ({"audience": "http://localhost:8102/mcp"}, 401, "UNAUTHENTICATED"),
])  # fmt: skip
async def test_run_rejections(
    api: Any, make_token: TokenFactory, kwargs: dict[str, Any], status: int, code: str
) -> None:
    client, runner, _ = api
    resp = await client.post(URL, json={"question": "q"}, headers=bearer(user_token(make_token, **kwargs)))
    assert (resp.status_code, resp.json()["title"]) == (status, code)
    assert runner.calls == []


async def test_missing_token_and_bad_body(api: Any, make_token: TokenFactory) -> None:
    client, runner, _ = api
    assert (await client.post(URL, json={"question": "q"})).status_code == 401
    extra = await client.post(URL, json={"question": "q", "requested_by": "user:olivia"},
                              headers=bearer(user_token(make_token)))  # fmt: skip
    assert extra.status_code == 422  # identity cannot be supplied in the body
    assert (
        await client.post(URL, json={"question": ""}, headers=bearer(user_token(make_token)))
    ).status_code == 422
    # Whitespace only: 422, not a 500 from the orchestrator (review R4a-03).
    blank = await client.post(URL, json={"question": "   \n "}, headers=bearer(user_token(make_token)))
    assert blank.status_code == 422
    assert runner.calls == []


async def test_concurrency_limit(api: Any, make_token: TokenFactory, jwks: dict[str, Any]) -> None:
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    gate = asyncio.Event()
    runner = FakeRunner(block=gate)
    app = create_api_app(make_settings("postgresql+asyncpg://u:p@unused/db"), session_factory=async_sessionmaker(),
                         validator=make_validator(API_AUD, jwks_http), agent_runner=runner, agent_reader=FakeReader())  # fmt: skip
    # Four distinct users fill the four global slots; a fifth request is refused, not queued.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        first = [
            asyncio.create_task(
                client.post(
                    URL, json={"question": f"q{i}"}, headers=bearer(user_token(make_token, subject=f"u{i}"))
                )
            )
            for i in range(4)
        ]
        headers = bearer(user_token(make_token, subject="u5"))
        await asyncio.wait_for(runner.four_started.wait(), timeout=10)
        busy = await client.post(URL, json={"question": "q5"}, headers=headers)
        gate.set()
        done = await asyncio.gather(*first)
    await jwks_http.aclose()
    assert busy.status_code == 429 and busy.json()["title"] == "AGENT_BUSY"
    assert [r.status_code for r in done] == [200, 200, 200, 200]


async def test_runs_are_readable_only_by_their_owner(api: Any, make_token: TokenFactory) -> None:
    client, _, reader = api
    mine = reader.add("user:rita-sub")
    theirs = reader.add("user:sam-sub")
    own = await client.get(f"{URL}/{mine}", headers=bearer(user_token(make_token)))
    assert own.status_code == 200 and own.json()["steps"][0]["kind"] == "model_turn"
    assert "arguments" not in json.dumps(own.json()["steps"])
    other = await client.get(f"{URL}/{theirs}", headers=bearer(user_token(make_token)))
    missing = await client.get(f"{URL}/{uuid.uuid4()}", headers=bearer(user_token(make_token)))
    assert (
        other.status_code == missing.status_code == 404 and other.json()["title"] == missing.json()["title"]
    )


async def test_one_user_cannot_hold_every_slot(jwks: dict[str, Any], make_token: TokenFactory) -> None:
    """Review R4a-06: per-user cap (2) below the global cap (4)."""
    jwks_http = httpx.AsyncClient(transport=httpx.MockTransport(JwksServer(jwks).handler))
    gate = asyncio.Event()
    runner = FakeRunner(block=gate)
    app = create_api_app(make_settings("postgresql+asyncpg://u:p@unused/db"), session_factory=async_sessionmaker(),
                         validator=make_validator(API_AUD, jwks_http), agent_runner=runner, agent_reader=FakeReader())  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api.test"
    ) as client:
        headers = bearer(user_token(make_token))
        held = [
            asyncio.create_task(client.post(URL, json={"question": f"q{i}"}, headers=headers))
            for i in range(2)
        ]
        while len(runner.calls) < 2:  # noqa: ASYNC110 - bounded by the two requests just started
            await asyncio.sleep(0.01)
        third = await client.post(URL, json={"question": "q3"}, headers=headers)
        other = asyncio.create_task(
            client.post(
                URL, json={"question": "o"}, headers=bearer(user_token(make_token, subject="sam-sub"))
            )
        )
        while len(runner.calls) < 3:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        gate.set()
        results = await asyncio.gather(*held, other)
    await jwks_http.aclose()
    assert third.status_code == 429 and [r.status_code for r in results] == [200, 200, 200]


async def test_expiring_token_gets_a_bearer_challenge(api: Any, make_token: TokenFactory) -> None:
    client, _, _ = api
    resp = await client.post(
        URL, json={"question": "q"}, headers=bearer(user_token(make_token, expires_in=10))
    )
    assert resp.status_code == 401 and resp.headers["WWW-Authenticate"].startswith(
        'Bearer error="invalid_token"'
    )


async def test_get_returns_the_runs_quotes(api: Any, make_token: TokenFactory) -> None:
    """Review R4a-07."""
    from promoops.agent.delegation import StoredQuote

    client, _, reader = api
    run_id = reader.add("user:rita-sub")
    stored = reader.runs[run_id]
    quote = StoredQuote(uuid.uuid4(), "FEASIBLE", Decimal("11185.66"), "USD", NOW)
    reader.runs[run_id] = StoredRun(stored.run, stored.steps, [quote])
    body = (await client.get(f"{URL}/{run_id}", headers=bearer(user_token(make_token)))).json()
    assert [(q["verdict"], q["grand_total"]) for q in body["quotes"]] == [("FEASIBLE", "11185.66")]


class _Odd(Exception):
    reason = "free text from some library"


async def test_unavailable_reasons_are_codes_never_free_text() -> None:
    """Review R4a-04: only our own exceptions supply a reason code."""
    from promoops.agent.toolbox import McpServerSpec, McpToolbox

    class Tokens:
        async def token_for(self, scope: str, optional: tuple[str, ...] = ()) -> str:
            if scope == "orders:read":
                raise ScopeNotGrantedError(scope)
            raise _Odd("boom")

    servers = [McpServerSpec("orders", "http://unused/mcp", "orders:read"),
               McpServerSpec("catalog", "http://unused/mcp", "catalog:read")]  # fmt: skip
    async with McpToolbox.connect(servers, Tokens(), correlation_id="c0ffee00-0000") as box:
        assert box.unavailable_servers == {"orders": "NOT_PERMITTED_FOR_USER", "catalog": "_Odd"}
