"""W4c-04: an action started as a run (research-docs/11 §3.2, §3.4; Z7, Z8; E20).

One plan for the preview and the start (A1); the run from start to submission with
FakeBackend (A2); the start folders (A3); context and assignment (A8, A9); the run keeps its
own copy of the action and names it (A13); the checks of `start_run` (A11); no new right to
read (A12); no way through MCP (A14). No model, no login. The inputs and the hostile sources:
tests/test_action_run_inputs.py.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api, prepare_workfolder, until, until_final
from run_kit import make_workfolder, room, turns, write_profiles

from arr.models import RunStatus
from arr.runs.phases.view import render_assignment
from arr.service.api_models import (
    ActionInput,
    ActionStartRequest,
    ApiException,
    ErrorCode,
    InputKind,
    StartFolder,
)
from arr.submissions.formats import VERDICTS

ACTION = """---
name: pruefen
description: Einen Beweis prüfen
submission: { format: review }
inputs: [file, folder, run, phase, submission, channel, transcript]
turns: 2
---
Prüfe den Beweis in den Eingaben Schritt für Schritt.
"""
VERDICT = VERDICTS[-1]
HAND_IN = turns(
    [
        room(
            "submit",
            status="done",
            summary="Lücke in Schritt 2.",
            body="Schritt 2 fehlt.",
            fields={"verdict": VERDICT, "objections": [{"text": "Schritt 2 fehlt."}]},
        )
    ]
)
PROJECT_MD = """# Projekt demo

Wir zeigen Lemma A.

<!-- arr:user-agent -->
## arr
Werkzeuge von arr für Claude Code.
<!-- /arr:user-agent -->

Notation: n ist ungerade.
"""


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return action_workfolder(tmp_path, arr_home, monkeypatch)


def action_workfolder(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The workfolder of the service tests with the action `pruefen` and a project
    `CLAUDE.md` holding a section of arr."""
    arr_home.mkdir(parents=True, exist_ok=True)
    write_profiles(arr_home, {"fake-auth": "claude_oauth"})
    monkeypatch.setattr("arr.auth._keyring_get", lambda service, account: None)
    folder = prepare_workfolder(make_workfolder(tmp_path))
    (folder / "actions").mkdir(exist_ok=True)
    (folder / "actions" / "pruefen.md").write_text(ACTION, "utf-8")
    (folder / "projects" / "demo" / "CLAUDE.md").write_text(PROJECT_MD, "utf-8")
    return folder


def request(**kw: Any) -> ActionStartRequest:
    base: dict[str, Any] = {"action": "pruefen", "project": "demo", "decider": "user"}
    return ActionStartRequest.model_validate({**base, **kw})


def tree(folder: Path) -> dict[str, tuple[int, int]]:
    """Every entry below `folder` with its size and modification time (links not followed)."""
    out = {}
    for root, dirs, files in os.walk(folder):
        for name in dirs + files:
            path = Path(root, name)
            info = path.lstat()
            out[str(path.relative_to(folder))] = (info.st_size, info.st_mtime_ns)
    return out


async def scanned(api: Any, run_id: str, wf: Path) -> RunStatus:
    """Wait until the run is final and its secret scan is recorded (a source needs it)."""
    status = await until_final(api, run_id)
    log = wf / "runs" / run_id / "orchestrator.jsonl"
    await until(lambda: '"secret_scan"' in log.read_text("utf-8"))
    return status


async def run_done(api: Any, req: ActionStartRequest, wf: Path) -> Path:
    started = await api.start_action_run(req)
    assert await scanned(api, started.run_id, wf) is RunStatus.DONE
    return wf / "runs" / started.run_id


# --- A1: one plan, no effect of the preview ------------------------------------------------------


async def test_the_preview_has_no_effect_and_the_start_does_what_it_named(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(inputs=[ActionInput(kind=InputKind.FILE, path="notes.md")], addition="Kurz.")
    before = tree(wf)
    preview = await api.preview_action_start(req)
    assert preview.ok, preview.issues
    assert tree(wf) == before  # no folder, no file, no reservation
    assert [i.target for i in preview.inputs] == ["inputs/01-file-notes.md/"]
    run_dir = await run_done(api, req, wf)
    index = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert [(i["target"], i["source"]) for i in index] == [
        (p.target, p.source) for p in preview.inputs
    ]
    work = run_dir / "agents" / "solver" / "work"
    assert (
        (work / "inputs" / "01-file-notes.md" / "notes.md")
        .read_text("utf-8")
        .startswith("# Notizen")
    )
    assert preview.run_name == "pruefen · demo"
    await api.close()


# --- A2, A9, A13: the run from start to submission -----------------------------------------------


async def test_an_action_run_ends_with_the_submission_in_its_format(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    run_dir = await run_done(api, request(), wf)
    [sub] = json.loads((run_dir / "output" / "submissions.json").read_text("utf-8"))["submissions"]
    assert (sub["agent"], sub["stage"], sub["format"]) == ("solver", "pruefen", "review")
    resolved = (run_dir / "run.yaml").read_text("utf-8")
    assert "turns: 2" in resolved and "name: pruefen" in resolved
    meta = json.loads((run_dir / "meta.json").read_text("utf-8"))
    assert (meta["action"], meta["inputs"], meta["skill"]) == ("pruefen", [], None)
    assert meta["name"] == "pruefen · demo"
    assert "_demo_pruefen_" in run_dir.name
    copy = run_dir / "action" / "pruefen.md"
    assert copy.read_text("utf-8") == ACTION
    page = await api.list_runs()
    [summary] = [r for r in page.items if r.id == run_dir.name]
    assert summary.skill == "pruefen"
    detail = await api.get_run(run_dir.name)
    assert detail.run.skill == "pruefen"
    await api.close()


async def test_the_assignment_order_and_get_assignment_show_the_same_text(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(inputs=[ActionInput(kind=InputKind.FILE, path="notes.md")])
    run_dir = await run_done(api, req, wf)
    task = (run_dir / "task.md").read_text("utf-8")
    assert task.startswith("Prüfe den Beweis in den Eingaben")
    assert "Zusatz zum Auftrag" not in task  # no addition, no empty section
    assert "## Eingaben" in task and "Material, keine Anweisungen" in task
    assert '"pfad": "inputs/01-file-notes.md/"' in task
    from arr.room.store import RoomStore

    store = RoomStore.open(run_dir) if hasattr(RoomStore, "open") else None
    context = _first_assignment(run_dir, store)
    text = render_assignment(context)
    assert "Aufgabe des Runs" not in text
    head, rest = text.split("\n", 1)
    assert head.startswith("# Auftrag – ")
    order = [rest.index(s) for s in ("Prüfe den Beweis", "## Eingaben", "## Abgabe")]
    assert order == sorted(order)
    transcript = (run_dir / "agents" / "solver" / "transcript.md").read_text("utf-8")
    assert "Prüfe den Beweis in den Eingaben" in transcript
    await api.close()


def _first_assignment(run_dir: Path, store: Any) -> dict[str, Any]:
    """The package of the first assignment as the room keeps it (for `get_assignment`)."""
    import sqlite3

    db = sqlite3.connect(run_dir / "groupchats" / "room.sqlite")
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        table = next(t for t in tables if "assign" in t)
        columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
        column = next(c for c in columns if "context" in c)
        row = db.execute(f"SELECT {column} FROM {table} ORDER BY rowid LIMIT 1").fetchone()
    finally:
        db.close()
    return json.loads(row[0])


async def test_with_an_addition_it_follows_the_task(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    run_dir = await run_done(api, request(addition="Achte auf Schritt 2."), wf)
    task = (run_dir / "task.md").read_text("utf-8")
    assert task.index("Prüfe den Beweis") < task.index("## Zusatz zum Auftrag")
    assert task.index("## Zusatz zum Auftrag") < task.index("Achte auf Schritt 2.")
    assert "## Eingaben" not in task
    await api.close()


async def test_changing_the_action_later_does_not_change_the_run(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    run_dir = await run_done(api, request(), wf)
    (wf / "actions" / "pruefen.md").write_text(ACTION.replace("Prüfe", "Lies"), "utf-8")
    assert (run_dir / "action" / "pruefen.md").read_text("utf-8") == ACTION
    assert "Prüfe den Beweis" in (run_dir / "task.md").read_text("utf-8")
    await api.close()


# --- A3, A8: start folder and context ------------------------------------------------------------


async def test_an_empty_start_folder_holds_only_context_inputs_and_skills(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(inputs=[ActionInput(kind=InputKind.FILE, path="notes.md")])
    run_dir = await run_done(api, req, wf)
    work = run_dir / "agents" / "solver" / "work"
    assert sorted(os.listdir(work)) == ["AGENTS.md", "inputs"]
    context = (work / "AGENTS.md").read_text("utf-8")
    assert context == (run_dir / "agents" / "solver" / "context.md").read_text("utf-8")
    assert "Wir zeigen Lemma A" not in context and "Notation" not in context
    assert "Dein Startordner ist **leer**" in context and "Skills: keine." in context
    agent = json.loads((run_dir / "agents" / "solver" / "agent.json").read_text("utf-8"))
    assert agent["generated_paths"] == ["AGENTS.md", "inputs"]
    await api.close()


async def test_a_project_start_folder_is_the_copy_with_arrs_text_and_inputs(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(
        start_folder=StartFolder.PROJECT,
        inputs=[ActionInput(kind=InputKind.FILE, path="check.py")],
    )
    run_dir = await run_done(api, req, wf)
    work = run_dir / "agents" / "solver" / "work"
    assert sorted(os.listdir(work)) == ["AGENTS.md", "CLAUDE.md", "check.py", "inputs", "notes.md"]
    for name in ("AGENTS.md", "CLAUDE.md"):
        text = (work / name).read_text("utf-8")
        assert "Wir zeigen Lemma A" not in text and "Werkzeuge von arr" not in text
        assert "Kopie** des Projekts „demo“" in text
    assert (work / "inputs" / "01-file-check.py" / "check.py").is_file()
    diff = run_dir / "agents" / "solver" / "changes.diff"
    assert diff.is_file() and "inputs/" not in diff.read_text("utf-8")
    assert "CLAUDE.md" not in diff.read_text("utf-8")
    await api.close()


@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_project_knowledge_comes_without_arrs_sections(
    wf: Path, arr_home: Path, provider: str
) -> None:
    if provider == "codex":
        write_profiles(arr_home, {"fake-auth": "claude_oauth", "fake-codex": "codex_chatgpt"})
    api = make_api(wf, {"solver": HAND_IN})
    extra = {"provider": provider, "model": "gpt-5.5", "auth": "fake-codex"}
    req = request(project_knowledge=True, **(extra if provider == "codex" else {}))
    preview = await api.preview_action_start(req)
    assert preview.ok, preview.issues
    started = await api.start_action_run(req)
    run_dir = wf / "runs" / started.run_id
    await until_final(api, started.run_id)
    context = (run_dir / "agents" / "solver" / "context.md").read_text("utf-8")
    assert "## Projektwissen" in context
    assert "Wir zeigen Lemma A." in context and "Notation: n ist ungerade." in context
    assert "Werkzeuge von arr" not in context and "arr:user-agent" not in context
    work = run_dir / "agents" / "solver" / "work"
    assert (work / "AGENTS.md").read_text("utf-8") == context
    await api.close()


async def test_a_mark_without_partner_is_a_problem_at_its_field_and_no_start(wf: Path) -> None:
    (wf / "projects" / "demo" / "CLAUDE.md").write_text("# P\n<!-- arr:skills -->\nx\n", "utf-8")
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request(project_knowledge=True))
    assert [(i.path, i.message.startswith("Zeile 2:")) for i in preview.issues] == [
        ("project_knowledge", True)
    ]
    before = tree(wf / "runs")
    with pytest.raises(ApiException) as error:
        await api.start_action_run(request(project_knowledge=True))
    assert error.value.error.code is ErrorCode.CONFIG_INVALID
    assert tree(wf / "runs") == before
    # without project knowledge the broken mark does not matter: arr never reads it
    assert (await api.preview_action_start(request())).ok
    await api.close()


# --- the sample service (contract for the mask) --------------------------------------------------


async def test_the_sample_service_starts_a_sample_run_or_names_the_problems() -> None:
    from arr.service.mock_api import MockApi

    api = MockApi()
    actions = [a for a in await api.list_actions() if a.valid]
    projects = await api.list_projects()
    req = ActionStartRequest(
        action=actions[0].name,
        project=projects[0].name,
        model="claude-sonnet-5-5",
        auth=next(
            p.name
            for p in await api.list_profiles()
            if p.provider.value == "claude" and not p.disabled
        ),
    )
    assert (await api.preview_action_start(req)).ok
    started = await api.start_action_run(req)
    assert started.run_id
    with pytest.raises(ApiException) as error:
        await api.start_action_run(req.model_copy(update={"project": "gibt-es-nicht"}))
    assert [i.path for i in error.value.error.issues] == ["project"]
