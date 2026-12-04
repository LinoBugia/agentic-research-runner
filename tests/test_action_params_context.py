"""The context of an agent names no role it was not given (Auftrag W4c-07 §6.5, Sammlung N40):
without a role „Du bist `solver`.“, with a role as before; the line on group chats is left out
only in an action run; the heading of the context is „## Kontext“. No model, no login.
"""

from pathlib import Path

import pytest
from mcp_kit import make_api
from test_action_run import HAND_IN, action_workfolder, request, scanned

from arr.backends.claude import CONTEXT_HEADING
from arr.models import ResolvedRun, WorkspaceMode
from arr.runs.prepare import _research_block


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return action_workfolder(tmp_path, arr_home, monkeypatch)


def resolved(agents: list[dict], groupchats: list[dict] | None = None) -> ResolvedRun:
    base = {"provider": "claude", "model": "m", "auth": "p"}
    return ResolvedRun.model_validate(
        {
            "project": "demo",
            "task": "x",
            "topology": {"kind": "phases"},
            "limits": {},
            "approvals": {},
            "agents": [{**base, **a} for a in agents],
            "groupchats": groupchats or [],
        }
    )


def test_the_heading_is_kontext() -> None:
    assert CONTEXT_HEADING == "## Kontext"


async def test_an_action_run_names_no_role_and_no_group_chat(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    started = await api.start_action_run(request())
    await scanned(api, started.run_id, wf)
    context = (wf / "runs" / started.run_id / "agents" / "solver" / "context.md").read_text("utf-8")
    assert "- Du bist `solver`.\n" in context
    assert "Rolle" not in context.split("<!-- /arr:research-agent -->")[0]
    assert "Gruppenchat" not in context
    await api.close()


def test_a_run_without_a_skill_names_no_role_but_keeps_the_group_chat_line() -> None:
    run = resolved([{"id": "solver", "base_id": "solver"}])
    block = _research_block("r1", run, run.agents[0], WorkspaceMode.COPY)
    assert "- Du bist `solver`.\n" in block and "(Rolle:" not in block
    assert "- Du bist in keinem Gruppenchat." in block


def test_a_flow_with_roles_names_them_as_before() -> None:
    run = resolved(
        [
            {"id": "m-1", "base_id": "m", "role": "roles/m.md", "channels": ["main"]},
            {"id": "critic", "base_id": "critic", "role": "roles/critic.md", "channels": ["main"]},
            {"id": "helfer", "base_id": "helfer", "channels": ["main"]},
        ],
        [{"name": "main", "members": ["m-1", "critic", "helfer"], "mode": "rounds"}],
    )
    block = _research_block("r1", run, run.agents[0], WorkspaceMode.COPY)
    assert "- Du bist `m-1` (Rolle: `m`)." in block
    assert "  - `critic` (Rolle: `critic`)\n" in block
    assert "  - `helfer`\n" in block  # no role set: none named
    assert "  - `main`" in block and "keinem Gruppenchat" not in block
    helfer = _research_block("r1", run, run.agents[2], WorkspaceMode.COPY)
    assert "- Du bist `helfer`.\n" in helfer


def test_an_anonymous_channel_still_hides_the_others() -> None:
    run = resolved(
        [
            {"id": "a", "base_id": "a", "channels": ["blind"]},
            {"id": "b", "base_id": "b", "channels": ["blind"]},
        ],
        [{"name": "blind", "members": ["a", "b"], "anonymous": True}],
    )
    block = _research_block("r1", run, run.agents[0], WorkspaceMode.COPY)
    assert "- Du bist `a`.\n" in block and "`b`" not in block
    assert "nur als „Mitglied A/B/…“" in block
