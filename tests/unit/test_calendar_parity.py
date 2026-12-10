"""Review R3-03: logistics-mcp and the agent use the same holiday calendar unless both are overridden."""

import pathlib
from datetime import date

import pytest

from promoops.agent.config import AgentSettings
from promoops.logistics.holidays import DEFAULT_BUSINESS_HOLIDAYS
from tests.conftest import make_settings


def test_server_and_agent_default_to_the_shared_holidays() -> None:
    assert list(DEFAULT_BUSINESS_HOLIDAYS) == AgentSettings().business_holidays
    assert date(2026, 12, 25) in DEFAULT_BUSINESS_HOLIDAYS
    assert make_settings("postgresql+asyncpg://u:p@h/db").business_holidays == list(DEFAULT_BUSINESS_HOLIDAYS)


def test_agent_reads_the_same_override_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROMOOPS_BUSINESS_HOLIDAYS", '["2026-12-24"]')
    assert AgentSettings().business_holidays == [date(2026, 12, 24)]


def test_compose_does_not_fork_the_calendar() -> None:
    compose = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
    assert "BUSINESS_HOLIDAYS:" not in compose.read_text(encoding="utf-8")
