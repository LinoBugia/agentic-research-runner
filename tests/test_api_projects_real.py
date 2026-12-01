"""Projects at the real service (`RealApi`, workfolder below `tmp_path`): CLAUDE.md with arr's
blocks, „bewusst aus“ in project.yaml, skills per project, opening the folder.

No model, no run; the starter of programs is replaced, the real one must never be called.
"""

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from service_kit import make_workfolder

from arr.project_context import BLOCKS, USER_AGENT_BLOCK
from arr.service.api_models import (
    ApiException,
    ErrorCode,
    SaveProjectContextRequest,
    SetContextBlockRequest,
    SetProjectSkillsRequest,
)
from arr.service.real_api import RealApi
from arr.service.real_api import projects as projects_module
from arr.service.real_api.projects import FolderOpener
from arr.workfolder import load_project_settings, setup_project

KIND = USER_AGENT_BLOCK
OPEN, CLOSE = f"<!-- arr:{KIND} -->", f"<!-- /arr:{KIND} -->"
YAML = (
    "# Meine Einstellungen für arr\n"
    "skills: all   # alle Skills\n"
    "copy_exclude: [data/**]   # große Daten\n"
    "read_dirs: []\n"
    "# Kommentar am Ende\n"
)


def skill(root: Path, name: str, audience: str | None = None) -> None:
    folder = root / "skills" / name
    folder.mkdir(parents=True)
    meta = f"metadata:\n  arr-audience: {audience}\n" if audience else ""
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Skill {name}.\n{meta}---\n\n# {name}\n", "utf-8"
    )


@pytest.fixture(autouse=True)
def no_real_program(monkeypatch: pytest.MonkeyPatch) -> None:
    """A9: the real starter is never called in these tests."""

    def refuse(argv: Sequence[str]) -> None:
        raise AssertionError(f"a test tried to start a program: {argv}")

    monkeypatch.setattr(projects_module, "_start", refuse)


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    root = make_workfolder(tmp_path)
    skill(root, "notiz")
    skill(root, "rechnen", "research")
    setup_project(root / "projects" / "demo")
    (root / "projects" / "demo" / "project.yaml").write_text(YAML, "utf-8")
    return root


@pytest.fixture
def api(wf: Path) -> RealApi:
    return RealApi(wf, base_url="http://test")


def claude(wf: Path) -> Path:
    return wf / "projects" / "demo" / "CLAUDE.md"


def yaml_text(wf: Path) -> str:
    return (wf / "projects" / "demo" / "project.yaml").read_text("utf-8")


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


async def check(api: RealApi, key: str = "claude_md"):  # type: ignore[no-untyped-def]
    project = await api.get_project("demo")
    return next(c for c in project.checks if c.key == key), project


# --- A3: checkbox off and on: file and project.yaml together ---------------------------------


async def test_switching_changes_file_and_project_yaml_together(api: RealApi, wf: Path) -> None:
    before = claude(wf).read_text("utf-8")
    ctx = await api.get_project_context("demo")
    assert ctx.blocks[0].present and not ctx.blocks[0].changed and not ctx.missing
    off = await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
    )
    assert OPEN not in claude(wf).read_text("utf-8") and not off.blocks[0].present
    assert claude(wf).read_text("utf-8") == before[: before.index(OPEN)].rstrip("\n") + "\n"
    text = yaml_text(wf)
    assert load_project_settings(wf / "projects" / "demo").context_blocks_off == [KIND]
    for kept in (
        "# Meine Einstellungen für arr",
        "# alle Skills",
        "# große Daten",
        "# Kommentar am Ende",
    ):
        assert kept in text, kept
    on = await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=True, version=off.version)
    )
    assert on.blocks[0].present and claude(wf).read_text("utf-8") == before
    assert "context_blocks_off" not in yaml_text(wf) and "# große Daten" in yaml_text(wf)


@pytest.mark.parametrize("present", [False, True])
async def test_a_failing_file_write_puts_project_yaml_back(
    api: RealApi, wf: Path, monkeypatch: pytest.MonkeyPatch, present: bool
) -> None:
    ctx = await api.get_project_context("demo")
    if present:  # start from „off“
        ctx = await api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
        )
    yaml_before, file_before = yaml_text(wf), claude(wf).read_text("utf-8")

    def broken(*_args: object) -> None:
        raise ApiException.of(ErrorCode.INVALID, "Platte voll")

    monkeypatch.setattr(projects_module, "_write", broken)
    with pytest.raises(ApiException):
        await api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=present, version=ctx.version)
        )
    assert load_project_settings(wf / "projects" / "demo") == load_project_settings_from(
        yaml_before, wf
    )
    assert claude(wf).read_text("utf-8") == file_before


def load_project_settings_from(text: str, wf: Path):  # type: ignore[no-untyped-def]
    other = wf / "projects" / "vergleich"
    other.mkdir(exist_ok=True)
    (other / "project.yaml").write_text(text, "utf-8")
    return load_project_settings(other)


async def test_an_invalid_project_yaml_is_not_overwritten(api: RealApi, wf: Path) -> None:
    (wf / "projects" / "demo" / "project.yaml").write_text("skills: 7\n", "utf-8")
    ctx = await api.get_project_context("demo")
    before = snapshot(wf)
    for call in (
        api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
        ),
        api.set_project_skills("demo", SetProjectSkillsRequest(mode="all")),
    ):
        with pytest.raises(ApiException) as caught:
            await call
        assert caught.value.error.code is ErrorCode.INVALID
        assert (
            "project.yaml" in caught.value.error.message
            and "Korrigiere" in caught.value.error.message
        )
    assert snapshot(wf) == before


# --- A4: the check row in three cases; set-up keeps a block off on purpose ----------------------


async def test_check_row_and_setup_know_off_on_purpose(api: RealApi, wf: Path) -> None:
    ctx = await api.get_project_context("demo")
    await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
    )
    row, project = await check(api)
    assert row.ok and row.message == "CLAUDE.md ohne arr-Block (bewusst aus)" and project.setup_ok
    await api.setup_project("demo")  # „Reparieren“
    assert OPEN not in claude(wf).read_text("utf-8")
    setup_project(wf / "projects" / "demo")  # the core, e.g. `arr setup`
    assert OPEN not in claude(wf).read_text("utf-8")
    # by hand back in despite the entry: fine, the box shows „on“
    claude(wf).write_text(claude(wf).read_text("utf-8") + "\n" + BLOCKS[KIND].text + "\n", "utf-8")
    row, _ = await check(api)
    assert row.ok and "mit arr-Block" in row.message
    assert (await api.get_project_context("demo")).blocks[0].present


async def test_a_block_deleted_by_accident_is_incomplete_and_repaired(
    api: RealApi, wf: Path
) -> None:
    text = claude(wf).read_text("utf-8")
    claude(wf).write_text(text[: text.index(OPEN)], "utf-8")
    row, project = await check(api)
    assert not row.ok and "ohne arr-Block" in row.message and not project.setup_ok
    assert row.action is not None and row.action.label == "Reparieren"
    await api.setup_project("demo")
    assert OPEN in claude(wf).read_text("utf-8")


async def test_a_lone_mark_gets_a_link_into_the_editor(api: RealApi, wf: Path) -> None:
    claude(wf).write_text("# P\n" + OPEN + "\nohne Ende\n", "utf-8")
    row, _ = await check(api)
    assert not row.ok and row.message == "CLAUDE.md: Marke ohne Partner in Zeile 2"
    assert (
        row.action is not None and row.action.url == "/projekte/demo?ansicht=claude-md&bearbeiten=1"
    )


# --- A5: saving like a skill file ----------------------------------------------------------------


async def test_save_version_conflict_size_and_utf8(api: RealApi, wf: Path) -> None:
    ctx = await api.get_project_context("demo")
    saved = await api.save_project_context(
        "demo", SaveProjectContextRequest(content=ctx.content + "Neu\n", version=ctx.version)
    )
    assert saved.version != ctx.version and claude(wf).read_text("utf-8").endswith("Neu\n")
    claude(wf).write_text("von außen\n", "utf-8")
    with pytest.raises(ApiException) as conflict:
        await api.save_project_context(
            "demo", SaveProjectContextRequest(content="mein Text\n", version=saved.version)
        )
    assert conflict.value.error.code is ErrorCode.CONFLICT
    assert claude(wf).read_text("utf-8") == "von außen\n"
    current = await api.get_project_context("demo")
    with pytest.raises(ApiException) as big:
        await api.save_project_context(
            "demo", SaveProjectContextRequest(content="x" * 300_000, version=current.version)
        )
    assert big.value.error.code is ErrorCode.INVALID and "256 KB" in big.value.error.message
    claude(wf).write_bytes(b"# P\n\xff\xfe\n")
    with pytest.raises(ApiException) as latin:
        await api.get_project_context("demo")
    assert "UTF-8" in latin.value.error.message


async def test_save_keeps_crlf_and_mode(api: RealApi, wf: Path) -> None:
    claude(wf).write_bytes(b"# P\r\n\r\nWissen\r\n")
    claude(wf).chmod(0o640)
    ctx = await api.get_project_context("demo")
    on = await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=True, version=ctx.version)
    )
    data = claude(wf).read_bytes()
    assert data.startswith(b"# P\r\n\r\nWissen\r\n") and data.count(b"\n") == data.count(b"\r\n")
    off = await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=False, version=on.version)
    )
    assert (
        claude(wf).read_bytes() == b"# P\r\n\r\nWissen\r\n"
        and off.content == "# P\r\n\r\nWissen\r\n"
    )
    assert (claude(wf).stat().st_mode & 0o777) == 0o640


async def test_a_claude_md_that_is_a_link_is_never_written(
    api: RealApi, wf: Path, tmp_path: Path
) -> None:
    target = tmp_path / "anderswo.md"
    target.write_text("# Fremd\n", "utf-8")
    claude(wf).unlink()
    os.symlink(target, claude(wf))
    for call in (
        api.save_project_context("demo", SaveProjectContextRequest(content="x\n", version="v")),
        api.set_project_block("demo", KIND, SetContextBlockRequest(present=True, version="v")),
        api.get_project_context("demo"),
    ):
        with pytest.raises(ApiException) as caught:
            await call
        assert "Verweis" in caught.value.error.message
    assert target.read_text("utf-8") == "# Fremd\n" and claude(wf).is_symlink()


async def test_a_missing_claude_md_is_shown_and_repair_creates_it(api: RealApi, wf: Path) -> None:
    claude(wf).unlink()
    ctx = await api.get_project_context("demo")
    assert ctx.missing and ctx.content == ""
    with pytest.raises(ApiException) as caught:
        await api.set_project_block("demo", KIND, SetContextBlockRequest(present=True, version=""))
    assert "Reparieren" in caught.value.error.message
    await api.setup_project("demo")
    assert (await api.get_project_context("demo")).blocks[0].present


# --- A6 (B8): a lone mark behind a full block ---------------------------------------------------


async def test_a_lone_mark_behind_a_full_block_refuses_with_a_sentence(
    api: RealApi, wf: Path
) -> None:
    claude(wf).write_text(claude(wf).read_text("utf-8") + "\nText\n" + OPEN + "\n", "utf-8")
    ctx = await api.get_project_context("demo")
    assert ctx.blocks[0].present and ctx.issues
    before = snapshot(wf)
    with pytest.raises(ApiException) as caught:
        await api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
        )
    assert caught.value.error.code is ErrorCode.INVALID
    assert caught.value.error.message.startswith(f"Zeile {ctx.issues[0].line}: In der CLAUDE.md")
    assert snapshot(wf) == before


# --- A7: skills per project ---------------------------------------------------------------------


async def test_skills_are_written_and_linked_foreign_entries_stay(
    api: RealApi, wf: Path, tmp_path: Path
) -> None:
    links = wf / "projects" / "demo" / ".claude" / "skills"
    (links / "eigener-ordner").mkdir()
    elsewhere = tmp_path / "fremd"
    elsewhere.mkdir()
    os.symlink(elsewhere, links / "fremd")
    every = await api.get_project_skills("demo")
    assert every.mode == "all" and every.skills[0].name == "arr" and every.skills[0].locked
    assert "rechnen" in every.hidden and "rechnen" not in [s.name for s in every.skills]
    chosen = await api.set_project_skills(
        "demo", SetProjectSkillsRequest(mode="list", skills=["notiz"])
    )
    assert load_project_settings(wf / "projects" / "demo").skills == ["arr", "notiz"]
    assert "# große Daten" in yaml_text(wf) and "# Kommentar am Ende" in yaml_text(wf)
    assert {s.name for s in chosen.skills if s.active} == {"arr", "notiz"}
    linked = sorted(p.name for p in links.iterdir() if p.is_symlink())
    assert linked == ["arr", "fremd", "notiz"]
    assert (links / "eigener-ordner").is_dir() and os.readlink(links / "fremd") == str(elsewhere)
    with pytest.raises(ApiException) as research:
        await api.set_project_skills(
            "demo", SetProjectSkillsRequest(mode="list", skills=["rechnen"])
        )
    assert "nur für Research-Agenten" in research.value.error.message
    back = await api.set_project_skills("demo", SetProjectSkillsRequest(mode="all"))
    assert back.mode == "all" and load_project_settings(wf / "projects" / "demo").skills == "all"
    assert (links / "arr").is_symlink() and "rechnen" not in [p.name for p in links.iterdir()]


async def test_a_list_without_arr_gets_arr(api: RealApi, wf: Path) -> None:
    (wf / "projects" / "demo" / "project.yaml").write_text("skills: [notiz]\n", "utf-8")
    data = await api.get_project_skills("demo")
    assert [s.name for s in data.skills if s.active] == ["arr", "notiz"]
    setup_project(wf / "projects" / "demo")
    assert (wf / "projects" / "demo" / ".claude" / "skills" / "arr").is_symlink()


# --- A8, A9: opening the folder --------------------------------------------------------------


async def test_open_uses_the_exact_argument_list_and_the_folder_of_arr(
    api: RealApi, wf: Path
) -> None:
    calls: list[list[str]] = []
    api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
    folder = str((wf / "projects" / "demo").absolute())
    vscode = await api.open_project_in_vscode("demo")
    finder = await api.open_project_folder("demo")
    assert calls == [
        ["/usr/bin/open", "-a", "Visual Studio Code", folder],
        ["/usr/bin/open", folder],
    ]
    assert vscode.opened and finder.opened and os.path.isabs(vscode.path)
    for bad in ("a/b", "..", "../demo", "-demo", "demo\x07", "demo\n", "", "Demo", " demo"):
        for call in (api.open_project_in_vscode, api.open_project_folder):
            with pytest.raises(ApiException) as caught:
                await call(bad)
            assert caught.value.error.code is ErrorCode.INVALID, bad
    with pytest.raises(ApiException) as unknown:
        await api.open_project_folder("gibt-es-nicht")
    assert unknown.value.error.code is ErrorCode.NOT_FOUND
    assert len(calls) == 2


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("open"),
        subprocess.CalledProcessError(1, "open"),
        subprocess.TimeoutExpired("open", 15),
    ],
)
async def test_a_failed_start_gives_a_sentence(api: RealApi, error: Exception) -> None:
    def fail(_argv: Sequence[str]) -> None:
        raise error

    api.projects.opener = FolderOpener(fail, platform="darwin")
    result = await api.open_project_in_vscode("demo")
    assert not result.opened and "Ist VS Code installiert?" in result.message
    result = await api.open_project_folder("demo")
    assert not result.opened and "ließ sich nicht im Finder öffnen" in result.message


async def test_off_macos_nothing_starts_and_the_default_starter_is_never_used(api: RealApi) -> None:
    assert api.projects.opener.run is None  # the real starter, looked up per call
    api.projects.opener.platform = "linux"
    result = await api.open_project_in_vscode("demo")  # `_start` would fail this test
    assert not result.opened and "nur auf macOS" in result.message
    assert FolderOpener.argv("vscode", Path("/x/y")) == [
        "/usr/bin/open",
        "-a",
        "Visual Studio Code",
        "/x/y",
    ]
