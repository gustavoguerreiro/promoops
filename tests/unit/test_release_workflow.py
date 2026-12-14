"""The release workflow runs with write tokens, so its trigger guard is checked here (review R7S-01)."""

from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"
GUARDS = (
    "github.event.workflow_run.event == 'push'",
    "github.event.workflow_run.head_branch == 'main'",
    "github.event.workflow_run.head_repository.full_name == github.repository",
)


def _jobs() -> dict[str, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs: dict[str, Any] = doc["jobs"]
    return jobs


def test_every_job_with_write_permissions_refuses_forks_and_pull_requests() -> None:
    for name, job in _jobs().items():
        writes = [k for k, v in (job.get("permissions") or {}).items() if v == "write"]
        assert writes, f"{name}: every release job writes something"
        for guard in GUARDS:
            assert guard in job.get("if", ""), f"{name} lacks the guard {guard!r}"


def test_promotion_runs_trusted_code_from_main() -> None:
    steps = _jobs()["promote"]["steps"]
    checkout = steps[0]
    assert checkout["with"]["ref"] == "main" and checkout["with"]["fetch-depth"] == 0
    assert any("merge-base --is-ancestor" in step.get("run", "") for step in steps)
