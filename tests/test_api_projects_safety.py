"""Projects at the real service, the edges: settings files written safely (links, parallel
changes, FIFO, folder, write protection), no writing out of the project, odd folder names, the
real starter of programs (with `subprocess.run` replaced), the core scan on large input."""

import asyncio
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from service_kit import make_workfolder
from test_api_projects_real import YAML, claude, skill, snapshot

from arr.errors import ArrError
from arr.project_context import (
    BLOCKS,
    USER_AGENT_BLOCK,
    context_issues,
    remove_block,
    strip_arr_blocks,
)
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
from arr.service.real_api.projects import _start as real_start
from arr.workfolder import (
    load_project_settings,
    load_workfolder_settings,
    setup_project,
    update_project_settings,
    update_settings_file,
)

KIND = USER_AGENT_BLOCK
OPEN = f"<!-- arr:{KIND} -->"
OTHER_OPEN, OTHER_CLOSE = "<!-- arr:mcp -->", "<!-- /arr:mcp -->"


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    root = make_workfolder(tmp_path)
    skill(root, "notiz")
    setup_project(root / "projects" / "demo")
    (root / "projects" / "demo" / "project.yaml").write_text(YAML, "utf-8")
    return root


@pytest.fixture
def api(wf: Path) -> RealApi:
    return RealApi(wf, base_url="http://test")


def demo(wf: Path) -> Path:
    return wf / "projects" / "demo"


# --- B1: one safe writer for project.yaml and arr.yaml -----------------------------------------


@pytest.mark.parametrize("which", ["project", "workfolder"])
def test_a_link_under_the_old_temp_name_is_left_alone(wf: Path, tmp_path: Path, which: str) -> None:
    folder = demo(wf) if which == "project" else wf
    name = "project.yaml" if which == "project" else "arr.yaml"
    outside = tmp_path / "fremd.txt"
    outside.write_text("fremd\n", "utf-8")
    outside.chmod(0o600)
    os.symlink(outside, folder / f".{name}.{os.getpid()}.tmp")
    if which == "project":
        update_project_settings(folder, lambda d: d.__setitem__("copy_exclude", ["x/**"]))
    else:
        update_settings_file(folder, lambda d: d.setdefault("concurrency", {}).__setitem__("a", 2))
    assert outside.read_text("utf-8") == "fremd\n" and (outside.stat().st_mode & 0o777) == 0o600
    assert (folder / name).is_file() and not (folder / name).is_symlink()
    assert not [p for p in folder.iterdir() if p.name.endswith(".tmp") and not p.is_symlink()]


@pytest.mark.parametrize("which", ["project", "workfolder"])
def test_two_parallel_changes_both_stay(wf: Path, which: str) -> None:
    for _round in range(10):
        errors: list[BaseException] = []

        def change(key: str, value: Any, errors: list[BaseException] = errors) -> None:
            try:
                if which == "project":
                    update_project_settings(demo(wf), lambda d: d.__setitem__(key, value))
                else:
                    update_settings_file(
                        wf, lambda d: d.setdefault("concurrency", {}).__setitem__(key, value)
                    )
            except BaseException as exc:  # noqa: BLE001 - collected for the assertion
                errors.append(exc)

        a, b = (
            (("copy_exclude", [f"a{_round}/**"]), ("context_blocks_off", [KIND]))
            if which == "project"
            else ((f"a{_round}", 1), (f"b{_round}", 2))
        )
        threads = [threading.Thread(target=change, args=a), threading.Thread(target=change, args=b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        if which == "project":
            settings = load_project_settings(demo(wf))
            assert settings.copy_exclude == [f"a{_round}/**"]
            assert settings.context_blocks_off == [KIND]
            update_project_settings(demo(wf), lambda d: d.pop("context_blocks_off", None))
        else:
            concurrency = load_workfolder_settings(wf).concurrency
            assert concurrency[f"a{_round}"] == 1 and concurrency[f"b{_round}"] == 2


# --- B2, B4: project.yaml that is no regular file, a link or write-protected -------------------


@pytest.mark.parametrize("kind", ["fifo", "folder", "link", "readonly"])
async def test_an_odd_project_yaml_gives_a_sentence_and_nothing_is_written(
    api: RealApi, wf: Path, tmp_path: Path, kind: str
) -> None:
    file = demo(wf) / "project.yaml"
    file.unlink()
    if kind == "fifo":
        os.mkfifo(file)
    elif kind == "folder":
        file.mkdir()
    elif kind == "link":
        target = tmp_path / "anderswo.yaml"
        target.write_text("skills: all\n", "utf-8")
        os.symlink(target, file)
    else:
        file.write_text("skills: all\n", "utf-8")
        file.chmod(0o444)
    ctx = await api.get_project_context("demo")
    before = {p: b for p, b in snapshot(wf).items() if "project.yaml" not in p}
    for call in (
        api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
        ),
        api.set_project_skills("demo", SetProjectSkillsRequest(mode="list", skills=["notiz"])),
    ):
        with pytest.raises(ApiException) as caught:
            await asyncio.wait_for(call, 10)  # a bound for a hang, not a waiting time
        message = caught.value.error.message
        assert caught.value.error.code is ErrorCode.INVALID and "project.yaml" in message
        assert any(w in message for w in ("keine normale Datei", "Verweis", "schreibgeschützt"))
    assert {p: b for p, b in snapshot(wf).items() if "project.yaml" not in p} == before
    if kind == "link":
        assert (tmp_path / "anderswo.yaml").read_text("utf-8") == "skills: all\n"


# --- B4: sizes checked before writing ----------------------------------------------------------


async def test_too_large_after_switching_on_writes_nothing(api: RealApi, wf: Path) -> None:
    ctx = await api.get_project_context("demo")
    off = await api.set_project_block(
        "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
    )
    filler = "x" * (256 * 1024 - len(off.content.encode()) - 10) + "\n"
    full = await api.save_project_context(
        "demo", SaveProjectContextRequest(content=off.content + filler, version=off.version)
    )
    before = snapshot(wf)
    with pytest.raises(ApiException) as caught:
        await api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=True, version=full.version)
        )
    assert "256 KB" in caught.value.error.message
    assert snapshot(wf) == before  # neither project.yaml nor CLAUDE.md changed


# --- 9a: a write-protected CLAUDE.md -----------------------------------------------------------


async def test_a_write_protected_claude_md_is_refused(api: RealApi, wf: Path) -> None:
    ctx = await api.get_project_context("demo")
    claude(wf).chmod(0o444)
    for call in (
        api.save_project_context(
            "demo", SaveProjectContextRequest(content="x\n", version=ctx.version)
        ),
        api.set_project_block(
            "demo", KIND, SetContextBlockRequest(present=False, version=ctx.version)
        ),
    ):
        with pytest.raises(ApiException) as caught:
            await call
        assert "schreibgeschützt" in caught.value.error.message
    assert claude(wf).read_text("utf-8") == ctx.content
    assert load_project_settings(demo(wf)).context_blocks_off == []  # put back


# --- B6: lone marks of every kind, crossing blocks ---------------------------------------------


async def test_a_lone_mark_of_another_kind_makes_the_check_row_fail(api: RealApi, wf: Path) -> None:
    claude(wf).write_text(claude(wf).read_text("utf-8") + "\n" + OTHER_OPEN + "\n", "utf-8")
    project = await api.get_project("demo")
    row = next(c for c in project.checks if c.key == "claude_md")
    assert not row.ok and "Marke ohne Partner" in row.message and not project.setup_ok
    assert row.action is not None and "bearbeiten=1" in row.action.url
    with pytest.raises(ArrError):
        strip_arr_blocks(claude(wf).read_text("utf-8"))  # what runs would refuse


def test_crossing_blocks_are_refused_nested_ones_are_stripped_whole() -> None:
    crossing = f"# P\n{OPEN}\nA\n{OTHER_OPEN}\nB\n<!-- /arr:{KIND} -->\nC\n{OTHER_CLOSE}\nEnde\n"
    with pytest.raises(ArrError) as caught:
        remove_block(crossing, KIND)
    assert "überschneidet sich" in caught.value.message and caught.value.message.startswith(
        "Zeile 2:"
    )
    assert strip_arr_blocks(crossing) == "# P\n\nEnde\n"  # never a lone mark, never user text cut
    nested = f"# P\n{OPEN}\nA\n{OTHER_OPEN}\nB\n{OTHER_CLOSE}\nC\n<!-- /arr:{KIND} -->\nEnde\n"
    assert strip_arr_blocks(nested) == "# P\n\nEnde\n"
    outer = f"# P\n{OTHER_OPEN}\nvor\n{BLOCKS[KIND].text}\nnach\n{OTHER_CLOSE}\nEnde\n"
    assert strip_arr_blocks(outer) == "# P\n\nEnde\n"
    assert OTHER_OPEN in remove_block(outer, KIND) and OTHER_CLOSE in remove_block(outer, KIND)


# --- B5: the scan is linear ---------------------------------------------------------------------


def test_the_scan_grows_linearly_with_many_lone_marks() -> None:
    def measure(n: int) -> float:
        text = "Zeile\n" * 10 + "".join(f"<!-- /arr:k{i % 7} -->\nText\n" for i in range(n))
        start = time.perf_counter()
        issues = context_issues(text)
        took = time.perf_counter() - start
        assert len(issues) == n
        return took

    measure(500)  # warm up
    small, large = min(measure(2_000) for _ in range(3)), min(measure(16_000) for _ in range(3))
    assert large < small * 30, (small, large)  # 8× input: linear ≈ 8×, quadratic ≈ 64×


async def test_a_huge_claude_md_is_not_scanned_by_the_check_row(api: RealApi, wf: Path) -> None:
    claude(wf).write_text("x" * (300 * 1024), "utf-8")
    project = await api.get_project("demo")
    row = next(c for c in project.checks if c.key == "claude_md")
    assert not row.ok and "größer als 256 KB" in (row.detail or "")


# --- B7: never write out of the project through a link -----------------------------------------


async def test_repair_writes_through_a_claude_md_link_inside_the_project(
    wf: Path, api: RealApi
) -> None:
    agents = demo(wf) / "AGENTS.md"
    agents.write_text("# Für alle Agenten\n\nWissen.\n", "utf-8")
    claude(wf).unlink()
    os.symlink("AGENTS.md", claude(wf))  # the common set-up CLAUDE.md -> AGENTS.md
    row = next(c for c in (await api.get_project("demo")).checks if c.key == "claude_md")
    assert not row.ok and "ohne arr-Block" in row.message  # read through the link
    await api.setup_project("demo")
    assert claude(wf).is_symlink() and OPEN in agents.read_text("utf-8")
    assert agents.read_text("utf-8").startswith("# Für alle Agenten\n\nWissen.\n")
    row = next(c for c in (await api.get_project("demo")).checks if c.key == "claude_md")
    assert row.ok


@pytest.mark.parametrize("where", ["outside", "nowhere"])
async def test_repair_skips_a_claude_md_link_out_and_repairs_the_rest(
    wf: Path, tmp_path: Path, api: RealApi, where: str
) -> None:
    target = tmp_path / "fremd.md"
    if where == "outside":
        target.write_text("# Fremd\n", "utf-8")
    claude(wf).unlink()
    os.symlink(target, claude(wf))
    (demo(wf) / ".mcp.json").unlink()
    import shutil

    shutil.rmtree(demo(wf) / ".claude")
    result = await api.setup_project("demo")
    assert "Verweis aus dem Projektordner hinaus oder ins Leere" in result.message
    assert (demo(wf) / ".mcp.json").is_file() and (
        demo(wf) / ".claude" / "skills" / "arr"
    ).is_symlink()
    if where == "outside":
        assert target.read_text("utf-8") == "# Fremd\n"
    else:
        assert not target.exists()
    row = next(c for c in result.project.checks if c.key == "claude_md")
    assert not row.ok and "Verweis aus dem Projektordner hinaus" in (row.detail or "")
    assert row.action is None  # „Reparieren“ would not help


async def test_repair_skips_an_mcp_json_link_out(wf: Path, tmp_path: Path, api: RealApi) -> None:
    outside = tmp_path / "fremd.json"
    outside.write_text('{"mcpServers": {}}\n', "utf-8")
    (demo(wf) / ".mcp.json").unlink()
    os.symlink(outside, demo(wf) / ".mcp.json")
    result = await api.setup_project("demo")
    assert ".mcp.json ist ein Verweis" in result.message
    assert outside.read_text("utf-8") == '{"mcpServers": {}}\n'


def test_two_spellings_of_one_file_share_one_lock(wf: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    os.symlink(demo(wf), alias)  # the same folder, written two ways
    for _round in range(10):
        errors: list[BaseException] = []

        def change(
            folder: Path, key: str, value: Any, errors: list[BaseException] = errors
        ) -> None:
            try:
                update_project_settings(folder, lambda d: d.__setitem__(key, value))
            except BaseException as exc:  # noqa: BLE001 - collected for the assertion
                errors.append(exc)

        threads = [
            threading.Thread(target=change, args=(demo(wf), "copy_exclude", [f"r{_round}/**"])),
            threading.Thread(target=change, args=(alias, "context_blocks_off", [KIND])),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        settings = load_project_settings(demo(wf))
        assert settings.copy_exclude == [f"r{_round}/**"] and settings.context_blocks_off == [KIND]
        update_project_settings(demo(wf), lambda d: d.pop("context_blocks_off", None))


@pytest.mark.parametrize("which", [".claude", ".claude/skills"])
async def test_skill_links_never_go_into_a_folder_outside(
    wf: Path, tmp_path: Path, api: RealApi, which: str
) -> None:
    outside = tmp_path / "anderswo"
    outside.mkdir()
    (outside / "skills").mkdir()
    import shutil

    shutil.rmtree(demo(wf) / ".claude")
    if which == ".claude":
        os.symlink(outside, demo(wf) / ".claude")
    else:
        (demo(wf) / ".claude").mkdir()
        os.symlink(outside / "skills", demo(wf) / ".claude" / "skills")
    with pytest.raises(ApiException) as caught:
        await api.set_project_skills("demo", SetProjectSkillsRequest(mode="all"))
    assert "aus dem Projektordner hinaus" in caught.value.error.message
    with pytest.raises(ApiException):
        await api.setup_project("demo")
    assert list((outside / "skills").iterdir()) == [] and sorted(
        p.name for p in outside.iterdir()
    ) == ["skills"]


async def test_a_link_that_stays_inside_the_project_is_still_allowed(
    wf: Path, api: RealApi
) -> None:
    import shutil

    shutil.rmtree(demo(wf) / ".claude")
    (demo(wf) / "intern" / "skills").mkdir(parents=True)
    (demo(wf) / ".claude").mkdir()
    os.symlink("../intern/skills", demo(wf) / ".claude" / "skills")
    await api.set_project_skills("demo", SetProjectSkillsRequest(mode="all"))
    assert (demo(wf) / "intern" / "skills" / "arr").is_symlink()


# --- B8: a folder name arr does not take -------------------------------------------------------


async def test_a_folder_name_arr_does_not_take_names_the_action(wf: Path, api: RealApi) -> None:
    (wf / "projects" / "Zahlen.theorie").mkdir()
    with pytest.raises(ApiException) as caught:
        await api.get_project_context("Zahlen.theorie")
    assert "Benenne den Ordner unter projects/ um" in caught.value.error.message


# --- B3, 9b: the real starter, with subprocess.run replaced ------------------------------------


def test_the_real_starter_uses_a_list_no_shell_a_time_limit_and_no_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, dict[str, Any]]] = []

    def record(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(projects_module.subprocess, "run", record)
    real_start(["/usr/bin/open", "-R", "/x/y"])
    ((args, kwargs),) = seen
    assert args == ["/usr/bin/open", "-R", "/x/y"] and isinstance(args, list)
    assert not kwargs.get("shell") and kwargs["check"] is True
    assert kwargs["timeout"] == projects_module.OPEN_TIMEOUT_S
    for stream in ("stdin", "stdout", "stderr"):
        assert kwargs[stream] == subprocess.DEVNULL
    assert kwargs["env"] == {"PATH": "/usr/bin:/bin"}


async def test_finder_only_shows_the_folder_never_starts_a_bundle(
    wf: Path, tmp_path: Path, api: RealApi
) -> None:
    bundle = tmp_path / "Rechner.app"
    (bundle / "Contents").mkdir(parents=True)
    os.symlink(bundle, wf / "projects" / "paket")
    calls: list[list[str]] = []
    api.projects.opener = FolderOpener(lambda argv: calls.append(list(argv)), platform="darwin")
    await api.open_project_folder("paket")
    assert calls == [["/usr/bin/open", "-R", str((wf / "projects" / "paket").absolute())]]
