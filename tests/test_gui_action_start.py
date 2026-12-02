"""The mask „Action starten“ at the real service (Auftrag W4c-05): `RealApi` with FakeBackend
(`tests/mcp_kit.make_api`), no model, no login. „Start“ shows the preview of the real plan,
„Jetzt starten“ starts exactly that request and leads to the run view (A1); one click, one run
(A2); no address starts or fills anything (A3); refusals at their fields or as a sentence
(A4); the project tree loads one level at a time (A5). Locks, escaping, the newest check, the
prototype leftovers and „Wiederholen“: tests/test_gui_action_start_more.py.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api, until
from nicegui import ElementFilter
from nicegui.testing.user import User
from test_action_run import HAND_IN, action_workfolder, scanned
from test_gui import gui_user
from test_gui_actions import one, page_html, see, values

from arr.runs import action_start as start_rules
from arr.service.api_models import ApiException, ErrorCode
from arr.service.real_api import RealApi


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = action_workfolder(tmp_path, arr_home, monkeypatch)
    yaml = folder / "arr.yaml"  # a model of the mask's list (FakeBackend ignores the name)
    yaml.write_text(yaml.read_text("utf-8").replace("fake-model", "claude-sonnet-5-5"), "utf-8")
    data = folder / "projects" / "demo" / "daten"
    (data / "tief").mkdir(parents=True)
    (data / "lemma.md").write_text("Lemma 3: n ist ungerade.\n", "utf-8")
    (data / "tief" / "x.md").write_text("tief\n", "utf-8")
    return folder


@asynccontextmanager
async def action_user(wf: Path) -> AsyncIterator[tuple[User, RealApi]]:
    api = make_api(wf, {"solver": HAND_IN})
    async with gui_user(api) as user:  # type: ignore[arg-type]
        await api.start()
        try:
            yield user, api
        finally:
            await api.close()


def runs_of(wf: Path) -> list[str]:
    return sorted(p.name for p in (wf / "runs").iterdir())


def by_text(user: User, marker: str, text: str) -> Any:
    """The element with `marker` whose subtree (label) shows `text`."""
    from test_gui_actions import _walk

    with user.client:
        for element in ElementFilter(marker=marker):
            parent = element.parent_slot.parent if element.parent_slot else element
            words = " ".join(
                str(getattr(n, "content", "") or "") for n in _walk(parent) if n is not element
            )
            if text in words:
                return element
    raise AssertionError(f"{marker} with „{text}“ not found")


async def open_mask(user: User) -> None:
    await user.open("/actions/pruefen?start=1")
    await see(user, "✓ Bereit.")


async def choose_file(user: User, folder: str, name: str) -> None:
    """In the picker: open `folder` (top level), tick `name`, take it."""
    from nicegui.testing.user_interaction import UserInteraction

    user.find(marker="add-input").click()
    await see(user, "Diese Action nimmt")
    toggle = by_text(user, "tree-toggle", f"{folder}/")
    UserInteraction(user, {toggle}, None).click()
    await see(user, name)
    box = by_text(user, "pick-file", name)
    UserInteraction(user, {box}, None).trigger("change", True)
    user.find(marker="picker-take").click()
    await see(user, 'data-mark="input-row"')


async def preview(user: User) -> str:
    one(user, "action-start-go").click()
    return await see(user, "Das wird gestartet")


# --- A1: preview of the real plan, then exactly that start ----------------------------------


async def test_jetzt_starten_starts_exactly_the_request_of_the_preview(wf: Path) -> None:
    async with action_user(wf) as (user, api):
        await open_mask(user)
        await choose_file(user, "daten", "lemma.md")
        html = await preview(user)
        assert "1 Datei" in html
        assert runs_of(wf) == []  # the preview starts nothing
        one(user, "action-launch").click()
        run_id = await until(lambda: (runs_of(wf) or [None])[0])
        await until(lambda: user.back_history and user.back_history[-1] == f"/runs/{run_id}")
        assert await scanned(api, run_id, wf)
        index = json.loads((wf / "runs" / run_id / "inputs" / "index.json").read_text("utf-8"))
        assert [e["source"] for e in index] == ["Projekt demo: daten/lemma.md"]
        for entry in index:  # what the preview showed is what was copied
            assert f"<td>{entry['source']}</td>" in html
            assert f'<td class="mono">{entry["target"]}</td>' in html
        assert runs_of(wf) == [run_id]


# --- A2: one click, one run -------------------------------------------------------------------


async def test_one_click_starts_one_run(wf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two clicks while the start is under way (a double click) and a click after it start
    one run; opening the mask again afterwards starts nothing."""
    async with action_user(wf) as (user, api):
        gate = asyncio.Event()
        calls: list[Any] = []
        real = api.start_action_run

        async def slow(request: Any) -> Any:
            calls.append(request)
            await gate.wait()
            return await real(request)

        monkeypatch.setattr(api, "start_action_run", slow)
        await open_mask(user)
        await preview(user)
        one(user, "action-launch").click()
        one(user, "action-launch").click()
        await until(lambda: calls)
        assert "disabled" in one(user, "action-launch").elements.pop().props
        one(user, "action-launch").click()
        gate.set()
        run_id = await until(lambda: (runs_of(wf) or [None])[0])
        await until(lambda: user.back_history[-1] == f"/runs/{run_id}")
        assert len(calls) == 1
        await user.open("/actions/pruefen?start=1")
        await see(user, "✓ Bereit.")
        assert len(calls) == 1 and runs_of(wf) == [run_id]
        await scanned(api, run_id, wf)


# --- A3: no page load and no address starts or fills -------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "start=1",
        "start=1&jetzt=1&launch=1&go=1",
        "start=1&name=Fremd&addition=Tu+das&project=demo&model=gpt-5.5&inputs=daten%2Flemma.md",
        "tab=datei&start=1&vorschau=1",
    ],
)
async def test_no_address_starts_a_run_or_fills_the_mask(
    wf: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    async with action_user(wf) as (user, api):
        calls: list[Any] = []

        async def counting(request: Any) -> Any:
            calls.append(request)
            raise AssertionError("no start")

        monkeypatch.setattr(api, "start_action_run", counting)
        await user.open(f"/actions/pruefen?{query}")
        await see(user, "✓ Bereit.")
        fields = values(user)
        assert fields["in-name"] == "" and fields["in-addition"] == ""
        assert fields["in-model"] == "claude-sonnet-5-5"
        html = page_html(user)
        assert 'data-mark="input-row"' not in html and "Das wird gestartet" not in html
        assert calls == [] and runs_of(wf) == []


# --- A4: refusals -----------------------------------------------------------------------------


async def test_a_source_that_changed_since_the_preview_stands_at_its_input(wf: Path) -> None:
    async with action_user(wf) as (user, _api):
        await open_mask(user)
        await choose_file(user, "daten", "lemma.md")
        await preview(user)
        (wf / "projects" / "demo" / "daten" / "lemma.md").unlink()
        one(user, "action-launch").click()
        await until(lambda: "lemma.md" in _row_error(user))
        html = page_html(user)
        assert "Das wird gestartet" not in html  # the preview is gone
        assert 'data-mark="input-row"' in html  # your input stays
        assert "Start gesperrt" in html
        assert runs_of(wf) == []


def _row_error(user: User) -> str:
    """The texts at the rows of the inputs (`data-mark="input-error"`)."""
    from test_gui_actions import _walk

    with user.client:
        return " ".join(
            str(getattr(e, "content", ""))
            for e in _walk(user.client.layout)
            if e.props.get("data-mark") == "input-error"
        )


async def test_a_profile_locked_since_the_preview_stands_at_the_profile(wf: Path) -> None:
    """The emergency stop of a profile comes from the plan: a problem at „Login-Profil“."""
    async with action_user(wf) as (user, api):
        await open_mask(user)
        await preview(user)
        assert (await api.disable_profile("fake-auth")).ok
        one(user, "action-launch").click()
        html = await see(user, "gesperrt")
        await until(lambda: 'aria-invalid="true"' in _field(user, "auth"))
        html = page_html(user)
        assert "Das wird gestartet" not in html and "Start gesperrt" in html
        assert runs_of(wf) == []


def _field(user: User, name: str) -> str:
    with user.client:
        return " ".join(
            f'aria-invalid="{e.props.get("aria-invalid")}"'
            for e in ElementFilter(marker=f"field-{name}")
        )


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (ErrorCode.NOT_ALLOWED, "Zu viele Runs laufen gerade. Warte, bis einer endet."),
        (ErrorCode.CONFIG_INVALID, "Das Tageslimit ist erreicht."),
        (ErrorCode.INTERNAL, "Der Dienst ist nicht erreichbar."),
    ],
)
async def test_another_refusal_is_a_sentence_until_you_change_something(
    wf: Path, monkeypatch: pytest.MonkeyPatch, code: ErrorCode, message: str
) -> None:
    async with action_user(wf) as (user, api):

        async def refuse(_request: Any) -> Any:
            raise ApiException.of(code, message)

        monkeypatch.setattr(api, "start_action_run", refuse)
        await open_mask(user)
        await choose_file(user, "daten", "lemma.md")
        field = user.find(marker="field-addition")
        field.trigger("input", "Nur Lemma 3.")
        field.trigger("change", "Nur Lemma 3.")
        await preview(user)
        one(user, "action-launch").click()
        html = await see(user, message)
        assert "Nicht gestartet." in html and 'data-mark="start-error"' in html
        assert "Das wird gestartet" not in html
        assert values(user)["in-addition"] == "Nur Lemma 3."
        assert 'data-mark="input-row"' in html
        assert "disabled" not in one(user, "action-start-go").elements.pop().props
        await preview(user)  # „Start“ again: the sentence stays until you change something
        assert message in page_html(user)
        field.trigger("input", "Nur Lemma 4.")
        await until(lambda: message not in page_html(user))
        assert runs_of(wf) == []


# --- A5: the project tree, one level at a time ------------------------------------------------


async def test_the_tree_loads_a_level_when_you_open_a_folder(
    wf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nicegui.testing.user_interaction import UserInteraction

    async with action_user(wf) as (user, api):
        calls: list[Any] = []
        real = api.list_input_sources

        async def spy(*args: Any, **kwargs: Any) -> Any:
            calls.append(kwargs.get("path"))
            return await real(*args, **kwargs)

        monkeypatch.setattr(api, "list_input_sources", spy)
        await open_mask(user)
        user.find(marker="add-input").click()
        html = await see(user, "daten/")
        assert "lemma.md" not in html and calls == [None]
        toggle = by_text(user, "tree-toggle", "daten/")
        assert toggle.props["aria-expanded"] == "false"
        UserInteraction(user, {toggle}, None).click()
        await see(user, "lemma.md")
        assert calls == [None, "daten"] and toggle.props["aria-expanded"] == "true"
        assert "x.md" not in page_html(user)
        UserInteraction(user, {by_text(user, "tree-toggle", "tief/")}, None).click()
        await see(user, "x.md")
        assert calls[-1] == "daten/tief"
        UserInteraction(user, {toggle}, None).click()  # closed again
        await until(lambda: "lemma.md" not in page_html(user))
        assert toggle.props["aria-expanded"] == "false"


async def test_a_level_at_the_limit_says_so_and_an_error_is_a_sentence(
    wf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nicegui.testing.user_interaction import UserInteraction

    data = wf / "projects" / "demo" / "daten"
    for n in range(4):
        (data / f"f{n}.md").write_text("x\n", "utf-8")
    (wf / "projects" / "demo" / "weg").mkdir()
    async with action_user(wf) as (user, _api):
        await open_mask(user)
        user.find(marker="add-input").click()
        await see(user, "weg/")
        assert 'data-mark="tree-limit"' not in page_html(user)
        monkeypatch.setattr(start_rules, "MAX_LISTED", 3)
        UserInteraction(user, {by_text(user, "tree-toggle", "daten/")}, None).click()
        html = await see(user, 'data-mark="tree-limit"')
        assert "höchstens 3 Einträge je Ordner" in html
        (wf / "projects" / "demo" / "weg").rmdir()
        UserInteraction(user, {by_text(user, "tree-toggle", "weg/")}, None).click()
        html = await see(user, 'data-mark="tree-error"')
        assert "Lade die Liste neu" in html and "Traceback" not in html
        # the rest stays usable: a file of the open level can be taken
        box = by_text(user, "pick-file", "f0.md")
        UserInteraction(user, {box}, None).trigger("change", True)
        user.find(marker="picker-take").click()
        await see(user, 'data-mark="input-row"')
