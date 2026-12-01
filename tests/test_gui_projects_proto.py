"""Project prototype in the GUI: „In VS Code öffnen“, the CLAUDE.md tab with arr's blocks and the
editor, the skills tab. On `MockApi` (`arr gui --mock`); the service part on `RealApi` with a
workfolder below `tmp_path`. The browser check is in the report.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing.user import User
from service_kit import make_workfolder
from test_gui import gui_user
from test_gui_screens import _walk, page_html, see
from test_gui_setup import real_user

from arr.service.api_models import (
    Action,
    ProjectCheck,
    ProjectInfo,
    SaveProjectContextRequest,
    Severity,
)
from arr.service.gui.components import project_context
from arr.service.gui.components.project_context import ProjectContextPanel
from arr.service.gui.components.project_skills import ProjectSkillsPanel
from arr.service.gui.components.skill_editor import install_editor_js
from arr.service.gui.pages.projekte import NOT_YET_NOTE
from arr.service.mock_api import MockApi
from arr.service.real_api import RealApi

CLOSE = "<!-- /arr:user-agent -->"
EVIL = "<script>alert(1)</script>"


def names(api: MockApi) -> list[str]:
    return [p.name for p in api.state.projects]


def area_value(user: User, marker: str = "ctx-text") -> str:
    with user.client:
        return str(user.find(marker=marker).elements.pop().props.get("value", ""))


def element_props(user: User, marker: str) -> dict[str, object]:
    with user.client:
        return dict(user.find(marker=marker).elements.pop().props)


async def until(condition: Callable[[], bool], retries: int = 60) -> None:
    """Wait until `condition()` holds (the page updates after the click's roundtrip)."""
    for _ in range(retries):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition never held")


def checkbox_states(user: User, attr: str) -> dict[str, tuple[bool, bool]]:
    """`data-<attr>` of every checkbox → (checked, locked)."""
    out = {}
    with user.client:
        for node in _walk(user.client.layout):
            key = node.props.get(f"data-{attr}")
            if node.tag == "input" and key:
                out[str(key)] = ("checked" in node.props, "disabled" in node.props)
    return out


# --- A1: „In VS Code öffnen“ -------------------------------------------------------------------


async def test_vscode_button_says_what_it_would_do_and_is_locked_without_folder() -> None:
    api = MockApi()
    first = names(api)[0]
    path = (await api.get_project(first)).path
    async with gui_user(api) as user:
        await user.open(f"/projekte/{first}")
        await see(user, "Im Finder öffnen")
        assert "disabled" not in element_props(user, "open-vscode")
        user.find(marker="open-vscode").click()
        await see(user, f"In VS Code öffnen kommt mit der fertigen App. Pfad: {path}")
        await user.open("/projekte?zustand=fehler")
        await see(user, "nicht prüfbar, solange der Ordner fehlt")
        props = element_props(user, "open-vscode")
        assert "disabled" in props and "Ordner fehlt" in str(props.get("title"))
        await user.open(f"/projekte/{first}?zustand=fehler&ansicht=claude-md")
        await see(user, "Nicht lesbar, solange der Ordner fehlt.")


# --- A2: the editor behaves like the skill editor ----------------------------------------------


async def test_editor_saves_discards_and_sees_changes_outside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(project_context, "POLL_S", 0.05)
    api = MockApi()
    first = names(api)[0]
    original = (await api.get_project_context(first)).content
    async with gui_user(api) as user:
        await user.open(f"/projekte/{first}?ansicht=claude-md&bearbeiten=1")
        await see(user, "Speichern")
        assert area_value(user) == original
        user.find(marker="ctx-text").trigger("input", original + "Neue Zeile\n")
        user.find(marker="ctx-save").click()
        await see(user, "Gespeichert um")
        assert (await api.get_project_context(first)).content == original + "Neue Zeile\n"
        # discard asks first and brings back the saved text
        user.find(marker="ctx-text").trigger("input", "weg damit")
        user.find(marker="ctx-discard").click()
        await see(user, "Änderungen an der CLAUDE.md verwerfen?")
        user.find(marker="dialog-confirm").click()
        await see(user, "Änderungen verworfen.")
        assert area_value(user) == original + "Neue Zeile\n"
        # changed outside (another tab): banner while typing, saving does not overwrite
        user.find(marker="ctx-text").trigger("input", "mein Text")
        ctx = await api.get_project_context(first)
        await api.save_project_context(
            first, SaveProjectContextRequest(content="von außen\n", version=ctx.version)
        )
        await see(user, "CLAUDE.md wurde außerhalb geändert.")
        user.find(marker="ctx-save").click()
        await see(user, "dein Text steht noch im Editor")
        assert (await api.get_project_context(first)).content == "von außen\n"
        assert area_value(user) == "mein Text"
        # a block switch with unsaved changes is refused, the text stays
        user.find(marker="block-user-agent").trigger("change", True)
        await see(user, "Speichere oder verwirf zuerst deine Änderungen im Editor.")
        assert (await api.get_project_context(first)).content == "von außen\n"
        # reload (after confirming) shows the stored text
        user.find(marker="ctx-reload").click()
        await see(user, "verwerfen und neu laden?")
        user.find(marker="dialog-confirm").click()
        await see(user, "Neu geladen.")
        assert area_value(user) == "von außen\n"


# --- A3, A4: blocks, „bewusst aus“, lone marks ---------------------------------------------------


async def test_block_checkbox_takes_out_and_inserts_and_the_check_knows_off() -> None:
    api = MockApi()
    first = names(api)[0]
    original = (await api.get_project_context(first)).content
    async with gui_user(api) as user:
        await user.open(f"/projekte/{first}?ansicht=claude-md")
        html = await see(user, "Abschnitte von arr")
        assert (
            "geht nie an Research-Agenten" in html
            and "Abschnitt von arr · Arbeiten mit arr" in html
        )
        assert checkbox_states(user, "block") == {"user-agent": (True, False)}
        user.find(marker="block-user-agent").trigger("change", False)
        html = await see(user, "„Arbeiten mit arr“ herausgenommen")
        assert "Claude Code kennt in diesem Projekt die Hinweise zu arr nicht" in html
        assert "Das zählt nicht als unvollständig" in html and "bleibt vollständig" not in html
        off = (await api.get_project_context(first)).content
        assert off == original[: original.index("<!-- arr:")].rstrip("\n") + "\n"
        await user.open(f"/projekte/{first}")
        html = await see(user, "CLAUDE.md ohne arr-Block (bewusst aus)")
        assert "eingerichtet" in html
        await user.open(f"/projekte/{first}?ansicht=claude-md")
        await see(user, "Abschnitte von arr")
        user.find(marker="block-user-agent").trigger("change", True)
        await see(user, "„Arbeiten mit arr“ eingefügt (am Ende)")
        assert (await api.get_project_context(first)).content == original


async def test_a_lone_mark_is_shown_with_its_line_and_saved_anyway() -> None:
    api = MockApi()
    third = names(api)[2]
    ctx = await api.get_project_context(third)
    line = ctx.issues[0].line
    async with gui_user(api) as user:
        await user.open(f"/projekte/{third}")
        html = await see(user, f"CLAUDE.md: Marke ohne Partner in Zeile {line}")
        assert "CLAUDE.md bearbeiten" in html and "unvollständig" in html
        await user.open(f"/projekte/{third}?ansicht=claude-md")
        html = await see(user, f"CLAUDE.md, Zeile {line}")
        assert checkbox_states(user, "block") == {"user-agent": (False, True)}
        assert 'class="ctx-bad"' in html
        await user.open(f"/projekte/{third}?ansicht=claude-md&bearbeiten=1")
        await see(user, f"CLAUDE.md, Zeile {line}")
        user.find(marker="ctx-text").trigger("input", ctx.content + "Notiz\n")
        user.find(marker="ctx-save").click()
        await see(user, f"aber Zeile {line}: In der CLAUDE.md fehlt")
        assert (await api.get_project_context(third)).content.endswith("Notiz\n")
        user.find(marker="ctx-text").trigger("input", ctx.content + CLOSE + "\n")
        user.find(marker="ctx-save").click()
        await until(lambda: checkbox_states(user, "block") == {"user-agent": (True, False)})
        assert "Gespeichert um" in page_html(user) and "aber Zeile" not in page_html(user)
        assert (await api.get_project(third)).setup_ok


# --- A5: skills for Claude Code ------------------------------------------------------------------


async def test_skills_tab_offers_only_claude_code_skills_with_arr_required() -> None:
    api = MockApi()
    first, second = names(api)[:2]
    async with gui_user(api) as user:
        await user.open(f"/projekte/{second}?ansicht=skills")
        html = await see(user, "Skills für Claude Code")
        assert "Nur für Research-Agenten, hier nicht angeboten" in html and "sympy-check" in html
        states = checkbox_states(user, "skill")
        assert "sympy-check" not in states and states["arr"] == (True, True)
        assert states["exploration"] == (True, False) and states["proof-review"] == (False, False)
        assert "Pflicht: Über diesen Skill arbeitet Claude Code mit arr." in html
        assert "project.yaml" in html and ".claude/skills/" in html
        for tag in ("Group", "Werkzeug", "User-Agent"):
            assert f'<span class="tag">{tag}</span>' in html
        user.find(marker="pskill-proof-review").trigger("change", True)
        await see(user, "Gespeichert: Auswahl, 4 von 7 aktiv.")
        assert checkbox_states(user, "skill")["proof-review"] == (True, False)
        user.find(marker="radio-skills-mode-all").trigger("change")
        await see(user, "Gespeichert: Alle Skills, 7 von 7 aktiv.")
        assert all(v == (True, True) for v in checkbox_states(user, "skill").values())
        assert (await api.get_project_skills(second)).mode == "all"
        await user.open(f"/projekte/{first}?ansicht=skills")
        await see(user, "Skills für Claude Code")
        assert all(v == (True, True) for v in checkbox_states(user, "skill").values())


# --- A7: in the service the three parts are locked with a sentence -------------------------------


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("arr.auth._keyring_get", lambda service, account: None)
    return make_workfolder(tmp_path)


async def test_real_service_shows_the_parts_locked_without_error(wf: Path) -> None:
    async with real_user(wf) as (user, _api):
        for url in ("/projekte/demo", "/projekte/demo?ansicht=claude-md&bearbeiten=1"):
            await user.open(url)
            html = await see(user, NOT_YET_NOTE)
            assert "Einrichtung" in html and "Mit Claude Code arbeiten" in html  # as before
            assert 'class="tab-off"' in html and "Kommt im nächsten Schritt." in html
            assert "banner err banner-sm" not in html and "Traceback" not in html
            props = element_props(user, "open-vscode")
            assert "disabled" in props and props.get("title") == "Kommt im nächsten Schritt."
            assert "ctx-panel" not in html and "pskills" not in html


async def test_repair_of_claude_md_in_the_service_is_a_button_that_repairs(wf: Path) -> None:
    claude = wf / "projects" / "demo" / "CLAUDE.md"
    claude.write_text("# Projekt: demo\n\nMein Wissen.\n", "utf-8")
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo")
        html = await see(user, "CLAUDE.md ohne arr-Block")
        assert 'href="/projekte/demo">Reparieren</a>' not in html  # no link that only reloads
        user.find(marker="repair-claude_md").click()
        await see(user, "„demo“ repariert.")
        text = claude.read_text("utf-8")
        assert text.startswith("# Projekt: demo\n\nMein Wissen.\n")
        assert "<!-- arr:user-agent -->" in text and "<!-- /arr:user-agent -->" in text


class _FolderGone(RealApi):
    """The service with a project whose folder is missing (a `folder` check, as in the mock)."""

    async def list_projects(self) -> list[ProjectInfo]:
        projects = await super().list_projects()
        gone = ProjectCheck(
            key="folder",
            ok=False,
            severity=Severity.ERROR,
            message="demo fehlt unter projects.",
            action=Action(label="Ordner suchen", url="/projekte/demo"),
        )
        return [
            p.model_copy(update={"setup_ok": False, "checks": [gone, *p.checks]}) for p in projects
        ]


async def test_real_service_locks_the_parts_the_same_way_when_the_folder_is_missing(
    wf: Path,
) -> None:
    api = _FolderGone(wf, base_url="http://test")
    async with gui_user(api) as user:  # type: ignore[arg-type]
        await api.start()
        try:
            await user.open("/projekte/demo?ansicht=skills")
            html = await see(user, NOT_YET_NOTE)
            assert 'class="tab-off"' in html and 'data-tab="skills"' not in html
            assert "data-view-missing" not in html  # not the mock's „Nicht lesbar …“
            assert "nicht prüfbar, solange der Ordner fehlt" in html  # the overview as before
            assert "disabled" in element_props(user, "open-vscode")
        finally:
            await api.close()


# --- A8: text from files and names only escaped --------------------------------------------------


async def test_names_titles_descriptions_and_claude_md_are_escaped() -> None:
    api = MockApi()
    first = names(api)[0]
    project = api.state.projects[0]
    api.state.projects[0] = project.model_copy(update={"title": EVIL})
    for i, skill in enumerate(api.state.skills):
        if skill.name == "exploration":
            api.state.skills[i] = skill.model_copy(update={"description": EVIL})
    ctx = await api.get_project_context(first)
    await api.save_project_context(
        first,
        SaveProjectContextRequest(
            content=f"# {EVIL}\n<img src=x onerror=alert(2)>\n" + ctx.content, version=ctx.version
        ),
    )
    async with gui_user(api) as user:
        for view in ("", "?ansicht=claude-md", "?ansicht=skills"):
            await user.open(f"/projekte/{first}{view}")
            html = await see(user, "&lt;script&gt;alert(1)&lt;/script&gt;")
            assert EVIL not in html and "<img src=x" not in html
        # a project name with markup, through the building blocks alone (A9 style)
        api.state.projects[1] = api.state.projects[1].model_copy(update={"name": "x" + EVIL})

        @ui.page("/proto-evil")
        async def evil() -> None:
            install_editor_js()
            await ProjectContextPanel(api, "x" + EVIL, toast=lambda _m: None, editing=True).build()
            await ProjectSkillsPanel(api, "x" + EVIL, toast=lambda _m: None).build()

        await user.open("/proto-evil")
        html = await see(user, "Skills für Claude Code")
        assert EVIL not in html and "&lt;script&gt;" in html
        aria = str(element_props(user, "ctx-text").get("aria-label"))
        assert EVIL not in aria


# --- A9: the building blocks work without the project page ---------------------------------------


async def test_editor_and_skill_list_work_alone() -> None:
    api = MockApi()
    second = names(api)[1]
    async with gui_user(api) as user:
        messages: list[str] = []

        @ui.page("/proto-alone")
        async def alone() -> None:
            install_editor_js()
            changed: list[str] = []
            panel = ProjectContextPanel(
                api,
                second,
                toast=messages.append,
                editing=True,
                on_changed=lambda ctx: changed.append(ctx.version),
            )
            assert await panel.build()
            assert await ProjectSkillsPanel(api, second, toast=messages.append).build()

        await user.open("/proto-alone")
        html = await see(user, "Skills für Claude Code")
        assert "Abschnitte von arr" in html and "Arbeiten mit arr" in html
        assert area_value(user).startswith("# Projekt:")
        user.find(marker="block-user-agent").trigger("change", True)
        await see(user, "„Arbeiten mit arr“ eingefügt (am Ende)")
        assert "<!-- arr:user-agent -->" in area_value(user)
        user.find(marker="pskill-roundtable").trigger("change", True)
        await see(user, "Gespeichert: Auswahl, 4 von 7 aktiv.")
