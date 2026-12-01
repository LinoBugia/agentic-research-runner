"""Project prototype, API side: CLAUDE.md blocks, skills per project, „In VS Code öffnen“.

All on `MockApi` or pure text functions; `RealApi` only to see that it refuses the new methods.
No model, no run.
"""

import asyncio
import contextlib
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from service_kit import make_workfolder

from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ApiException,
    ErrorCode,
    SaveProjectContextRequest,
    SetContextBlockRequest,
    SetProjectSkillsRequest,
)
from arr.service.mock_api import Dataset, MockApi
from arr.service.mock_projects import (
    BLOCKS,
    context_issues,
    has_block,
    insert_block,
    remove_block,
)
from arr.service.real_api import RealApi
from arr.workfolder import USER_AGENT_BLOCK

KIND = USER_AGENT_BLOCK
OPEN, CLOSE = f"<!-- arr:{KIND} -->", f"<!-- /arr:{KIND} -->"
BLOCK = BLOCKS[KIND].text


def names(api: MockApi) -> list[str]:
    return [p.name for p in api.state.projects]


# --- A3: switching a block leaves the rest of the text as it is ------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "# Projekt\n\nWissen.\n",
        "# Projekt\n\nWissen ohne Zeilenende",
        "",
        "  \n",
        "# Projekt\n\n\n\nviele Leerzeilen\n\n\n",
        "Zeile mit Leerzeichen am Ende   \n- Liste\n",
    ],
)
def test_insert_then_remove_gives_the_text_back(text: str) -> None:
    inserted = insert_block(text, KIND)
    assert has_block(inserted, KIND) and inserted.count(OPEN) == 1
    assert inserted.endswith(CLOSE + "\n")  # at the end
    if text.strip():
        assert inserted.startswith(text.rstrip("\n"))  # the text before is unchanged
    back = remove_block(inserted, KIND)
    # the same text up to blank lines at the seam (here: the end of the text)
    assert back == (text.rstrip("\n") + "\n" if text.strip() else "")
    assert insert_block(back, KIND) == inserted


def test_removing_a_block_in_the_middle_keeps_both_sides_char_by_char() -> None:
    head = "# Projekt: Ramsey\n\n## Ziel\nR(4,5) = 25, Lemma 2 in *tex/haupt.tex*.  \n"
    tail = "## Eigene Notizen\n- $n \\ge 3$ und <b>kein HTML</b>\n\n- Ende ohne Zeilenende"
    text = f"{head}\n{BLOCK}\n\n{tail}"
    out = remove_block(text, KIND)
    assert out == head.rstrip("\n") + "\n\n" + tail
    # inserting puts it at the end; taking it out again gives the same text
    again = insert_block(out, KIND)
    assert again.startswith(out) and again.endswith(CLOSE + "\n")
    assert remove_block(again, KIND) == out + "\n"


def test_a_text_that_has_the_block_stays_the_same_and_without_block_remove_is_a_no_op() -> None:
    text = f"# P\n\n{BLOCK}\n\nNach dem Block.\n"
    assert insert_block(text, KIND) == text
    assert remove_block("# P\nnichts\n", KIND) == "# P\nnichts\n"


def test_two_blocks_of_one_kind_both_go_and_the_rest_stays() -> None:
    text = f"# T\n{BLOCK}\nMitte\n\n{BLOCK}\nEnde ohne Zeilenende"
    out = remove_block(text, KIND)
    assert not has_block(out, KIND) and OPEN not in out and CLOSE not in out
    assert out == "# T\n\nMitte\n\nEnde ohne Zeilenende"
    assert insert_block(out, KIND).count(OPEN) == 1


async def test_two_blocks_in_the_mock_are_both_taken_out() -> None:
    api = MockApi()
    first = names(api)[0]
    ctx = await api.get_project_context(first)
    doubled = await api.save_project_context(
        first,
        SaveProjectContextRequest(content=ctx.content + "\n" + BLOCK + "\n", version=ctx.version),
    )
    assert doubled.blocks[0].present
    off = await api.set_project_block(
        first, KIND, SetContextBlockRequest(present=False, version=doubled.version)
    )
    assert not off.blocks[0].present and OPEN not in off.content


def test_a_lone_mark_is_reported_with_its_line() -> None:
    opened = "# P\n\nText\n" + OPEN + "\n## Arbeiten mit arr\n"
    issues = context_issues(opened)
    assert [(i.kind, i.line) for i in issues] == [(KIND, 4)]
    assert "fehlt" in issues[0].message and CLOSE in issues[0].message
    closed = "# P\n" + CLOSE + "\n"
    assert [i.line for i in context_issues(closed)] == [2]
    assert "ohne öffnendes" in context_issues(closed)[0].message
    assert not has_block(opened, KIND) and context_issues(f"# P\n{BLOCK}\n") == []


# --- sample data: states by position, in every data set ---------------------------------------


@pytest.mark.parametrize("dataset", list(Dataset))
async def test_every_data_set_has_the_three_states_by_position(dataset: Dataset) -> None:
    api = MockApi(dataset)
    first, second, third = names(api)[:3]
    one = await api.get_project_context(first)
    assert one.blocks[0].present and not one.issues
    assert (await api.get_project_skills(first)).mode == "all"
    two = await api.get_project_context(second)
    assert not two.blocks[0].present and not two.issues
    assert (await api.get_project_skills(second)).mode == "list"
    three = await api.get_project_context(third)
    assert three.issues and three.issues[0].line >= 1
    checks = {p.name: {c.key: c for c in p.checks} for p in await api.list_projects()}
    assert checks[first]["claude_md"].message == "CLAUDE.md mit arr-Block"
    assert checks[second]["claude_md"].ok
    assert checks[second]["claude_md"].message == "CLAUDE.md ohne arr-Block (bewusst aus)"
    lone = checks[third]["claude_md"]
    assert not lone.ok and f"Zeile {three.issues[0].line}" in lone.message
    assert lone.action is not None and "bearbeiten=1" in lone.action.url


async def test_switching_the_data_set_resets_the_prototype() -> None:
    api = MockApi()
    first = names(api)[0]
    ctx = await api.get_project_context(first)
    await api.set_project_block(
        first, KIND, SetContextBlockRequest(present=False, version=ctx.version)
    )
    assert not (await api.get_project_context(first)).blocks[0].present
    api.switch_dataset(Dataset.SCENARIO)
    assert (await api.get_project_context(first)).blocks[0].present


# --- A4: „bewusst aus“, „Reparieren“ does not bring the block back -----------------------------


async def test_block_off_on_purpose_stays_set_up_and_repair_keeps_it_off() -> None:
    api = MockApi()
    first = names(api)[0]
    ctx = await api.get_project_context(first)
    off = await api.set_project_block(
        first, KIND, SetContextBlockRequest(present=False, version=ctx.version)
    )
    assert not off.blocks[0].present and OPEN not in off.content
    assert off.content.rstrip("\n") == ctx.content[: ctx.content.index(OPEN)].rstrip("\n")
    project = await api.get_project(first)
    check = next(c for c in project.checks if c.key == "claude_md")
    assert check.ok and "bewusst aus" in check.message and project.setup_ok
    await api.setup_project(first)
    assert not (await api.get_project_context(first)).blocks[0].present
    on = await api.set_project_block(
        first, KIND, SetContextBlockRequest(present=True, version=off.version)
    )
    assert on.content == ctx.content  # the sample had the block at the end


@pytest.mark.parametrize("dataset", list(Dataset))
async def test_repair_refuses_a_lone_mark_and_reports_what_get_project_says(
    dataset: Dataset,
) -> None:
    api = MockApi(dataset)
    first, second, third = names(api)[:3]
    ctx = await api.get_project_context(third)
    with pytest.raises(ApiException) as caught:
        await api.setup_project(third)
    assert caught.value.error.code is ErrorCode.INVALID
    assert caught.value.error.message == ctx.issues[0].message
    assert not (await api.get_project(third)).setup_ok  # nothing claimed, nothing changed
    for name in (first, second):
        result = await api.setup_project(name)
        assert result.project == await api.get_project(name)
        assert result.project.setup_ok
        assert not (await api.get_project_context(second)).blocks[0].present  # stays off


async def test_a_lone_mark_blocks_switching_but_not_saving() -> None:
    api = MockApi()
    third = names(api)[2]
    ctx = await api.get_project_context(third)
    with pytest.raises(ApiException) as caught:
        await api.set_project_block(
            third, KIND, SetContextBlockRequest(present=True, version=ctx.version)
        )
    assert caught.value.error.code is ErrorCode.INVALID
    assert f"Zeile {ctx.issues[0].line}" in caught.value.error.message
    saved = await api.save_project_context(
        third, SaveProjectContextRequest(content=ctx.content + "Notiz\n", version=ctx.version)
    )
    assert saved.issues and saved.content.endswith("Notiz\n")  # saved anyway
    fixed = await api.save_project_context(
        third,
        SaveProjectContextRequest(content=saved.content + CLOSE + "\n", version=saved.version),
    )
    assert not fixed.issues and fixed.blocks[0].present
    assert (await api.get_project(third)).setup_ok


async def test_saving_with_an_old_version_is_a_conflict_and_changes_nothing() -> None:
    api = MockApi()
    first = names(api)[0]
    ctx = await api.get_project_context(first)
    await api.save_project_context(
        first, SaveProjectContextRequest(content="anders\n", version=ctx.version)
    )
    for call in (
        api.save_project_context(
            first, SaveProjectContextRequest(content="mein Text\n", version=ctx.version)
        ),
        api.set_project_block(
            first, KIND, SetContextBlockRequest(present=True, version=ctx.version)
        ),
    ):
        with pytest.raises(ApiException) as caught:
            await call
        assert caught.value.error.code is ErrorCode.CONFLICT
        assert "außerhalb geändert" in caught.value.error.message
    assert (await api.get_project_context(first)).content == "anders\n"
    with pytest.raises(ApiException) as too_big:
        current = await api.get_project_context(first)
        await api.save_project_context(
            first, SaveProjectContextRequest(content="x" * 300_000, version=current.version)
        )
    assert too_big.value.error.code is ErrorCode.INVALID
    with pytest.raises(ApiException) as unknown:
        await api.set_project_block(
            first, "mcp", SetContextBlockRequest(present=True, version=current.version)
        )
    assert unknown.value.error.code is ErrorCode.INVALID


# --- A5: skills for Claude Code ----------------------------------------------------------------


async def test_only_skills_for_claude_code_and_arr_is_required() -> None:
    api = MockApi()
    first, second = names(api)[:2]
    every = await api.get_project_skills(first)
    offered = [s.name for s in every.skills]
    assert offered[0] == "arr" and "sympy-check" not in offered and every.hidden == ["sympy-check"]
    assert all(s.active and s.locked for s in every.skills)
    arr = every.skills[0]
    assert arr.reason is not None and "Pflicht" in arr.reason
    chosen = await api.get_project_skills(second)
    assert {s.name for s in chosen.skills if s.active} == {"arr", "exploration", "latex-writeup"}
    assert [s.name for s in chosen.skills if s.locked] == ["arr"]
    without_arr = await api.set_project_skills(
        second, SetProjectSkillsRequest(mode="list", skills=["proof-review"])
    )
    assert {s.name for s in without_arr.skills if s.active} == {"arr", "proof-review"}
    for bad in (["sympy-check"], ["gibt-es-nicht"]):
        with pytest.raises(ApiException) as caught:
            await api.set_project_skills(second, SetProjectSkillsRequest(mode="list", skills=bad))
        assert caught.value.error.code is ErrorCode.INVALID
    back = await api.set_project_skills(second, SetProjectSkillsRequest(mode="all"))
    assert back.mode == "all" and all(s.active and s.locked for s in back.skills)


async def test_open_in_vscode_only_says_what_it_would_do() -> None:
    api = MockApi()
    first = names(api)[0]
    result = await api.open_project_in_vscode(first)
    project = await api.get_project(first)
    assert not result.opened and result.path == project.path
    assert result.message == f"In VS Code öffnen kommt mit der fertigen App. Pfad: {project.path}"
    with pytest.raises(ApiException) as caught:
        await api.open_project_in_vscode("gibt-es-nicht")
    assert caught.value.error.code is ErrorCode.NOT_FOUND


# --- A6: nothing is written to disk, no program is started --------------------------------------

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.posix_spawn", "os.spawn", "os.exec")
_DISK_EVENTS = (
    "os.mkdir",
    "os.rename",
    "os.remove",
    "os.rmdir",
    "os.symlink",
    "os.link",
    "os.chmod",
    "os.truncate",
    "os.utime",
    "shutil.copyfile",
    "shutil.rmtree",
)
_recording: list[list[tuple[str, tuple[object, ...]]]] = []


def _audit(event: str, args: tuple[object, ...]) -> None:
    if not _recording:
        return
    if event == "open":
        mode, flags = args[1], args[2]
        writes = (isinstance(mode, str) and any(m in mode for m in "wax+")) or (
            isinstance(flags, int) and flags & _WRITE_FLAGS
        )
        if writes:
            _recording[-1].append((event, args))
    elif event.startswith(_PROCESS_EVENTS) or event in _DISK_EVENTS or event == "os.fork":
        _recording[-1].append((event, args))


_hooked = False


@contextmanager
def disk_and_processes() -> Iterator[list[tuple[str, tuple[object, ...]]]]:
    """Record every write to the disk and every program start while inside."""
    global _hooked
    if not _hooked:
        sys.addaudithook(_audit)  # cannot be removed; it records only while inside
        _hooked = True
    seen: list[tuple[str, tuple[object, ...]]] = []
    _recording.append(seen)
    try:
        yield seen
    finally:
        _recording.pop()


async def _every_new_call(api: MockApi) -> None:
    for name in names(api)[:3]:
        ctx = await api.get_project_context(name)
        if not ctx.issues:
            off = await api.set_project_block(
                name,
                KIND,
                SetContextBlockRequest(present=not ctx.blocks[0].present, version=ctx.version),
            )
            ctx = await api.set_project_block(
                name,
                KIND,
                SetContextBlockRequest(present=ctx.blocks[0].present, version=off.version),
            )
        await api.save_project_context(
            name, SaveProjectContextRequest(content=ctx.content + "x\n", version=ctx.version)
        )
        await api.get_project_skills(name)
        await api.set_project_skills(name, SetProjectSkillsRequest(mode="list", skills=["arr"]))
        await api.set_project_skills(name, SetProjectSkillsRequest(mode="all"))
        await api.open_project_in_vscode(name)
        with contextlib.suppress(ApiException):  # refused for a lone mark
            await api.setup_project(name)


async def test_the_prototype_writes_nothing_and_starts_nothing(tmp_path: Path) -> None:
    api = MockApi()
    await _every_new_call(MockApi())  # warm up: imports and caches before recording
    with disk_and_processes() as seen:
        await _every_new_call(api)
    assert seen == [], seen
    # the recorder itself works: it sees a write below tmp_path and a program start
    with disk_and_processes() as probe:
        (tmp_path / "probe.txt").write_text("x")
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
        await proc.wait()
    assert any(e == "open" for e, _ in probe) and any(e == "subprocess.Popen" for e, _ in probe)


# --- A7: the service refuses the new methods with one sentence ---------------------------------


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    return make_workfolder(tmp_path)


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """Size and modification time of every file below `root` (order-free)."""
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


async def test_the_real_service_answers_not_allowed(wf: Path) -> None:
    api = RealApi(wf, base_url="http://test")
    assert isinstance(api, ApiClient)
    before = snapshot(wf)
    calls = [
        api.get_project_context("demo"),
        api.save_project_context("demo", SaveProjectContextRequest(content="x", version="v")),
        api.set_project_block("demo", KIND, SetContextBlockRequest(present=False, version="v")),
        api.get_project_skills("demo"),
        api.set_project_skills("demo", SetProjectSkillsRequest(mode="all")),
        api.open_project_in_vscode("demo"),
    ]
    with disk_and_processes() as seen:
        for call in calls:
            with pytest.raises(ApiException) as caught:
                await call
            assert caught.value.error.code is ErrorCode.NOT_ALLOWED
            assert "nächsten Schritt" in caught.value.error.message
    assert seen == []
    assert snapshot(wf) == before  # nothing in the workfolder changed
