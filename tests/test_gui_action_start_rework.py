"""The mask „Action starten“, rework W4c-05.1: any change makes a running „Start“ and a shown
preview stale (point 1); names reach attributes only as values (point 2); checks after docs/08
K7 (point 3); locked entries are never taken (point 4); an unexpected error of the start
(point 5); the focus after a refusal (point 6); „Neu starten“ and „Wiederholen“ of an action
run with a hostile action name (points 7, 8: M30, M35). No model, no login.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import until
from nicegui import ElementFilter, ui
from nicegui.testing.user_interaction import UserInteraction
from test_action_run import request
from test_gui import gui_user
from test_gui_action_start import action_user, scanned
from test_gui_action_start import wf as wf  # noqa: F401  (fixture)
from test_gui_action_start_more import elements, hostile_api, sources
from test_gui_actions import one, open_mask, page_html, see

from arr.service.api_models import (
    ActionStartPreview,
    ApiException,
    ErrorCode,
    FieldIssue,
    InputKind,
    StartFolder,
)
from arr.service.gui.components import action_start as mask_module
from arr.service.gui.components.action_start import ActionStartMask
from arr.service.mock_api import MockApi


@pytest.fixture
def api() -> MockApi:
    return MockApi()


async def mask_page(api: MockApi, user: Any, path: str, action: str = "pruefen") -> Any:
    holder: dict[str, ActionStartMask] = {}

    @ui.page(path)
    async def page() -> None:
        holder["mask"] = ActionStartMask(api)

    await user.open(path)
    return await open_mask(api, user, holder, action)


def launch_buttons(user: Any) -> list[Any]:
    with user.client:
        return list(ElementFilter(marker="action-launch"))


# --- point 1: any change makes a running „Start“ and the preview stale ------------------------


async def test_typing_while_start_waits_shows_no_preview(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p1a")
        gate = asyncio.Event()
        real = api.preview_action_start

        async def held(req: Any) -> ActionStartPreview:
            await gate.wait()
            return await real(req)

        monkeypatch.setattr(api, "preview_action_start", held)
        with user.client:
            start = asyncio.create_task(mask.start())
            await asyncio.sleep(0)
        user.find(marker="field-addition").trigger("input", "Nur Lemma 3.")
        gate.set()
        assert await start is None
        assert "Das wird gestartet" not in page_html(user) and launch_buttons(user) == []
        assert mask.preview_request is None


async def test_a_change_after_the_preview_takes_it_away_and_the_old_button_starts_nothing(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    async def counting(req: Any) -> Any:
        calls.append(req)
        raise AssertionError("no start")

    monkeypatch.setattr(api, "start_action_run", counting)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p1b")
        with user.client:
            await mask.start()
        await see(user, "Das wird gestartet")
        [old] = launch_buttons(user)
        user.find(marker="field-name").trigger("input", "Anders")
        await until(lambda: "Das wird gestartet" not in page_html(user))
        UserInteraction(user, {old}, None).click()  # an event on the old button
        with user.client:
            await mask.launch()
        # a preview whose request no longer matches the mask starts nothing either
        with user.client:
            await mask.start()
        mask.texts["addition"] = "still geändert"
        with user.client:
            assert await mask.launch() is None
        assert calls == [] and mask.preview_request is None


# --- point 2: names reach attributes only as values -------------------------------------------

STRANGE = ["x\\u202e", "x\\N", 'a" onclick="alert(1)" b', "x\\x00\\n\\x22"]


async def test_strange_folder_names_keep_the_tree_whole_and_stay_one_value(wf: Path) -> None:  # noqa: F811
    project = wf / "projects" / "demo"
    for name in STRANGE:
        (project / name).mkdir()
        (project / name / "a.md").write_text("a\n", "utf-8")
    (project / "zz-letzte.md").write_text("z\n", "utf-8")
    async with action_user(wf) as (user, _api):
        await user.open("/actions/pruefen?start=1")
        await see(user, "✓ Bereit.")
        user.find(marker="add-input").click()
        html = await see(user, "zz-letzte.md")  # the tree did not end early
        toggles = {}
        with user.client:
            for element in ElementFilter(marker="tree-toggle"):
                toggles[element.props["aria-label"]] = element.props
        for name in STRANGE:
            want = f"Ordner {name} aufklappen"
            assert want in toggles, (want, list(toggles))
            assert toggles[want]["title"] == want
        for node in elements(user):
            assert not any(k.startswith("on") for k in node.props), node.props
            for value in node.props.values():
                assert "‮" not in str(value) and "\x00" not in str(value)
        assert "Dieser Eintrag lässt sich nicht zeigen" not in html


async def test_a_read_folder_with_strange_text_is_one_title(api: MockApi) -> None:
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p2")
        folder = 'a" onclick="alert(1)" b\\N'
        with user.client:
            await mask._add_dir(folder)
        titles = [n.props.get("title") for n in elements(user) if n.tag == "button"]
        assert f"{folder} entfernen" in titles
        for node in elements(user):
            assert not any(k.startswith("on") for k in node.props), node.props


# --- point 3: checks after docs/08 K7 -----------------------------------------------------------


async def test_typing_never_checks_leaving_checks_once(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-k7a")
        real = api.preview_action_start
        calls: list[Any] = []

        async def counting(req: Any) -> ActionStartPreview:
            calls.append(req)
            return await real(req)

        monkeypatch.setattr(api, "preview_action_start", counting)
        field = user.find(marker="field-name")
        for text in ("L", "Le", "Lemma"):
            field.trigger("input", text)
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == []  # typing never checks
        assert "disabled" not in one(user, "action-start-go").elements.pop().props
        field.trigger("change", "Lemma")  # leaving the field
        await until(lambda: calls)
        for _ in range(5):
            await asyncio.sleep(0)
        assert [c.name for c in calls] == ["Lemma"]
        with user.client:
            await mask.start()  # „Start“ checks too
        assert [c.name for c in calls] == ["Lemma", "Lemma"]


async def test_choices_rest_500_ms_before_one_check(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert mask_module.CHECK_DELAY == 0.5  # docs/08 K7
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-k7b")
        real = api.preview_action_start
        calls: list[Any] = []

        async def counting(req: Any) -> ActionStartPreview:
            calls.append(req)
            return await real(req)

        pauses: list[asyncio.Event] = []

        async def pause() -> None:
            gate = asyncio.Event()
            pauses.append(gate)
            await gate.wait()

        monkeypatch.setattr(api, "preview_action_start", counting)
        monkeypatch.setattr(mask, "_pause", pause)
        select = one(user, "field-start_folder")
        for value in (StartFolder.PROJECT, StartFolder.EMPTY, StartFolder.PROJECT):
            select.trigger("change", value.value)
        await until(lambda: len(pauses) == 3)
        assert calls == []  # nothing before the choices rested
        for gate in pauses:
            gate.set()
        await until(lambda: calls)
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(calls) == 1 and calls[0].start_folder is StartFolder.PROJECT


# --- point 4: locked entries are never taken --------------------------------------------------


async def test_an_event_on_a_locked_box_takes_nothing(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hostile_api(api, monkeypatch)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p4", "zusammenfassen")
        info = await api.get_action("zusammenfassen")
        with user.client:
            await mask.picker.open(info, "collatz")
            await mask.picker._family("project")
        await see(user, "CLAUDE.md")
        with user.client:
            locked = [n for n in elements(user) if n.tag == "input" and "disabled" in n.props]
        assert locked
        for box in locked:
            UserInteraction(user, {box}, None).trigger("change", True)
        for source in sources("collatz", InputKind.FILE):  # locked or a kind not taken
            with user.client:
                mask.picker._toggle(source, True)
        assert mask.picker.chosen == {}


# --- point 5: an unexpected error of the start --------------------------------------------------


async def test_an_unexpected_error_is_a_sentence_and_a_second_try_works(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = api.start_action_run
    tries: list[int] = []

    async def flaky(req: Any) -> Any:
        tries.append(1)
        if len(tries) == 1:
            raise OSError("geheimer Pfad /x/y")
        return await real(req)

    monkeypatch.setattr(api, "start_action_run", flaky)
    before = set(api.state.runs)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p5")
        with user.client:
            await mask.start()
            assert await mask.launch() is None
        html = await see(user, "Nicht gestartet.")
        assert "unerwarteter Fehler" in html and "geheimer Pfad" not in html
        assert "disabled" not in one(user, "action-start-go").elements.pop().props
        with user.client:
            await mask.start()
            run_id = await mask.launch()
        assert run_id is not None and set(api.state.runs) - before == {run_id}
        assert len(tries) == 2


# --- point 6: the focus after a refusal ---------------------------------------------------------


@pytest.mark.parametrize(("path", "field"), [("auth", "auth"), ("inputs[0]", None)])
async def test_after_a_refusal_the_focus_goes_to_the_first_problem(
    api: MockApi, monkeypatch: pytest.MonkeyPatch, path: str, field: str | None
) -> None:
    async def refuse(_req: Any) -> Any:
        issue = FieldIssue(path=path, message="Problem")
        raise ApiException.of(ErrorCode.CONFIG_INVALID, "Problem", issues=[issue])

    monkeypatch.setattr(api, "start_action_run", refuse)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-p6-" + (field or "liste"))
        focused: list[str] = []
        monkeypatch.setattr(mask, "_focus", focused.append)
        with user.client:
            await mask.start()
            await mask.launch()
        want = f"#{mask.fields[field].input_id}" if field else "#act-checks"
        assert focused[-1] == want
        assert 'tabindex="-1"' in page_html(user).split('id="act-checks"')[1][:40]


# --- points 7, 8: „Neu starten“ and „Wiederholen“ of an action run (M30, M35) ---------------


async def test_restart_and_repeat_of_an_action_run_escape_its_name(wf: Path) -> None:  # noqa: F811
    async with action_user(wf) as (user, api):
        started = await api.start_action_run(request(decider="user"))
        await scanned(api, started.run_id, wf)
        meta_path = wf / "runs" / started.run_id / "meta.json"
        meta = json.loads(meta_path.read_text("utf-8"))
        name = 'a?b#c/d"e'
        meta.update(action=name, status="interrupted")
        meta_path.write_text(json.dumps(meta), "utf-8")
        api.state.store.get(started.run_id)  # read again
        run = (await api.get_run(started.run_id)).run
        assert run.action == name
        href = "/actions/a%3Fb%23c%2Fd%22e?start=1"
        assert run.error is not None and run.error.action is not None
        assert run.error.action.url.endswith(href)  # „Neu starten“
        for page in ("/runs", f"/runs/{run.id}", f"/runs/{run.id}?ansicht=eingaben"):
            await user.open(page)
            html = await see(user, f'href="{href}"')
            assert "„a?b#c/d&quot;e“" in html, page  # title / sentence: escaped
            assert f"/neuer-run?wie={run.id}" not in html, page


# --- W4c-05.2 point 1: an event without a change is no change; checks never stale a preview ---


async def test_change_with_the_same_value_keeps_the_preview_and_starts_once(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Type, ⌘↩ (`start()` without leaving the field), then the field reports `change` with
    the same value as it loses the focus: the preview stays, „Jetzt starten“ starts once."""
    before = set(api.state.runs)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-b10a")
        field = user.find(marker="field-addition")
        field.trigger("input", "Nur Lemma 3.")
        with user.client:
            await mask.start()
        field.trigger("change", "Nur Lemma 3.")  # the focus moved to the preview
        await see(user, "Das wird gestartet")
        for _ in range(5):
            await asyncio.sleep(0)
        assert "Das wird gestartet" in page_html(user) and mask.preview_request is not None
        with user.client:
            run_id = await mask.launch()
            assert await mask.launch() is None
        assert run_id is not None and set(api.state.runs) - before == {run_id}
        assert mask.preview_request is not None and mask.preview_request.addition == "Nur Lemma 3."


async def test_a_check_without_a_change_after_the_preview_keeps_it_valid(
    api: MockApi,
) -> None:
    before = set(api.state.runs)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-b10b")
        with user.client:
            await mask.start()
            await mask.check()  # e.g. a field was left without a change
            run_id = await mask.launch()
        assert run_id is not None and set(api.state.runs) - before == {run_id}
