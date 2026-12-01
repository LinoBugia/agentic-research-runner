"""W4c-04: the inputs of an action run (research-docs/11 §4.2; SECURITY.md).

Each of the seven kinds is copied as §4.2 says, with `inputs/index.json`, and a fresh working
folder has them again (A4); hostile sources with real files: links, a FIFO, limits, special
bits, a race (A5); only ended runs of the project, nothing locked of a run (A6); text of agents
never makes a path (A7). Sources are ended runs of FakeBackend. No model, no login.
"""

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api, until_final
from run_kit import post, room, turns
from test_action_run import HAND_IN, action_workfolder, request, scanned, tree

from arr.models import ActionSource, RunStatus
from arr.runs import action_start
from arr.runs.action_start import scan_inputs
from arr.runs.prepare import PreparedAgent, load_agent_file, refill_work_dir
from arr.service.api_models import ActionInput, InputKind

CHAT = {
    "m-1": turns([post("main", "Mein Beitrag."), room("submit", summary="m1", body="B1")]),
    "m-2": turns([post("main", "Meiner auch."), room("submit", summary="m2", body="B2")]),
    "critic": turns([post("main", "Passt."), room("submit", summary="ok", body="B3")]),
}


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return action_workfolder(tmp_path, arr_home, monkeypatch)


FORBIDDEN = {"raw.jsonl", "session.json", "shell-env.sh", "room.sqlite", "approvals.jsonl"}
FORBIDDEN |= {"usage.json", "agent.json", "context.md", "role.md", "work", "sealed", "staging"}


async def ended_runs(api: Any, wf: Path) -> tuple[str, str]:
    """An ended action run (submission, transcript) and an ended run of the skill `runde`
    (channel `main`, three submissions)."""
    first = await api.start_action_run(request())
    assert await scanned(api, first.run_id, wf) is RunStatus.DONE
    chat = await api.start_run(
        {"project": "demo", "skill": "runde", "task_md": "Diskutiert.", "params": {"rounds": 1}}
    )
    assert await scanned(api, chat.run_id, wf) in (RunStatus.DONE, RunStatus.FAILED)
    return first.run_id, chat.run_id


def files_below(folder: Path) -> set[str]:
    return {str(Path(root, f).relative_to(folder)) for root, _d, fs in os.walk(folder) for f in fs}


# --- A4: the seven kinds -------------------------------------------------------------------------


async def test_each_kind_is_copied_with_its_index_and_again_in_a_fresh_folder(wf: Path) -> None:
    scripts = {"solver": HAND_IN, **CHAT}
    api = make_api(wf, scripts)
    solo, chat = await ended_runs(api, wf)
    (wf / "projects" / "demo" / "daten").mkdir()
    (wf / "projects" / "demo" / "daten" / "werte.csv").write_text("n,wert\n1,2\n", "utf-8")
    [sub] = await api.list_input_sources("demo", InputKind.SUBMISSION, solo)
    [phase] = await api.list_input_sources("demo", InputKind.PHASE, solo)
    channels = await api.list_input_sources("demo", InputKind.CHANNEL, chat)
    [transcript] = await api.list_input_sources("demo", InputKind.TRANSCRIPT, solo)
    assert "main" in [c.part for c in channels]
    inputs = [
        ActionInput(kind=InputKind.FILE, path="notes.md"),
        ActionInput(kind=InputKind.FOLDER, path="daten"),
        ActionInput(kind=InputKind.RUN, run_id=solo, with_transcripts=True),
        ActionInput(kind=InputKind.PHASE, run_id=solo, part=phase.part),
        ActionInput(kind=InputKind.SUBMISSION, run_id=solo, part=sub.part),
        ActionInput(kind=InputKind.CHANNEL, run_id=chat, part="main"),
        ActionInput(kind=InputKind.TRANSCRIPT, run_id=solo, part=transcript.part),
    ]
    req = request(inputs=inputs)
    preview = await api.preview_action_start(req)
    assert preview.ok, preview.issues
    started = await api.start_action_run(req)
    assert await until_final(api, started.run_id) is RunStatus.DONE
    run_dir = wf / "runs" / started.run_id
    index = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert [(i["nr"], i["kind"]) for i in index] == [
        (n + 1, i.kind.value) for n, i in enumerate(inputs)
    ]
    assert [i["target"] for i in index] == [p.target for p in preview.inputs]
    targets = {i["kind"]: run_dir / i["target"] for i in index}
    assert files_below(targets["file"]) == {"notes.md"}
    assert files_below(targets["folder"]) == {"werte.csv"}
    whole = files_below(targets["run"])
    assert {"aufgabe.md", "uebersicht.md", "abgaben.json"} <= whole
    assert any(f.startswith("abgaben/") and f.endswith("body.md") for f in whole)
    assert "protokolle/solver.md" in whole
    assert {f.split("/")[0] for f in files_below(targets["phase"])} == {"abgaben", "auftrag"}
    assert {"submission.json", "body.md"} <= files_below(targets["submission"])
    assert "main.md" in files_below(targets["channel"])
    assert "Mein Beitrag." in (targets["channel"] / "main.md").read_text("utf-8")
    assert files_below(targets["transcript"]) == {"protokoll.md"}
    for i in index:
        assert i["files"] == len(files_below(run_dir / i["target"])) and i["bytes"] > 0
    meta = json.loads((run_dir / "meta.json").read_text("utf-8"))
    assert meta["inputs"] == index
    # a fresh working folder has the inputs again, from the run folder
    agent = PreparedAgent(file=load_agent_file(run_dir, "solver"), run_dir=run_dir)
    build = run_dir / "retired" / "neu"
    build.parent.mkdir(exist_ok=True)
    generated = refill_work_dir(agent, build)
    assert "inputs" in generated
    work_inputs = run_dir / "agents" / "solver" / "work" / "inputs"
    assert files_below(build / "inputs") == files_below(work_inputs)
    assert "index.json" not in os.listdir(work_inputs)
    await api.close()


# --- A6: only ended runs of this project, nothing locked -----------------------------------------


async def test_only_ended_runs_of_the_project_and_never_a_locked_part(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN, **CHAT})
    solo, chat = await ended_runs(api, wf)
    (wf / "projects" / "andere").mkdir()
    other = await api.start_action_run(request(project="andere"))
    await scanned(api, other.run_id, wf)
    running = wf / "runs" / "20990101-0000_demo_pruefen_abcd"
    running.mkdir()
    meta = {"run_id": running.name, "status": "running", "project": "demo", "created": 1.0}
    (running / "meta.json").write_text(json.dumps(meta), "utf-8")
    listed = {s.run_id: s for s in await api.list_input_sources("demo", InputKind.RUN)}
    assert other.run_id not in listed
    assert not listed[running.name].selectable and "beendeter Run" in str(
        listed[running.name].reason
    )
    assert listed[solo].selectable
    cases = {
        "fremdes Projekt": ActionInput(kind=InputKind.RUN, run_id=other.run_id),
        "läuft": ActionInput(kind=InputKind.RUN, run_id=running.name),
        "erfunden": ActionInput(kind=InputKind.RUN, run_id="20990101-0000_demo_x_beef"),
        "Pfad als Kennung": ActionInput(kind=InputKind.RUN, run_id="../andere"),
        "Pfad mit ..": ActionInput(kind=InputKind.FILE, path="../andere/notes.md"),
        "absolut": ActionInput(kind=InputKind.FILE, path="/etc/hosts"),
        "Teil mit Pfad": ActionInput(kind=InputKind.TRANSCRIPT, run_id=solo, part="../solver"),
    }
    for what, item in cases.items():
        preview = await api.preview_action_start(request(inputs=[item]))
        assert [i.path for i in preview.issues] == ["inputs[0]"], what
        assert preview.issues[0].message.endswith("."), what
    double = [ActionInput(kind=InputKind.FILE, path="notes.md")] * 2
    preview = await api.preview_action_start(request(inputs=double))
    assert [i.path for i in preview.issues] == ["inputs[1]"]
    # a whole run with its transcripts: nothing of the locked list is copied
    req = request(inputs=[ActionInput(kind=InputKind.RUN, run_id=chat, with_transcripts=True)])
    started = await api.start_action_run(req)
    await until_final(api, started.run_id)
    copied = wf / "runs" / started.run_id / "inputs"
    names = {part for f in files_below(copied) for part in Path(f).parts}
    assert not names & FORBIDDEN, names & FORBIDDEN
    assert {"kanaele", "protokolle"} <= names
    await api.close()


# --- A5: hostile sources -------------------------------------------------------------------------


def scan(wf: Path, *items: ActionSource) -> tuple[list[Any], dict[int, str]]:
    project = wf / "projects" / "demo"
    return scan_inputs(wf, "demo", project, list(items), None)


def folder_input(path: str = "daten") -> ActionSource:
    return ActionSource(kind="folder", path=path)


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    secret = tmp_path / "geheim"
    secret.mkdir()
    (secret / "token.txt").write_text("GEHEIM-123", "utf-8")
    return secret


async def start_with(api: Any, wf: Path, *inputs: ActionInput) -> Path:
    started = await api.start_action_run(request(inputs=list(inputs)))
    assert await until_final(api, started.run_id) is RunStatus.DONE
    return wf / "runs" / started.run_id


def no_secret(folder: Path) -> None:
    for root, _dirs, files in os.walk(folder):
        for name in files:
            path = Path(root, name)
            assert not path.is_symlink()
            assert "GEHEIM" not in path.read_text("utf-8", errors="replace"), path


async def test_links_fifos_and_special_bits_in_a_project_folder(wf: Path, outside: Path) -> None:
    data = wf / "projects" / "demo" / "daten"
    data.mkdir()
    (data / "gut.txt").write_text("gut", "utf-8")
    (data / "link-datei.txt").symlink_to(outside / "token.txt")
    (data / "link-ordner").symlink_to(outside)
    (data / "sub").mkdir()
    (data / "sub" / "tief").symlink_to(outside)
    os.mkfifo(data / "fifo")
    (data / "skript.sh").write_text("echo", "utf-8")
    os.chmod(data / "skript.sh", 0o4755)
    os.chmod(data / "sub", 0o1777)
    before = tree(data)
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(
        request(inputs=[ActionInput(kind=InputKind.FOLDER, path="daten")])
    )
    assert preview.ok, preview.issues
    skipped = preview.inputs[0].skipped
    assert len(skipped) == 4 and any("FIFO" in s for s in skipped)
    run_dir = await start_with(api, wf, ActionInput(kind=InputKind.FOLDER, path="daten"))
    copy = run_dir / "agents" / "solver" / "work" / "inputs" / "01-folder-daten"
    assert files_below(copy) == {"gut.txt", "skript.sh"}
    assert sorted(os.listdir(copy)) == ["gut.txt", "skript.sh", "sub"]
    for path in (copy / "skript.sh", run_dir / "inputs" / "01-folder-daten" / "skript.sh"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE((run_dir / "inputs" / "01-folder-daten" / "sub").stat().st_mode) == 0o755
    no_secret(run_dir / "inputs")
    index = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert index[0]["skipped"] == skipped
    assert tree(data) == before  # the source stays as it was
    await api.close()


def test_a_link_on_the_way_and_a_linked_file_are_refused(wf: Path, outside: Path) -> None:
    project = wf / "projects" / "demo"
    (project / "verweis").symlink_to(outside)
    (project / "notiz.md").symlink_to(outside / "token.txt")
    records, problems = scan(
        wf,
        ActionSource(kind="file", path="verweis/token.txt"),
        folder_input("verweis"),
        ActionSource(kind="file", path="notiz.md"),
    )
    assert records == [None, None, None]
    assert all("Link" in problems[i] for i in range(3)), problems


def test_limits_refuse_with_a_sentence(wf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = wf / "projects" / "demo" / "daten"
    data.mkdir()
    with open(data / "gross.bin", "wb") as big:
        big.truncate(action_start.MAX_FILE_BYTES + 1)  # sparse: no space used
    _records, problems = scan(wf, folder_input())
    assert "zu groß" in problems[0]
    (data / "gross.bin").unlink()
    monkeypatch.setattr(action_start, "MAX_FILES", 3)
    for n in range(4):
        (data / f"d{n}.txt").write_text("x", "utf-8")
    _records, problems = scan(wf, folder_input())
    assert "mehr als 3 Dateien" in problems[0]
    for n in range(4):
        (data / f"d{n}.txt").unlink()
    deep = data
    for n in range(action_start.MAX_DEPTH + 2):
        deep = deep / f"e{n}"
    deep.mkdir(parents=True)
    _records, problems = scan(wf, folder_input())
    assert "zu tief" in problems[0]


async def test_a_link_put_in_place_while_copying_is_never_followed(
    wf: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race between checking and copying: right after arr looked at the entry, it becomes
    a link out of the project. arr opens it without following links and skips it."""
    data = wf / "projects" / "demo" / "daten"
    data.mkdir()
    (data / "a.txt").write_text("a", "utf-8")
    (data / "b").mkdir()
    (data / "b" / "c.txt").write_text("c", "utf-8")
    real_lstat = action_start._lstat
    swapped: list[str] = []

    def racing(dir_fd: int, name: str) -> os.stat_result | None:
        info = real_lstat(dir_fd, name)
        if name in ("a.txt", "b") and info is not None and swapped.count(name) < 2:
            swapped.append(name)
            if len(swapped) > 2:  # the scan of the plan saw the real entries; now the copy
                path = data / name
                if path.is_dir() and not path.is_symlink():
                    (path / "c.txt").unlink()
                    path.rmdir()
                elif not path.is_symlink():
                    path.unlink()
                path.symlink_to(outside / "token.txt" if name == "a.txt" else outside)
        return info

    monkeypatch.setattr(action_start, "_lstat", racing)
    api = make_api(wf, {"solver": HAND_IN})
    run_dir = await start_with(api, wf, ActionInput(kind=InputKind.FOLDER, path="daten"))
    copy = run_dir / "inputs" / "01-folder-daten"
    index = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert all("verändert" in s for s in index[0]["skipped"]) and len(index[0]["skipped"]) == 2
    no_secret(run_dir / "inputs")
    assert files_below(copy) == set()
    await api.close()


async def test_links_in_a_source_run_are_not_followed(wf: Path, outside: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    first = await api.start_action_run(request())
    await scanned(api, first.run_id, wf)
    source = wf / "runs" / first.run_id
    (source / "output" / "summary.md").unlink()
    (source / "output" / "summary.md").symlink_to(outside / "token.txt")
    (source / "agents" / "solver" / "transcript.md").unlink()
    (source / "agents" / "solver" / "transcript.md").symlink_to(outside / "token.txt")
    sub_dir = next((source / "output" / "submissions").iterdir())
    (sub_dir / "files").mkdir(exist_ok=True)
    (sub_dir / "files" / "x").symlink_to(outside)
    before = tree(source)
    run_dir = await start_with(
        api, wf, ActionInput(kind=InputKind.RUN, run_id=first.run_id, with_transcripts=True)
    )
    no_secret(run_dir / "inputs")
    index = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert any("Link" in s for s in index[0]["skipped"])
    assert tree(source) == before
    await api.close()


def test_a_fifo_as_the_chosen_file_never_hangs(wf: Path) -> None:
    os.mkfifo(wf / "projects" / "demo" / "rohr")
    records, problems = scan(wf, ActionSource(kind="file", path="rohr"))
    assert records == [None] and "nicht als Datei" in problems[0]


# --- A7: text of agents never makes a path -------------------------------------------------------


async def test_hostile_names_of_agents_stay_data(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    first = await api.start_action_run(request())
    await scanned(api, first.run_id, wf)
    source = wf / "runs" / first.run_id
    file = source / "output" / "submissions.json"
    data = json.loads(file.read_text("utf-8"))
    good = data["submissions"][0]
    hostile = "../../" + "x/" * 5 + "\x1b[31m‮" + "lang" * 200
    evil = dict(good, id=2, agent=hostile, name=hostile, summary=hostile, stage="../..")
    evil_path = dict(good, id=3, path="output/submissions/../../../geheim")
    data["submissions"] += [evil, evil_path]
    file.write_text(json.dumps(data), "utf-8")
    (source / "groupchats" / "ev\x07il.md").write_text("x", "utf-8")
    (source / "agents" / "Evil..Name").mkdir()
    (source / "agents" / "Evil..Name" / "transcript.md").write_text("x", "utf-8")
    subs = await api.list_input_sources("demo", InputKind.SUBMISSION, first.run_id)
    assert [s.part for s in subs] == ["1", "2"]  # the one with a path out is not offered
    for s in subs:
        for text in (s.label, s.detail or ""):
            assert "\x1b" not in text and "‮" not in text and len(text) <= 300
    channels = await api.list_input_sources("demo", InputKind.CHANNEL, first.run_id)
    assert [c.part for c in channels] == ["user.solver"]  # the private one, not „ev\x07il“
    assert [
        t.part for t in await api.list_input_sources("demo", InputKind.TRANSCRIPT, first.run_id)
    ] == ["solver"]
    run_dir = await start_with(
        api, wf, ActionInput(kind=InputKind.SUBMISSION, run_id=first.run_id, part="2")
    )
    [entry] = json.loads((run_dir / "inputs" / "index.json").read_text("utf-8"))
    assert entry["target"] == "inputs/01-submission-abgabe-2/"
    assert entry["source"] == f"Abgabe 2 aus Run {first.run_id}"
    assert sorted(os.listdir(run_dir / "inputs")) == ["01-submission-abgabe-2", "index.json"]
    await api.close()


def test_names_made_by_arr() -> None:
    assert action_start.slug("../..", "x") == "x"
    assert action_start.slug("Notes 2.MD", "x") == "notes-2.md"
    for raw in ("..", ".", "", "/", "\x00", "ä" * 50, "a" * 100, "x/../../y", "a..b"):
        name = action_start.slug(raw, "eingabe")
        assert name not in ("", ".", "..") and len(name) <= 40
        assert set(name) <= set("abcdefghijklmnopqrstuvwxyz0123456789.-") and ".." not in name
