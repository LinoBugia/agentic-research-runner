"""W4c-04: what an action run leaves as it was and what it shares with `start_run`.

Existing runs unchanged: context, working folder and package of a run with a skill and of a run
without one, character for character against a fixed expectation made by the code before
action runs (`tests/fixtures/runs_before_action_runs.json`, A10). The start goes through every
check of `start_run` (A11); the agent gets no new right to read (A12); no way through MCP starts
an action run (A14). No model, no login.
"""

import inspect
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api, spec
from test_action_run import HAND_IN, action_workfolder, request

from arr.models import RunInput, WorkspaceMode
from arr.permissions.policy import RunPaths, profile_for
from arr.runs.launch import plan_run_input
from arr.runs.phases.view import ACTION_RUN, render_assignment
from arr.runs.prepare import prepare_run
from arr.service.api_models import ApiException, ErrorCode, Provider
from arr.service.real_api.runs import form_input

FIXTURE = Path(__file__).parent / "fixtures" / "runs_before_action_runs.json"
PROJECT_MD = "# Projekt\n\nText.\n\n<!-- arr:user-agent -->\n## arr\nx\n<!-- /arr:user-agent -->\n"
CASES = {
    "ohne-skill": {"project": "demo", "task_md": "Zeige Lemma A."},
    "skill": {
        "project": "demo",
        "skill": "runde",
        "task_md": "Diskutiert.",
        "params": {"rounds": 1},
    },
}
PACKAGE = {
    "phase": "arbeit",
    "attempt": 1,
    "task": "Arbeite.",
    "research_question": "Zeige A.",
    "submission": {"format": "text", "action": "work"},
}


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return action_workfolder(tmp_path, arr_home, monkeypatch)


def prepared(wf: Path, label: str, n: int) -> Any:
    data, params, _ = form_input(CASES[label])
    data["defaults"] = {"provider": "claude", "model": "claude-sonnet-5-5", "auth": "fake-auth"}
    launch = plan_run_input(RunInput.model_validate(data), workfolder=wf, params=params)
    run_id = f"20261201-120{n}_demo_{label}_abcd"
    return prepare_run(
        wf, launch.run_input, launch.resolved, run_id=run_id, now=datetime(2026, 12, 1, 12, 0)
    )


# --- A10 -----------------------------------------------------------------------------------------


def test_runs_with_and_without_a_skill_are_as_before(wf: Path) -> None:
    (wf / "projects" / "demo" / "CLAUDE.md").write_text(PROJECT_MD, "utf-8")
    out: dict[str, Any] = {}
    for n, label in enumerate(CASES):
        run = prepared(wf, label, n)
        for aid, agent in sorted(run.agents.items()):
            work = agent.work_dir
            out[f"{label}/{aid}/work"] = sorted(str(p.relative_to(work)) for p in work.rglob("*"))
            out[f"{label}/{aid}/generated"] = agent.file.generated_paths
            out[f"{label}/{aid}/context.md"] = (agent.agent_dir / "context.md").read_text("utf-8")
            for name in ("AGENTS.md", "CLAUDE.md"):
                if (work / name).exists():
                    out[f"{label}/{aid}/{name}"] = (work / name).read_text("utf-8")
        meta = json.loads((run.run_dir / "meta.json").read_text("utf-8"))
        assert (meta["action"], meta["inputs"]) == (None, [])
        assert not (run.run_dir / "inputs").exists() and not (run.run_dir / "action").exists()
    out["package"] = render_assignment(PACKAGE)
    out["package-same-texts"] = render_assignment({**PACKAGE, "task": "Zeige A."})
    assert out == json.loads(FIXTURE.read_text("utf-8"))


def test_only_an_action_run_leaves_out_the_task_of_the_run() -> None:
    """Decided by the kind of run (W4c-04.1): a package whose task equals the task of the
    run keeps „Aufgabe des Runs“ as on `main` (in the fixed expectation); only the marker of
    an action run leaves it out."""
    expected = json.loads(FIXTURE.read_text("utf-8"))["package-same-texts"]
    assert render_assignment({**PACKAGE, "task": "Zeige A."}) == expected
    action = render_assignment({**PACKAGE, "task": "Zeige A.", "research_question": ACTION_RUN})
    assert "## Aufgabe des Runs" not in action and action.count("Zeige A.") == 1


FRAGE_YAML = """kind: research-group
version: 1
topology: phases
params:
  frage: { default: "x", doc: "Frage" }
agents:
  - id: m
phases:
  - name: arbeit
    topology: solo
    actions:
      m: { task: tasks/x.md, submission: { format: text } }
"""


async def test_a_skill_whose_task_is_the_question_keeps_the_section(wf: Path) -> None:
    """Review B3: a skill with `tasks/x.md = "{{ params.frage }}"` and the same task."""
    from mcp_kit import group_skill, until_final
    from run_kit import room, turns

    folder = group_skill(wf, "frage", FRAGE_YAML)
    (folder / "tasks" / "x.md").write_text("{{ params.frage }}", "utf-8")
    hand_in = turns([room("submit", status="done", summary="ok", body="ok")])
    api = make_api(wf, {"m": hand_in})
    started = await api.start_run(
        {"project": "demo", "skill": "frage", "task_md": "Wie?", "params": {"frage": "Wie?"}}
    )
    await until_final(api, started.run_id)
    from arr.room.store import RoomStore

    assignment = RoomStore(wf / "runs" / started.run_id).assignment("m")
    assert assignment is not None
    text = render_assignment(assignment.context)
    assert "## Aufgabe des Runs" in text and text.count("Wie?") == 2
    await api.close()


# --- A11: the checks of start_run ----------------------------------------------------------------


async def test_the_start_goes_through_the_checks_of_start_run(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"auth": "gibt-es-nicht"}, "auth", "Profil"),
        ({"provider": Provider.CODEX}, "auth", ""),  # no ChatGPT profile: no model, no login
        ({"decider": "gatekeeper"}, "decider", "gatekeeper"),
        ({"read_dirs": ["run:quatsch"]}, "read_dirs", ""),
        ({"turns_per_agent": 0}, "turns_per_agent", ""),
        ({"model": "gpt-5.5"}, "model", "Modell"),
    ]
    for change, field, word in cases:
        preview = await api.preview_action_start(request(**change))
        assert preview.issues, change
        assert field in [i.path for i in preview.issues], (change, preview.issues)
        assert word in " ".join(i.message for i in preview.issues), change
        with pytest.raises(ApiException) as error:
            await api.start_action_run(request(**change))
        assert error.value.error.code is ErrorCode.CONFIG_INVALID
        assert error.value.error.issues == preview.issues
    assert not list((wf / "runs").iterdir())
    result = await api.disable_profile("fake-auth")
    assert result.ok
    preview = await api.preview_action_start(request())
    assert [i.path for i in preview.issues] == ["auth"] and "gesperrt" in preview.issues[0].message
    await api.close()


async def test_the_start_uses_the_one_path_of_start_run(wf: Path) -> None:
    from arr.service.real_api import actions, runs

    assert "start_planned" in inspect.getsource(runs.RunsArea.start_run)
    source = inspect.getsource(actions._StartArea.start_action_run)
    assert "self.runs.start_planned" in source and "reserve_run" not in source
    assert "self.runs._plan(" in inspect.getsource(actions._StartArea.plan_start)


# --- A12: no new right to read -------------------------------------------------------------------


async def test_the_rules_differ_from_a_run_without_a_skill_only_by_the_start_folder(
    wf: Path,
) -> None:
    """The sandbox and read profile of the agent of an action run equals that of the agent of
    a run without a skill with the same settings, for either start folder; the snapshot
    `runs/<id>/inputs/` is on no list (the agent reads only its copies)."""
    api = make_api(wf, {"solver": HAND_IN})
    form = {"read_dirs": ["~/Literatur"], "decider": "user"}
    _preview, launch = api.actions.plan_start(request(**form))
    action_agent = launch.resolved.agents[0]
    plain = api.runs._plan(
        {
            "project": "demo",
            "task_md": "Zeige A.",
            "agents": {"solver": {"read_dirs": ["~/Literatur"]}},
            "decider": "user",
        }
    ).resolved.agents[0]
    assert plain.workspace.mode is WorkspaceMode.COPY
    assert action_agent.workspace.mode is WorkspaceMode.EMPTY
    run_dir = wf / "runs" / "20261201-1200_demo_x_abcd"
    paths = RunPaths(workfolder=wf, run_dir=run_dir)
    for mode in (WorkspaceMode.EMPTY, WorkspaceMode.COPY):
        both = [
            profile_for(
                agent.model_copy(
                    update={"workspace": agent.workspace.model_copy(update={"mode": mode})}
                ),
                paths,
                home=wf.parent,
                temp_dirs=(),
            )
            for agent in (action_agent, plain)
        ]
        assert both[0] == both[1]
        assert str(run_dir / "inputs") not in repr(both[0])
    await api.close()


# --- A14: no way through MCP ---------------------------------------------------------------------


async def test_claude_code_cannot_start_an_action_run(wf: Path) -> None:
    from arr.service import mcp_bridge, user_api
    from arr.service.user_api import UserApi

    api = make_api(wf, {"solver": HAND_IN})
    config = {
        "action": {"name": "pruefen", "file": "x", "inputs": [{"kind": "run", "run_id": "x"}]}
    }
    with pytest.raises(ApiException) as error:
        api.runs.plan_request(spec(config=config))
    assert [i.path for i in error.value.error.issues] == ["config.action"]
    users = UserApi(api)
    with pytest.raises(Exception) as refused:
        await users.start_run("demo", task="Prüfe.", config=config)
    assert "Oberfläche" in str(refused.value)
    for module in (mcp_bridge, user_api):
        text = inspect.getsource(module)
        assert "start_action_run" not in text and "preview_action_start" not in text
    assert not list((wf / "runs").iterdir())
    await api.close()
