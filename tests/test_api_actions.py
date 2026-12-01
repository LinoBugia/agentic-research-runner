"""Actions of the prototype on the API level: the check of an action file (one case per rule),
creating and saving in `MockApi`, input sources, the start preview, every data set, and the
placeholders of the real service. See research-docs/11 §3, §4 and Auftrag W4c-01 §6."""

from pathlib import Path

import pytest

from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ActionInput,
    ActionStartRequest,
    ApiException,
    CreateActionRequest,
    ErrorCode,
    InputKind,
    SaveActionFileRequest,
    StartFolder,
)
from arr.service.mock_actions import (
    HOSTILE_FILE,
    HOSTILE_SUBMISSION,
    SAMPLE_ACTIONS,
    check_action,
    new_action_text,
)
from arr.service.mock_api import Dataset, MockApi

TOOLS = {"sympy-check"}
OTHERS = {"proof-review", "arr"}
GOOD = """---
name: pruefen
description: Einen Beweis prüfen
submission: { format: review }
inputs: [file, submission]
skills: [sympy-check]
turns: 1
---
Prüfe den Beweis.
"""


def check(text: str, name: str = "pruefen"):  # noqa: ANN201
    return check_action(name, text, TOOLS, OTHERS)


def one_issue(text: str, name: str = "pruefen") -> tuple[int | None, str]:
    info = check(text, name)
    assert not info.valid
    assert len(info.issues) == 1, [i.message for i in info.issues]
    return info.issues[0].line, info.issues[0].message


# --- the check of an action file (A4) ---------------------------------------------------------


def test_a_good_file_is_valid_with_all_fields() -> None:
    info = check(GOOD)
    assert info.valid and info.issues == []
    assert info.description == "Einen Beweis prüfen"
    assert info.submission is not None and info.submission.format == "review"
    assert info.inputs == [InputKind.FILE, InputKind.SUBMISSION]
    assert info.skills == ["sympy-check"] and info.turns == 1
    assert info.task == "Prüfe den Beweis."


@pytest.mark.parametrize(
    ("change", "line", "words"),
    [
        (lambda t: t.replace("---\nname", "name", 1), 1, "fehlt der Kopf"),
        (lambda t: t.replace("turns: 1\n", "turns: [1\n"), 8, "kein gültiges YAML"),
        (
            lambda t: t.replace("turns: 1\n", "turns: 1\ninptus: [file]\n"),
            8,
            "Meintest du „inputs“?",
        ),
        (lambda t: t.replace("turns: 1\n", "turns: 1\nfarbe: rot\n"), 8, "Erlaubt sind name"),
        (lambda t: t.replace("name: pruefen\n", ""), 1, "fehlt „name“"),
        (lambda t: t.replace("name: pruefen", "name: Prüfen"), 2, "Ungültiger Name"),
        (lambda t: t.replace("name: pruefen", "name: anders"), 2, "passt nicht zur Datei"),
        (lambda t: t.replace("description: Einen Beweis prüfen\n", ""), 1, "fehlt „description“"),
        (lambda t: t.replace("Einen Beweis prüfen", "x" * 301), 3, "zu lang"),
        (lambda t: t.replace("submission: { format: review }\n", ""), 1, "fehlt „submission“"),
        (lambda t: t.replace("{ format: review }", "review"), 4, "{ format: review }"),
        (lambda t: t.replace("{ format: review }", "{ name: x }"), 4, "fehlt „format“"),
        (lambda t: t.replace("format: review", "format: revue"), 4, "Meintest du „review“?"),
        (lambda t: t.replace("format: review", "format: review, fromat: x"), 4, "Meintest du"),
        (lambda t: t.replace("format: review", "format: review, name: Beweis!"), 4, "Abgabe"),
        (lambda t: t.replace("format: review", "format: review, choices: [a, b]"), 4, "nur beim"),
        (lambda t: t.replace("format: review", "format: decision, choices: [a]"), 4, "mindestens"),
        (lambda t: t.replace("[file, submission]", "file"), 5, "muss eine Liste"),
        (lambda t: t.replace("[file, submission]", "[datei]"), 5, "Meintest du „file“?"),
        (lambda t: t.replace("[file, submission]", "[file, file]"), 5, "zweimal"),
        (lambda t: t.replace("[sympy-check]", "[sympy-chek]"), 6, "Meintest du „sympy-check“?"),
        (lambda t: t.replace("[sympy-check]", "[proof-review]"), 6, "kein Werkzeug-Skill"),
        (lambda t: t.replace("[sympy-check]", "sympy-check"), 6, "Liste von Namen"),
        (lambda t: t.replace("turns: 1", "turns: 0"), 7, "von 1 bis 20"),
        (lambda t: t.replace("turns: 1", "turns: 21"), 7, "von 1 bis 20"),
        (lambda t: t.replace("turns: 1", "turns: drei"), 7, "ganze Zahl"),
        (lambda t: t.replace("Prüfe den Beweis.\n", "\n  \n"), 9, "fehlt der Auftrag"),
    ],
)
def test_each_rule_reports_its_line_and_a_german_sentence(
    change: object, line: int, words: str
) -> None:
    got_line, message = one_issue(change(GOOD))  # type: ignore[operator]
    assert got_line == line, message
    assert words in message
    assert message.endswith((".", "?")), message


def test_head_limits_size_and_depth() -> None:
    big = GOOD.replace("turns: 1\n", "turns: 1\n# " + "x" * 9000 + "\n")
    assert "zu groß" in one_issue(big)[1]
    bomb = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    bomb += [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 9)}]" for i in range(1, 7)]
    text = "---\n" + "\n".join(bomb) + "\n---\nAuftrag\n"
    info = check(text)
    assert not info.valid and "zu tief verschachtelt" in info.issues[0].message


def test_defaults_inputs_and_skills_may_be_empty_or_missing() -> None:
    text = GOOD.replace("inputs: [file, submission]\n", "").replace("skills: [sympy-check]\n", "")
    info = check(text.replace("turns: 1\n", ""))
    assert info.valid and info.inputs == [] and info.skills == [] and info.turns == 3


def test_a_decision_with_choices_is_valid() -> None:
    info = check(GOOD.replace("format: review", "format: decision, choices: [weiter, stopp]"))
    assert info.valid and info.submission is not None
    assert info.submission.choices == ["weiter", "stopp"]


# --- MockApi: library, saving, creating -------------------------------------------------------


async def test_mock_lists_six_valid_samples_and_one_with_a_head_error() -> None:
    api = MockApi()
    actions = await api.list_actions()
    assert [a.name for a in actions] == sorted(SAMPLE_ACTIONS)
    valid = {a.name for a in actions if a.valid}
    assert valid >= {"pruefen", "zusammenfassen", "ideen", "beweis-schreiben", "bewerten"}
    broken = [a for a in actions if not a.valid]
    assert [a.name for a in broken] == ["gegenlesen"]
    assert broken[0].issues[0].line == 5
    beweis = await api.get_action("beweis-schreiben")
    assert beweis.submission is not None and beweis.submission.name == "beweis"
    assert (await api.get_action("ideen")).inputs == []


@pytest.mark.parametrize("dataset", list(Dataset))
async def test_every_data_set_has_valid_actions_sources_and_a_preview(dataset: Dataset) -> None:
    api = MockApi(dataset)
    actions = await api.list_actions()
    assert sum(a.valid for a in actions) == len(SAMPLE_ACTIONS) - 1
    for action in actions:
        assert type(action).model_validate_json(action.model_dump_json()) == action
    project = (await api.list_projects())[0].name
    tree = await api.list_input_sources(project, InputKind.FILE)
    runs = await api.list_input_sources(project, InputKind.RUN)
    assert tree and runs
    ended = next(r for r in runs if r.selectable)
    for kind in InputKind:
        if not kind.from_project:
            parts = await api.list_input_sources(project, kind, ended.run_id)
            assert all(p.run_id == ended.run_id for p in parts)
    settings = await api.get_workfolder_settings()
    claude = settings.defaults[next(iter(settings.defaults))]
    request = ActionStartRequest(
        action="pruefen", project=project, model=claude.model, auth=claude.auth
    )
    preview = await api.preview_action_start(request)
    assert preview.ok, preview.issues


async def test_saving_keeps_invalid_files_and_refuses_a_stale_version() -> None:
    api = MockApi()
    file = await api.get_action_file("ideen")
    broken = file.content.replace("format: list", "format: liste")
    result = await api.save_action_file(
        "ideen", SaveActionFileRequest(content=broken, version=file.version)
    )
    assert not result.action.valid and result.file.content == broken
    assert not (await api.get_action("ideen")).valid
    with pytest.raises(ApiException) as error:
        await api.save_action_file(
            "ideen", SaveActionFileRequest(content="x", version=file.version)
        )
    assert error.value.error.code is ErrorCode.CONFLICT
    assert "außerhalb geändert" in error.value.error.message
    with pytest.raises(ApiException) as error:
        await api.save_action_file(
            "ideen", SaveActionFileRequest(content="\x00", version=result.file.version)
        )
    assert error.value.error.code is ErrorCode.INVALID


async def test_a_new_action_is_valid_and_switching_the_data_set_resets_it() -> None:
    api = MockApi()
    created = await api.create_action(CreateActionRequest(name="lemma-pruefen"))
    assert created.action.valid and created.action.task
    assert "angelegt" in created.message
    assert "lemma-pruefen" in [a.name for a in await api.list_actions()]
    for bad in ("Lemma", "-x", "a b", "a/b"):
        with pytest.raises(ApiException) as error:
            await api.create_action(CreateActionRequest(name=bad))
        assert error.value.error.code is ErrorCode.INVALID
    with pytest.raises(ApiException) as error:
        await api.create_action(CreateActionRequest(name="lemma-pruefen"))
    assert error.value.error.code is ErrorCode.CONFLICT
    described = await api.create_action(
        CreateActionRequest(name="mit-satz", description='Ein Satz: mit "Zeichen" #1')
    )
    assert described.action.valid
    assert described.action.description == "Ein Satz: mit 'Zeichen' #1"
    api.switch_dataset(Dataset.SCENARIO)
    assert "lemma-pruefen" not in [a.name for a in await api.list_actions()]


def test_the_template_of_a_new_action_is_valid() -> None:
    info = check_action("neu", new_action_text("neu"), set(), set())
    assert info.valid, info.issues


# --- input sources ------------------------------------------------------------------------------


async def test_sources_lock_running_runs_and_carry_hostile_names() -> None:
    api = MockApi()
    tree = await api.list_input_sources("collatz", InputKind.FILE)
    files = [c for folder in tree for c in folder.children]
    assert HOSTILE_FILE in [f.label for f in files]
    assert all(
        f.path and f.path.startswith(f"{folder.label}/") for folder in tree for f in folder.children
    )
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    running = [r for r in runs if not r.selectable]
    assert running and all(r.reason and "beendeter Run" in r.reason for r in running)
    ended = next(r for r in runs if r.selectable)
    subs = await api.list_input_sources("collatz", InputKind.SUBMISSION, ended.run_id)
    assert any(HOSTILE_SUBMISSION in (s.detail or "") for s in subs)
    locked = await api.list_input_sources("collatz", InputKind.CHANNEL, running[0].run_id)
    assert all(not p.selectable for p in locked)
    with pytest.raises(ApiException):
        await api.list_input_sources("gibt-es-nicht", InputKind.FILE)
    with pytest.raises(ApiException):
        await api.list_input_sources("collatz", InputKind.RUN, "kein-run")


async def test_the_phases_run_offers_its_own_phases_and_submissions() -> None:
    api = MockApi(Dataset.PHASES)
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    run = api.state.runs[
        next(r.run_id for r in runs if r.run_id and api.state.runs[r.run_id].submissions)
    ]
    phases = await api.list_input_sources("collatz", InputKind.PHASE, run.id)
    assert run.phase_plan is not None
    assert [p.part for p in phases] == [row.name for row in run.phase_plan.rows]
    subs = await api.list_input_sources("collatz", InputKind.SUBMISSION, run.id)
    assert [s.part for s in subs] == [str(s.id) for s in run.submissions]


# --- start preview (A8, A10) ------------------------------------------------------------------


def request(**kw: object) -> ActionStartRequest:
    base: dict[str, object] = {
        "action": "pruefen",
        "project": "collatz",
        "model": "claude-opus-5-5",
        "auth": "max-privat",
    }
    base.update(kw)
    return ActionStartRequest.model_validate(base)


async def test_without_addition_the_request_is_valid_and_the_preview_has_all_parts() -> None:
    api = MockApi()
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    ended = next(r for r in runs if r.selectable)
    sub = (await api.list_input_sources("collatz", InputKind.SUBMISSION, ended.run_id))[0]
    inputs = [
        ActionInput(kind=InputKind.FILE, path="notes/stand.md", label="stand.md"),
        ActionInput(kind=InputKind.SUBMISSION, run_id=ended.run_id, part=sub.part, label=sub.label),
    ]
    preview = await api.preview_action_start(request(inputs=inputs))
    assert preview.ok and preview.addition == ""
    assert preview.start_folder.startswith("leer")
    assert [i.target for i in preview.inputs] == [
        "inputs/01-file-stand.md/",
        f"inputs/02-submission-{sub.label.lower().replace(' · ', '-').replace(' ', '-')}/",
    ]
    assert preview.inputs[0].source == "collatz/notes/stand.md"
    assert [line.split(":")[0] for line in preview.context_outline] == [
        "Run",
        "Wer du bist",
        "Regeln von arr",
        "Startordner und Eingaben",
        "Skills",
    ]
    assert preview.task.startswith("Prüfe die Fassung")
    assert any(line == "Modell: claude-opus-5-5" for line in preview.agent)
    assert any(line.startswith("Laufzeit: 2 h") for line in preview.limits)
    with_all = await api.preview_action_start(
        request(addition="Nur Lemma 3.", project_knowledge=True, start_folder=StartFolder.PROJECT)
    )
    assert with_all.addition == "Nur Lemma 3."
    assert with_all.context_outline[-1].startswith("Projektwissen")
    assert with_all.start_folder.startswith("Kopie des Projekts collatz")


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"action": "gegenlesen"}, "action"),
        ({"action": "gibt-es-nicht"}, "action"),
        ({"project": "nirgends"}, "project"),
        ({"name": "x" * 81}, "name"),
        ({"inputs": [{"kind": "channel", "run_id": "r", "part": "main"}]}, "inputs[0]"),
        ({"inputs": [{"kind": "file", "path": "notes/fehlt.md"}]}, "inputs[0]"),
        ({"read_dirs": ["relativ/pfad"]}, "read_dirs"),
        ({"model": "gpt-5.5"}, "model"),
        ({"auth": "chatgpt-privat"}, "auth"),
        ({"auth": "fehlt"}, "auth"),
        ({"effort": "ultra"}, "effort"),
        ({"skills": ["proof-review"]}, "skills"),
        ({"compact_at": 0}, "compact_at"),
        ({"wall_time_s": 10}, "wall_time_s"),
        ({"turns_per_agent": 0}, "turns_per_agent"),
        ({"budget_usd": 0}, "budget_usd"),
        ({"approval_timeout_s": 5}, "approval_timeout_s"),
    ],
)
async def test_each_problem_of_a_request_names_its_field(change: dict, path: str) -> None:
    preview = await MockApi().preview_action_start(request(**change))
    assert not preview.ok
    assert [i.path for i in preview.issues] == [path], preview.issues
    assert preview.inputs == [] and preview.task == ""


async def test_a_running_run_is_no_source_in_the_preview() -> None:
    api = MockApi()
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    running = next(r for r in runs if not r.selectable)
    item = ActionInput(kind=InputKind.SUBMISSION, run_id=running.run_id, part="1")
    preview = await api.preview_action_start(request(inputs=[item]))
    assert "noch nicht beendet" in preview.issues[0].message


async def test_the_preview_never_starts_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    api = MockApi()
    calls: list[object] = []

    async def counting(run_input: object) -> None:
        calls.append(run_input)

    monkeypatch.setattr(api, "start_run", counting)
    runs_before = set(api.state.runs)
    for _ in range(3):
        await api.preview_action_start(request())
    assert calls == [] and set(api.state.runs) == runs_before


# --- real service (A13) -------------------------------------------------------------------------


async def test_the_real_service_answers_not_allowed_for_every_action_method(tmp_path: Path) -> None:
    from arr.service.real_api import ACTIONS_NOT_HERE, RealApi

    api = RealApi.__new__(RealApi)  # the placeholders need no workfolder
    assert isinstance(api, ApiClient)
    calls = [
        api.list_actions(),
        api.get_action("x"),
        api.get_action_file("x"),
        api.save_action_file("x", SaveActionFileRequest(content="")),
        api.create_action(CreateActionRequest(name="x")),
        api.list_input_sources("p", InputKind.FILE),
        api.preview_action_start(request()),
    ]
    for call in calls:
        with pytest.raises(ApiException) as error:
            await call
        assert error.value.error.code is ErrorCode.NOT_ALLOWED
        assert error.value.error.message == ACTIONS_NOT_HERE
