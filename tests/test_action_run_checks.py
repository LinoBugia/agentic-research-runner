"""W4c-04.1: the checks of an action start the review asked for.

Names and sizes of the action block and no start outside the GUI (Review B1); the size of the
assignment in the plan (B2); sources without a secret scan or with a finding (B4); unreadable
entries and too long paths in the plan (B8, B9); the project's `CLAUDE.md` and sealed
submissions (B6 b, B12); one test per protecting layer of the copy (B10). No model, no login.
"""

import errno
import json
import os
import stat
import threading
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api
from pydantic import ValidationError
from test_action_run import ACTION, HAND_IN, action_workfolder, request, run_done, scanned

from arr.errors import ArrError, ConfigError
from arr.models import ActionRun, ActionSource, RunStatus
from arr.runs import action_start
from arr.runs.action_start import InputError, copy_inputs, project_tree, scan_inputs
from arr.service.api_models import ActionInput, ApiException, InputKind, StartFolder

SECRET = "sk-ant-TESTWERT-0123456789"


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return action_workfolder(tmp_path, arr_home, monkeypatch)


def project(wf: Path) -> Path:
    return wf / "projects" / "demo"


def scan(wf: Path, *items: ActionSource, excluded: Any = None) -> tuple[list[Any], dict]:
    return scan_inputs(wf, "demo", project(wf), list(items), excluded)


def folder(path: str = "daten") -> ActionSource:
    return ActionSource(kind="folder", path=path)


def outside_secret(tmp_path: Path) -> Path:
    secret = tmp_path / "geheim"
    secret.mkdir(exist_ok=True)
    (secret / "token.txt").write_text("GEHEIM-123", "utf-8")
    return secret


def no_secret(folder_: Path) -> None:
    for root, _dirs, files in os.walk(folder_):
        for name in files:
            assert "GEHEIM" not in Path(root, name).read_text("utf-8", errors="replace")


# --- point 1: the action block -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["../../../ausserhalb", "a/b", "/tmp/abs-ziel", "", "a" * 100])
def test_an_action_name_is_checked_by_the_model(name: str) -> None:
    with pytest.raises(ValidationError):
        ActionRun.model_validate({"name": name, "file": "x"})


def test_sizes_of_the_action_block_are_bounded() -> None:
    with pytest.raises(ValidationError):
        ActionRun.model_validate({"name": "a", "file": "x" * (256 * 1024 + 1)})
    with pytest.raises(ValidationError):
        ActionRun.model_validate({"name": "a", "file": "x", "addition": "x" * 20_001})
    many = [{"kind": "file", "path": f"f{n}"} for n in range(21)]
    with pytest.raises(ValidationError):
        ActionRun.model_validate({"name": "a", "file": "x", "inputs": many})
    with pytest.raises(ValidationError):
        ActionSource.model_validate({"kind": "run", "run_id": "x" * 200})


def test_the_copy_of_the_action_never_takes_an_unchecked_name(wf: Path) -> None:
    from arr.runs.prepare import _action_snapshot

    run_dir = wf / "runs" / "20261201-1200_demo_x_abcd"
    run_dir.mkdir(parents=True)
    for name in ("../../../ausserhalb", str(wf / "abs-ziel")):
        bad = ActionRun.model_construct(
            name=name, file="INHALT", addition="", inputs=[], project_knowledge=False
        )
        with pytest.raises(ArrError):
            _action_snapshot(wf, run_dir, None, bad, None, project(wf), None)  # type: ignore[arg-type]
    assert not (wf / "ausserhalb.md").exists() and not (wf / "abs-ziel.md").exists()
    assert not (run_dir / "action").exists()


def test_arr_run_with_an_action_block_is_refused(wf: Path) -> None:
    from typer.testing import CliRunner

    from arr.cli import app
    from arr.runs.launch import ACTION_ONLY_IN_GUI, plan_launch

    run_yaml = wf / "run.yaml"
    run_yaml.write_text(
        "project: demo\ntask: x\naction:\n  name: pruefen\n  file: x\n"
        "  inputs: [{kind: file, path: notes.md}]\n",
        "utf-8",
    )
    with pytest.raises(ConfigError) as error:
        plan_launch(run_yaml, workfolder=wf)
    assert error.value.issues[0].message == ACTION_ONLY_IN_GUI
    result = CliRunner().invoke(app, ["run", str(run_yaml), "--workfolder", str(wf)])
    assert result.exit_code != 0 and ACTION_ONLY_IN_GUI in result.output
    assert not (wf / "runs").exists() or not list((wf / "runs").iterdir())


async def test_the_form_of_neuer_run_cannot_carry_an_action(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    result = await api.resolve_run(
        {"project": "demo", "task_md": "x", "action": {"name": "pruefen", "file": "x"}}
    )
    assert [e.path for e in result.errors] == ["action"]
    await api.close()


# --- point 3: the size of the assignment ---------------------------------------------------------


def big_action(wf: Path, kb: int) -> None:
    text = ACTION.replace("Prüfe den Beweis", "Prüfe den Beweis " + "x" * (kb * 1024))
    (wf / "actions" / "pruefen.md").write_text(text, "utf-8")


async def test_an_assignment_over_the_limit_is_refused_by_the_plan(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    big_action(wf, 70)
    preview = await api.preview_action_start(request())
    assert [i.path for i in preview.issues] == ["action"] and "64 KB" in preview.issues[0].message
    with pytest.raises(ApiException):
        await api.start_action_run(request())
    big_action(wf, 50)
    preview = await api.preview_action_start(request(addition="y" * 19_000))
    assert [i.path for i in preview.issues] == ["addition"]
    big_action(wf, 62)  # just below: starts and runs
    assert (await api.preview_action_start(request())).ok
    run_dir = await run_done(api, request(), wf)
    assert (run_dir / "task.md").stat().st_size <= 64 * 1024
    await api.close()


# --- point 4: the secret scan of a source --------------------------------------------------------


async def source_run(api: Any, wf: Path) -> Path:
    started = await api.start_action_run(request())
    await scanned(api, started.run_id, wf)
    return wf / "runs" / started.run_id


def settled(skipped: list[str]) -> list[str]:
    """`skipped` of a second scan without what the run's own clean-up may remove meanwhile
    (`retired/`, emptied after the first scan by `clean_up_after_scan`)."""
    return [s for s in skipped if s != "retired" and not s.startswith("retired/")]


def add_scan(run_dir: Path, *findings: dict[str, Any]) -> None:
    """A scan entry as arr writes it (`record_scan`), never by hand."""
    from arr.runs.secret_scan import Finding, ScanReport, record_scan

    record_scan(run_dir, ScanReport(files=1, findings=[Finding(**f) for f in findings]))


async def test_a_finding_locks_the_parts_that_would_copy_it(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    transcript = source / "agents" / "solver" / "transcript.md"
    transcript.write_text(transcript.read_text("utf-8") + f"\nKEY={SECRET}\n", "utf-8")
    add_scan(source, {"file": "agents/solver/transcript.md", "line": 3, "kind": "anthropic"})
    run_id = source.name
    [part] = await api.list_input_sources("demo", InputKind.TRANSCRIPT, run_id)
    assert not part.selectable and "agents/solver/transcript.md, Zeile 3" in str(part.reason)
    assert "anthropic" in str(part.reason)
    [sub] = await api.list_input_sources("demo", InputKind.SUBMISSION, run_id)
    assert sub.selectable
    [whole] = await api.list_input_sources("demo", InputKind.RUN, run_id)
    assert whole.selectable  # without transcripts it copies none of them
    answers = []
    for item in (
        ActionInput(kind=InputKind.TRANSCRIPT, run_id=run_id, part="solver"),
        ActionInput(kind=InputKind.RUN, run_id=run_id, with_transcripts=True),
    ):
        preview = await api.preview_action_start(request(inputs=[item]))
        assert [i.path for i in preview.issues] == ["inputs[0]"]
        answers.append(preview.model_dump_json())
    ok = await api.preview_action_start(
        request(inputs=[ActionInput(kind=InputKind.SUBMISSION, run_id=run_id, part=sub.part)])
    )
    assert ok.ok
    for answer in [*answers, part.model_dump_json()]:
        assert SECRET not in answer
    await api.close()


async def test_a_finding_in_a_working_folder_locks_nothing(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    add_scan(source, {"file": "agents/solver/work/notes.md", "line": 1, "kind": "openai"})
    for kind in (InputKind.TRANSCRIPT, InputKind.SUBMISSION, InputKind.RUN):
        assert all(p.selectable for p in await api.list_input_sources("demo", kind, source.name))
    await api.close()


async def test_a_run_without_a_scan_is_no_source(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    log = source / "orchestrator.jsonl"
    lines = [x for x in log.read_text("utf-8").splitlines() if '"secret_scan"' not in x]
    log.write_text("\n".join(lines) + "\n", "utf-8")
    parts = await api.list_input_sources("demo", InputKind.SUBMISSION, source.name)
    assert parts and not any(p.selectable for p in parts)
    assert f"arr runs scan {source.name}" in str(parts[0].reason)
    preview = await api.preview_action_start(
        request(inputs=[ActionInput(kind=InputKind.RUN, run_id=source.name)])
    )
    assert "arr runs scan" in preview.issues[0].message
    await api.close()


# --- point 5: unreadable entries, long paths -----------------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
async def test_an_unreadable_file_or_folder_is_named_in_the_plan(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    data = project(wf) / "daten"
    (data / "zu").mkdir(parents=True)
    (data / "offen.txt").write_text("ok", "utf-8")
    secret = project(wf) / "geheim.txt"
    secret.write_text("x", "utf-8")
    os.chmod(secret, 0)
    os.chmod(data / "zu", 0)
    try:
        req = request(inputs=[ActionInput(kind=InputKind.FILE, path="geheim.txt")])
        preview = await api.preview_action_start(req)
        assert [i.path for i in preview.issues] == ["inputs[0]"]
        assert "nicht lesbar" in preview.issues[0].message
        with pytest.raises(ApiException) as error:
            await api.start_action_run(req)
        assert error.value.error.issues == preview.issues
        preview = await api.preview_action_start(
            request(inputs=[ActionInput(kind=InputKind.FOLDER, path="daten")])
        )
        assert preview.inputs[0].skipped == ["daten/zu (nicht lesbar)"]
    finally:
        os.chmod(secret, 0o644)
        os.chmod(data / "zu", 0o755)
    await api.close()


def test_too_long_paths_are_refused_by_the_plan(wf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deep = project(wf) / "daten" / ("n" * 120) / ("m" * 120)
    deep.mkdir(parents=True)
    (deep / "datei.txt").write_text("x", "utf-8")
    monkeypatch.setattr(action_start, "PATH_MAX", len(str(wf).encode()) + 400)
    _records, problems = scan(wf, folder())
    assert "zu langen Pfad" in problems[0]


def test_no_raw_os_error_reaches_the_start(wf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> None:
        raise OSError(errno.ENAMETOOLONG, "File name too long")

    monkeypatch.setattr(action_start, "_copy_all", broken)
    with pytest.raises(InputError) as error:
        copy_inputs(wf, "demo", project(wf), [], None, wf / "ziel")
    assert "nicht kopieren" in error.value.message


# --- point 6: CLAUDE.md, sealed submissions -------------------------------------------------------


async def test_the_projects_claude_md_is_no_input(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    entries = {e.path: e for e in await api.list_input_sources("demo", InputKind.FILE)}
    assert not entries["CLAUDE.md"].selectable
    assert "Projektwissen" in str(entries["CLAUDE.md"].reason)
    for path in ("CLAUDE.md", "claude.md"):
        preview = await api.preview_action_start(
            request(inputs=[ActionInput(kind=InputKind.FILE, path=path)])
        )
        assert "Projektwissen" in preview.issues[0].message
    await api.close()


async def test_sealed_submissions_reach_no_new_agent(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    file = source / "output" / "submissions.json"
    data = json.loads(file.read_text("utf-8"))
    data["submissions"][0]["sealed"] = True
    file.write_text(json.dumps(data), "utf-8")
    assert await api.list_input_sources("demo", InputKind.SUBMISSION, source.name) == []
    [whole] = await api.list_input_sources("demo", InputKind.RUN, source.name)
    assert not whole.selectable and "versiegelte" in str(whole.reason)
    [phase] = await api.list_input_sources("demo", InputKind.PHASE, source.name)
    preview = await api.preview_action_start(
        request(inputs=[ActionInput(kind=InputKind.PHASE, run_id=source.name, part=phase.part)])
    )
    assert preview.ok and "abgaben" not in " ".join(preview.inputs[0].skipped)
    started = await api.start_action_run(
        request(inputs=[ActionInput(kind=InputKind.PHASE, run_id=source.name, part=phase.part)])
    )
    await scanned(api, started.run_id, wf)
    copy = wf / "runs" / started.run_id / "inputs"
    assert not any("abgaben" in str(p) for p in copy.rglob("*"))
    await api.close()


# --- point 7: one test per layer (Review B10) ----------------------------------------------------


def test_files_are_opened_without_links_and_without_blocking(
    wf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = project(wf) / "daten"
    data.mkdir()
    (data / "a.txt").write_text("a", "utf-8")
    seen: list[int] = []
    real_open = os.open

    def spy(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if path == "a.txt":
            seen.append(flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(action_start.os, "open", spy)
    copy_inputs(wf, "demo", project(wf), [folder()], None, wf / "ziel")
    assert seen and all(f & os.O_NOFOLLOW and f & os.O_NONBLOCK for f in seen)


def stale(info: os.stat_result, **changes: int) -> os.stat_result:
    values = list(info)
    for key, index in (("st_ino", 1), ("st_size", 6)):
        if key in changes:
            values[index] = changes[key]
    return os.stat_result(values)


@pytest.mark.parametrize("what", ["datei", "ordner", "fifo"])
def test_an_entry_that_is_not_what_arr_looked_at_is_skipped(
    wf: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """Type and inode are checked after opening: a stale look (another inode, or a FIFO where
    a file was) is skipped, never copied."""
    data = project(wf) / "daten"
    data.mkdir()
    (data / "a.txt").write_text("a", "utf-8")
    (data / "b").mkdir()
    (data / "b" / "c.txt").write_text("c", "utf-8")
    os.mkfifo(data / "rohr")
    real = action_start._lstat
    other = os.stat(project(wf) / "notes.md")

    def look(dir_fd: int, name: str) -> os.stat_result | None:
        info = real(dir_fd, name)
        if what == "datei" and name == "a.txt" and info is not None:
            return stale(info, st_ino=other.st_ino)
        if what == "ordner" and name == "b" and info is not None:
            return os.stat_result([stat.S_IFDIR | 0o755, *list(other)[1:]])
        if what == "fifo" and name == "rohr":
            return os.stat_result([stat.S_IFREG | 0o644, *list(real(dir_fd, name))[1:]])
        return info

    monkeypatch.setattr(action_start, "_lstat", look)
    records = copy_inputs(wf, "demo", project(wf), [folder()], None, wf / "ziel")
    copied = {str(p.relative_to(wf / "ziel")) for p in (wf / "ziel").rglob("*") if p.is_file()}
    gone = {"datei": "a.txt", "ordner": "b/c.txt", "fifo": "rohr"}[what]
    assert not any(c.endswith(gone) for c in copied)
    assert any("verändert" in s for s in records[0].skipped)


def test_the_total_size_of_all_inputs_is_limited(wf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project(wf) / "a").mkdir()
    (project(wf) / "b").mkdir()
    (project(wf) / "a" / "x.bin").write_bytes(b"x" * 600)
    (project(wf) / "b" / "y.bin").write_bytes(b"y" * 600)
    monkeypatch.setattr(action_start, "MAX_TOTAL_BYTES", 1000)
    _records, problems = scan(wf, folder("a"), folder("b"))
    assert 0 not in problems and "zusammen größer" in problems[1]


def test_a_file_that_grows_while_copying_ends_the_copy(
    wf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = project(wf) / "daten"
    data.mkdir()
    (data / "wachsend.bin").write_bytes(b"z" * 100)
    real = action_start._lstat

    def small(dir_fd: int, name: str) -> os.stat_result | None:
        info = real(dir_fd, name)
        return stale(info, st_size=10) if name == "wachsend.bin" and info else info

    monkeypatch.setattr(action_start, "_lstat", small)
    monkeypatch.setattr(action_start, "MAX_FILE_BYTES", 50)
    with pytest.raises(InputError) as error:
        copy_inputs(wf, "demo", project(wf), [folder()], None, wf / "ziel")
    assert "gewachsen" in error.value.message


def test_dots_in_a_project_path_are_refused_as_such(wf: Path) -> None:
    other = wf / "projects" / "andere"
    other.mkdir()
    (other / "notes.md").write_text("fremd", "utf-8")
    _records, problems = scan(wf, ActionSource(kind="file", path="../andere/notes.md"))
    assert "ohne „..“" in problems[0]


@pytest.mark.parametrize("entry", ["datei", "ordner", "link"])
async def test_an_entry_inputs_in_the_project_copy_is_refused(wf: Path, entry: str) -> None:
    target = project(wf) / "inputs"
    if entry == "datei":
        target.write_text("x", "utf-8")
    elif entry == "ordner":
        target.mkdir()
    else:
        target.symlink_to(project(wf) / "notes.md")
    api = make_api(wf, {"solver": HAND_IN})
    chosen = [ActionInput(kind=InputKind.FILE, path="check.py")]
    preview = await api.preview_action_start(
        request(start_folder=StartFolder.PROJECT, inputs=chosen)
    )
    assert [i.path for i in preview.issues] == ["start_folder"]
    assert (await api.preview_action_start(request(inputs=chosen))).ok  # start folder empty
    assert (await api.preview_action_start(request(start_folder=StartFolder.PROJECT))).ok
    (project(wf) / "project.yaml").write_text('copy_exclude: ["inputs"]\n', "utf-8")
    assert (
        await api.preview_action_start(request(start_folder=StartFolder.PROJECT, inputs=chosen))
    ).ok
    await api.close()


def test_the_tree_shows_no_links_and_nothing_left_out_of_a_copy(wf: Path, tmp_path: Path) -> None:
    from arr.runs.prepare import ALWAYS_EXCLUDED, ExcludeSet

    (project(wf) / "verweis").symlink_to(outside_secret(tmp_path))
    (project(wf) / ".mcp.json").write_text("{}", "utf-8")
    (project(wf) / "gross").mkdir()
    excludes = ExcludeSet(["gross/"], always=ALWAYS_EXCLUDED)
    names = {
        e.name
        for e in project_tree(
            project(wf), "", lambda rel, is_dir: excludes.matches(rel, is_dir=is_dir)
        )
    }
    assert "verweis" not in names and ".mcp.json" not in names and "gross" not in names
    assert {"notes.md", "check.py"} <= names


async def test_the_run_keeps_the_action_as_planned(wf: Path) -> None:
    """The action file changes between the plan and the preparation: the run keeps the text
    it was planned with."""
    api = make_api(wf, {"solver": HAND_IN})
    _preview, launch = api.actions.plan_start(request())
    (wf / "actions" / "pruefen.md").write_text(ACTION.replace("Prüfe", "Lies"), "utf-8")
    started = await api.runs.start_planned(launch, wf)
    assert await scanned(api, started.run_id, wf) is RunStatus.DONE
    copy = wf / "runs" / started.run_id / "action" / "pruefen.md"
    assert copy.read_text("utf-8") == ACTION
    await api.close()


async def test_a_skill_the_action_cannot_use_is_a_problem(wf: Path) -> None:
    (wf / "actions" / "pruefen.md").write_text(
        ACTION.replace("turns: 2", "turns: 2\nskills: [fehlt]"), "utf-8"
    )
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request(skills=["fehlt"]))
    assert any(
        i.path == "skills" and "fehlt im Workfolder oder hat Fehler" in i.message
        for i in preview.issues
    )
    await api.close()


def test_the_copy_checks_doubles_again(wf: Path) -> None:
    item = ActionSource(kind="file", path="notes.md")
    with pytest.raises(InputError):
        copy_inputs(wf, "demo", project(wf), [item, item], None, wf / "ziel")


def test_a_real_race_against_links_and_fifos_never_leaks(wf: Path, tmp_path: Path) -> None:
    """A second thread swaps a file of the source for a link out of the project and for a
    FIFO while arr copies again and again: nothing secret is copied, nothing hangs."""
    secret = outside_secret(tmp_path)
    data = project(wf) / "daten"
    data.mkdir()
    target = data / "x.txt"
    target.write_text("ok", "utf-8")
    stop = threading.Event()

    def swap() -> None:
        forms = ("file", "link", "fifo")
        n = 0
        while not stop.is_set():
            n += 1
            try:
                if target.is_symlink() or target.exists():
                    target.unlink()
                form = forms[n % 3]
                if form == "file":
                    target.write_text("ok", "utf-8")
                elif form == "link":
                    target.symlink_to(secret / "token.txt")
                else:
                    os.mkfifo(target)
            except OSError:
                continue

    thread = threading.Thread(target=swap, daemon=True)
    thread.start()
    try:
        for n in range(40):
            dest = tmp_path / "kopien" / str(n)
            dest.parent.mkdir(exist_ok=True)
            copy_inputs(wf, "demo", project(wf), [folder()], None, dest)
            no_secret(dest)
            for path in dest.rglob("*"):
                assert not path.is_symlink() and not stat.S_ISFIFO(path.lstat().st_mode)
    finally:
        stop.set()
        thread.join()


# --- W4c-04.2 ------------------------------------------------------------------------------------


async def test_the_real_scan_locks_the_parts_with_its_finding(wf: Path) -> None:
    """End to end with the real scan: a profile's secret in the transcript and in the body of
    the submission, `scan_run_dir` and `record_scan`; both parts are locked, a start with them
    copies nothing, and the value stands in no answer."""
    from arr.runs.secret_scan import record_scan, scan_run_dir

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    transcript = source / "agents" / "solver" / "transcript.md"
    transcript.write_text(transcript.read_text("utf-8") + f"\nKEY={SECRET}\n", "utf-8")
    body = next((source / "output" / "submissions").glob("*/body.md"))
    body.write_text(body.read_text("utf-8") + f"\n{SECRET}\n", "utf-8")
    report = scan_run_dir(source, {"test-profil": SECRET})
    assert report.findings
    record_scan(source, report)
    run_id = source.name
    locked = [
        *await api.list_input_sources("demo", InputKind.TRANSCRIPT, run_id),
        *await api.list_input_sources("demo", InputKind.SUBMISSION, run_id),
        *await api.list_input_sources("demo", InputKind.RUN, run_id),
    ]
    assert locked and not any(p.selectable for p in locked)
    items = [
        ActionInput(kind=InputKind.TRANSCRIPT, run_id=run_id, part="solver"),
        ActionInput(kind=InputKind.SUBMISSION, run_id=run_id, part=locked[1].part),
    ]
    with pytest.raises(ApiException) as error:
        await api.start_action_run(request(inputs=items))
    assert [i.path for i in error.value.error.issues] == ["inputs[0]", "inputs[1]"]
    for answer in [error.value.error.model_dump_json(), *(p.model_dump_json() for p in locked)]:
        assert SECRET not in answer
    assert [r for r in (wf / "runs").iterdir() if r.name != run_id] == []
    await api.close()


async def test_a_scan_entry_of_another_form_counts_as_no_scan(wf: Path) -> None:
    from arr.runs.orchestrator import OrchestratorLog

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    log = source / "orchestrator.jsonl"
    lines = [x for x in log.read_text("utf-8").split("\n") if x and '"secret_scan"' not in x]
    log.write_text("\n".join(lines) + "\n", "utf-8")
    OrchestratorLog(source).write("secret_scan", findings="keine Liste")
    parts = await api.list_input_sources("demo", InputKind.SUBMISSION, source.name)
    assert parts and not any(p.selectable for p in parts)
    assert "arr runs scan" in str(parts[0].reason)
    await api.close()


async def test_a_finding_next_to_a_part_does_not_lock_it(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    sub_dir = next((source / "output" / "submissions").iterdir()).name
    add_scan(
        source,
        {"file": "agents/solver/transcript.md.alt", "line": 1, "kind": "muster"},
        {"file": f"output/submissions/{sub_dir}x/body.md", "line": 1, "kind": "muster"},
    )
    for kind in (InputKind.TRANSCRIPT, InputKind.SUBMISSION):
        assert all(p.selectable for p in await api.list_input_sources("demo", kind, source.name))
    await api.close()


@pytest.mark.parametrize(
    "item",
    [
        {"kind": "file", "path": "a/" * 2100},
        {"kind": "run", "run_id": "x" * 200},
        {"kind": "transcript", "run_id": "x", "part": "p" * 200},
    ],
)
async def test_too_long_fields_of_an_input_are_a_problem_not_a_crash(
    wf: Path, item: dict[str, Any]
) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(inputs=[ActionInput.model_validate(item)])
    preview = await api.preview_action_start(req)
    assert [i.path for i in preview.issues] == ["inputs[0]"]
    assert "zu langen" in preview.issues[0].message
    with pytest.raises(ApiException) as error:
        await api.start_action_run(req)
    assert error.value.error.issues == preview.issues
    await api.close()


async def test_the_size_of_the_assignment_counts_bytes(wf: Path) -> None:
    """Under the limit in characters, over it in UTF-8 bytes (two bytes per „ä“)."""
    text = ACTION.replace("Prüfe den Beweis", "Prüfe den Beweis " + "ä" * 40_000)
    (wf / "actions" / "pruefen.md").write_text(text, "utf-8")
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request())
    assert [i.path for i in preview.issues] == ["action"]
    await api.close()


# --- W4c-05: what the scan could not read is no source ------------------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
@pytest.mark.parametrize("closed", ["file", "folder"])
async def test_what_the_scan_could_not_read_locks_the_parts_that_would_copy_it(
    wf: Path, closed: str
) -> None:
    """The real scan with a transcript (or its agent folder) at mode 0, readable again
    afterwards: the transcript and the whole run with transcripts stay locked, with the way
    out; the submission is still a source; a start with the locked part copies nothing."""
    from arr.runs.secret_scan import record_scan, scan_run_dir

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    run_id = source.name
    transcript = source / "agents" / "solver" / "transcript.md"
    target = transcript if closed == "file" else transcript.parent
    mode = stat.S_IMODE(target.stat().st_mode)
    target.chmod(0)
    try:
        report = scan_run_dir(source, {})
    finally:
        target.chmod(mode)
    named = "agents/solver/transcript.md" if closed == "file" else "agents/solver"
    assert settled(report.skipped) == [named]
    record_scan(source, report)
    assert transcript.read_text("utf-8")  # readable now, still no source
    [part] = await api.list_input_sources("demo", InputKind.TRANSCRIPT, run_id)
    assert not part.selectable
    assert f"„{named}“ nicht lesen" in str(part.reason)
    assert f"arr runs scan {run_id}" in str(part.reason)
    [sub] = await api.list_input_sources("demo", InputKind.SUBMISSION, run_id)
    assert sub.selectable
    [whole] = await api.list_input_sources("demo", InputKind.RUN, run_id)
    assert whole.selectable  # without transcripts it copies none of them
    items = [
        ActionInput(kind=InputKind.TRANSCRIPT, run_id=run_id, part="solver"),
        ActionInput(kind=InputKind.RUN, run_id=run_id, with_transcripts=True),
    ]
    preview = await api.preview_action_start(request(inputs=items))
    assert [i.path for i in preview.issues] == ["inputs[0]", "inputs[1]"]
    assert all("nicht lesen" in i.message for i in preview.issues)
    with pytest.raises(ApiException) as error:
        await api.start_action_run(request(inputs=items))
    assert error.value.error.issues == preview.issues
    assert [r.name for r in (wf / "runs").iterdir()] == [run_id]
    ok = await api.preview_action_start(
        request(inputs=[ActionInput(kind=InputKind.SUBMISSION, run_id=run_id, part=sub.part)])
    )
    assert ok.ok
    await api.close()


async def test_a_scan_that_read_nothing_locks_the_whole_run(wf: Path) -> None:
    from arr.runs.secret_scan import ScanReport, record_scan

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    record_scan(source, ScanReport(skipped=["."]))
    for kind in (InputKind.RUN, InputKind.SUBMISSION, InputKind.TRANSCRIPT, InputKind.CHANNEL):
        parts = await api.list_input_sources("demo", kind, source.name)
        assert parts and not any(p.selectable for p in parts), kind
        assert "den Run nicht lesen" in str(parts[0].reason)
    await api.close()


@pytest.mark.parametrize("skipped", ["agents/solver", ["agents/solver", 3], {"a": 1}])
async def test_skipped_of_another_form_counts_as_no_scan(wf: Path, skipped: Any) -> None:
    """A report without `skipped` (runs before W4c-05) counts as before
    (`test_a_finding_next_to_a_part_does_not_lock_it`); one of another form as no scan."""
    from arr.runs.orchestrator import OrchestratorLog

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    OrchestratorLog(source).write("secret_scan", findings=[], skipped=skipped)
    parts = await api.list_input_sources("demo", InputKind.SUBMISSION, source.name)
    assert parts and not any(p.selectable for p in parts)
    assert f"arr runs scan {source.name}" in str(parts[0].reason)
    await api.close()


async def test_a_report_without_skipped_still_counts(wf: Path) -> None:
    from arr.runs.orchestrator import OrchestratorLog

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    OrchestratorLog(source).write("secret_scan", clean=True, files=3, findings=[])
    for kind in (InputKind.RUN, InputKind.SUBMISSION, InputKind.TRANSCRIPT):
        assert all(p.selectable for p in await api.list_input_sources("demo", kind, source.name))
    await api.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
async def test_an_unreadable_folder_inside_a_submission_locks_it(wf: Path) -> None:
    """A folder at mode 0 inside a copied folder (a submission) at the scan, readable again
    afterwards: the submission, its phase and the whole run are locked; a start copies
    nothing (Review W4c-05 M22)."""
    from arr.runs.secret_scan import record_scan, scan_run_dir

    api = make_api(wf, {"solver": HAND_IN})
    source = await source_run(api, wf)
    run_id = source.name
    sub_dir = next((source / "output" / "submissions").iterdir())
    inner = sub_dir / "anhang"
    inner.mkdir()
    (inner / "notiz.md").write_text("x\n", "utf-8")
    inner.chmod(0)
    try:
        report = scan_run_dir(source, {})
    finally:
        inner.chmod(0o755)
    record_scan(source, report)
    assert settled(report.skipped) == [f"output/submissions/{sub_dir.name}/anhang"]
    for kind in (InputKind.SUBMISSION, InputKind.PHASE, InputKind.RUN):
        parts = await api.list_input_sources("demo", kind, run_id)
        assert parts and not any(p.selectable for p in parts), kind
        assert "nicht lesen" in str(parts[0].reason)
    [transcript] = await api.list_input_sources("demo", InputKind.TRANSCRIPT, run_id)
    assert transcript.selectable
    [sub] = await api.list_input_sources("demo", InputKind.SUBMISSION, run_id)
    with pytest.raises(ApiException) as error:
        await api.start_action_run(
            request(inputs=[ActionInput(kind=InputKind.SUBMISSION, run_id=run_id, part=sub.part)])
        )
    assert [i.path for i in error.value.error.issues] == ["inputs[0]"]
    assert [r.name for r in (wf / "runs").iterdir()] == [run_id]
    await api.close()
