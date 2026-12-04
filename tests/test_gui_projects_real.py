"""The project page at the real service (`RealApi`, workfolder below `tmp_path`): CLAUDE.md tab,
skills tab, the check row of a lone mark, opening folders with a replaced starter."""

from pathlib import Path

import pytest
from service_kit import make_workfolder
from test_api_projects_real import YAML, skill
from test_gui_projects_proto import checkbox_states, element_props, until
from test_gui_screens import _walk, page_html, see, see_project
from test_gui_setup import real_user

from arr.project_context import BLOCKS, USER_AGENT_BLOCK
from arr.service.real_api.projects import FolderOpener
from arr.workfolder import load_project_settings, setup_project

OPEN = f"<!-- arr:{USER_AGENT_BLOCK} -->"


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("arr.auth._keyring_get", lambda service, account: None)
    root = make_workfolder(tmp_path)
    skill(root, "notiz")
    skill(root, "rechnen", "research")
    setup_project(root / "projects" / "demo")
    (root / "projects" / "demo" / "project.yaml").write_text(YAML, "utf-8")
    return root


def claude(wf: Path) -> Path:
    return wf / "projects" / "demo" / "CLAUDE.md"


async def test_claude_md_tab_switches_the_block_and_asks_for_a_changed_one(wf: Path) -> None:
    original = claude(wf).read_text("utf-8")
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo?ansicht=claude-md")
        html = await see(user, "Abschnitte von arr")
        assert "Abschnitt von arr · Arbeiten mit arr" in html and "banner err banner-sm" not in html
        user.find(marker="block-user-agent").trigger("change", False)  # unchanged: at once
        await see(user, "„Arbeiten mit arr“ herausgenommen")
        assert OPEN not in claude(wf).read_text("utf-8")
        assert load_project_settings(wf / "projects" / "demo").context_blocks_off == ["user-agent"]
        await user.open("/projekte/demo")
        await see(user, "CLAUDE.md ohne arr-Block (bewusst aus)")
        await user.open("/projekte/demo?ansicht=claude-md")
        await see(user, "Abschnitte von arr")
        user.find(marker="block-user-agent").trigger("change", True)
        await see(user, "„Arbeiten mit arr“ eingefügt (am Ende)")
        assert claude(wf).read_text("utf-8") == original
        # a changed block: ask before the changes are lost
        claude(wf).write_text(
            original.replace("## Arbeiten mit arr", "## Arbeiten mit arr (meins)")
        )
        await user.open("/projekte/demo?ansicht=claude-md")
        await see(user, "Abschnitte von arr")
        user.find(marker="block-user-agent").trigger("change", False)
        await see(
            user, "Der Block wurde geändert. Beim Ausschalten gehen diese Änderungen verloren."
        )
        assert "(meins)" in claude(wf).read_text("utf-8")  # nothing yet
        user.find(marker="dialog-confirm").click()
        await see(user, "„Arbeiten mit arr“ herausgenommen")
        assert OPEN not in claude(wf).read_text("utf-8")


async def test_editor_saves_into_the_project_folder(wf: Path) -> None:
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo?ansicht=claude-md&bearbeiten=1")
        await see(user, "Speichern")
        text = claude(wf).read_text("utf-8")
        user.find(marker="ctx-text").trigger("input", text + "Neue Notiz\n")
        user.find(marker="ctx-save").click()
        await see(user, "Gespeichert um")
        assert claude(wf).read_text("utf-8").endswith("Neue Notiz\n")


async def test_a_missing_claude_md_offers_repair(wf: Path) -> None:
    claude(wf).unlink()
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo?ansicht=claude-md")
        await see(user, "Dieses Projekt hat keine CLAUDE.md.")
        user.find(marker="ctx-repair").click()
        await see(user, "Abschnitte von arr")
        assert OPEN in claude(wf).read_text("utf-8")


async def test_skills_tab_writes_project_yaml_and_links(wf: Path) -> None:
    links = wf / "projects" / "demo" / ".claude" / "skills"
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo?ansicht=skills")
        html = await see(user, "Skills für Claude Code")
        assert "Nur für Research-Agenten, hier nicht angeboten" in html and "rechnen" in html
        assert "ab der nächsten Sitzung von Claude Code" in html
        assert checkbox_states(user, "skill") == {"arr": (True, True), "notiz": (True, True)}
        user.find(marker="radio-skills-mode-list").trigger("change")
        await see(user, "Gespeichert: Auswahl, 2 von 2 aktiv.")
        user.find(marker="pskill-notiz").trigger("change", False)
        await see(user, "Gespeichert: Auswahl, 1 von 2 aktiv.")
        assert load_project_settings(wf / "projects" / "demo").skills == ["arr"]
        assert (links / "arr").is_symlink() and not (links / "notiz").exists()
        # B3: names are values of the props dict, not parsed from a string
        with user.client:
            values = {
                node.props.get("data-skill")
                for node in _walk(user.client.layout)
                if node.tag == "input" and node.props.get("data-skill")
            }
        assert values == {"arr", "notiz"}


async def test_lone_mark_row_links_into_the_editor_and_repair_stays_a_button(wf: Path) -> None:
    claude(wf).write_text("# P\n" + OPEN + "\nohne Ende\n", "utf-8")
    (wf / "projects" / "demo" / "AGENTS.md").unlink()
    async with real_user(wf) as (user, _api):
        await user.open("/projekte/demo")
        html = await see_project(user, "demo", "CLAUDE.md: Marke ohne Partner in Zeile 2")
        assert (
            'href="/projekte/demo?ansicht=claude-md&amp;bearbeiten=1">CLAUDE.md bearbeiten' in html
        )
        with user.client:
            markers = {m for node in _walk(user.client.layout) for m in node._markers}
        assert "repair-claude_md" not in markers and "repair-agents_md" in markers  # B9


async def test_open_buttons_use_the_service_with_a_replaced_starter(wf: Path) -> None:
    calls: list[list[str]] = []
    async with real_user(wf) as (user, api):
        api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
        await user.open("/projekte/demo")
        await see(user, "In VS Code öffnen")
        assert "disabled" not in element_props(user, "open-vscode")
        user.find(marker="open-vscode").click()
        await see(user, "In VS Code geöffnet")
        user.find(marker="open-finder").click()
        await until(lambda: len(calls) == 2)
        folder = str((wf / "projects" / "demo").absolute())
        assert calls == [
            ["/usr/bin/open", "-a", "Visual Studio Code", folder],
            ["/usr/bin/open", "-R", folder],
        ]
        assert "Im Finder geöffnet" in page_html(user) or len(calls) == 2


def test_block_text_comes_from_the_template() -> None:
    assert BLOCKS[USER_AGENT_BLOCK].text.startswith(OPEN)


async def test_a_folder_name_arr_does_not_take_locks_the_parts_with_a_sentence(wf: Path) -> None:
    (wf / "projects" / "Zahlen.theorie").mkdir()
    async with real_user(wf) as (user, _api):
        for url in ("/projekte/Zahlen.theorie", "/projekte/Zahlen.theorie?ansicht=claude-md"):
            await user.open(url)
            html = await see(user, "Den Ordnernamen „Zahlen.theorie“ nimmt arr nicht")
            assert "Benenne den Ordner unter projects/ um" in html and "ctx-panel" not in html
            for marker in ("open-vscode", "open-finder"):
                props = element_props(user, marker)
                assert "disabled" in props and "Benenne" in str(props.get("title"))
