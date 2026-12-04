"""Existing project folders with capital letters (Auftrag W4c-07 §6.6, Entscheidung 27): the
service opens and edits them like any other; a name that differs only in case is „not found“
on either kind of file system; every attack on the name from the review of W4c-06 stays
refused. No program starts: `FolderOpener` gets a starter of the test.
"""

import os
from pathlib import Path

import pytest
from service_kit import make_workfolder
from test_gui_projects_proto import element_props
from test_gui_screens import see, see_project
from test_gui_setup import real_user

from arr.service.api_models import (
    ApiException,
    ErrorCode,
    SaveProjectContextRequest,
    SetProjectSkillsRequest,
)
from arr.service.gui.pages.projekte import EXISTING, SLUG
from arr.service.real_api import RealApi
from arr.service.real_api.projects import NAME, FolderOpener
from arr.workfolder import setup_project

UPPER = "Mein-Projekt_2"


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    root = make_workfolder(tmp_path)
    (root / "projects" / UPPER).mkdir(parents=True)
    setup_project(root / "projects" / UPPER)
    return root


@pytest.fixture
def api(wf: Path) -> RealApi:
    return RealApi(wf, base_url="http://test")


def case_blind(folder: Path) -> bool:
    """Whether this file system finds an entry under another case."""
    return (folder.parent / folder.name.swapcase()).exists()


async def test_a_folder_with_capitals_opens_and_is_edited(api: RealApi, wf: Path) -> None:
    calls: list[list[str]] = []
    api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
    folder = str((wf / "projects" / UPPER).absolute())
    assert (await api.open_project_in_vscode(UPPER)).opened
    assert (await api.open_project_folder(UPPER)).opened
    assert calls == [
        ["/usr/bin/open", "-a", "Visual Studio Code", folder],
        ["/usr/bin/open", "-R", folder],
    ]
    context = await api.get_project_context(UPPER)
    saved = await api.save_project_context(
        UPPER,
        SaveProjectContextRequest(content=context.content + "\nNotiz.\n", version=context.version),
    )
    assert saved.content.endswith("Notiz.\n")
    assert (wf / "projects" / UPPER / "CLAUDE.md").read_text("utf-8").endswith("Notiz.\n")
    skills = await api.set_project_skills(UPPER, SetProjectSkillsRequest(mode="all"))
    assert skills.mode == "all"


async def test_a_name_that_differs_only_in_case_is_not_found(api: RealApi, wf: Path) -> None:
    calls: list[list[str]] = []
    api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
    blind = case_blind(wf / "projects" / UPPER)  # macOS: usually True; Linux CI: False
    for other in (UPPER.lower(), UPPER.upper(), UPPER.swapcase()):
        for call in (
            api.open_project_in_vscode,
            api.open_project_folder,
            api.get_project_context,
            api.get_project_skills,
        ):
            with pytest.raises(ApiException) as caught:
                await call(other)
            assert caught.value.error.code is ErrorCode.NOT_FOUND, (other, blind)
    assert calls == []


@pytest.mark.parametrize(
    "name",
    ["-R", "..", ".", "A/../b", "a.app", "Demo\x07", "Demo\n", "x" * 65, "", " Demo", "Ä-Projekt"],
)
async def test_attacks_on_the_name_stay_refused(api: RealApi, wf: Path, name: str) -> None:
    calls: list[list[str]] = []
    api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
    for call in (api.open_project_in_vscode, api.open_project_folder, api.get_project_context):
        with pytest.raises(ApiException) as caught:
            await call(name)
        assert caught.value.error.code is ErrorCode.INVALID, repr(name)
    assert calls == []
    assert not NAME.fullmatch(name) and not EXISTING.fullmatch(name)


def test_new_projects_keep_the_old_rule() -> None:
    assert not SLUG.match(UPPER) and SLUG.match("mein-projekt")
    assert NAME.pattern == EXISTING.pattern  # service and page agree
    assert NAME.fullmatch("x" * 64) and not NAME.fullmatch("x" * 65)


async def test_the_page_unlocks_a_folder_with_capitals(wf: Path) -> None:
    async with real_user(wf) as (user, _api):
        await user.open(f"/projekte/{UPPER}")
        html = await see_project(user, UPPER)
        assert "nimmt arr nicht" not in html
        for marker in ("open-vscode", "open-finder"):
            assert "disabled" not in element_props(user, marker), marker
        await user.open(f"/projekte/{UPPER}?ansicht=claude-md")
        html = await see(user, "Abschnitte von arr")
        assert "nimmt arr nicht" not in html


def test_the_case_check_compares_entries_not_lookups(wf: Path) -> None:
    """The exact entry decides, also where `is_dir()` would find the other case."""
    projects = wf / "projects"
    assert UPPER in os.listdir(projects) and UPPER.lower() not in os.listdir(projects)
