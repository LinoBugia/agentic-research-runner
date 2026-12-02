"""Actions at the real service (`RealApi` on a workfolder in `tmp_path`) and the page
„Actions“ on it (Auftrag W4c-03 A2, A7–A11). No backend, no run."""

import ast
import os
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
from run_kit import write_profiles
from test_gui_actions import page_html, see
from test_gui_real import real_user

from arr.actions import ACTIONS_DIR, MAX_ACTION_BYTES, START_ACTIONS
from arr.service.api_models import (
    ActionStartRequest,
    ApiException,
    CreateActionRequest,
    CreateProjectRequest,
    ErrorCode,
    SaveActionFileRequest,
    Severity,
)
from arr.service.mock_actions import check_action
from arr.service.mock_api import MockApi
from arr.service.real_api import RealApi
from arr.workfolder import init_workfolder

BASE = "http://test"


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    arr_home.mkdir(parents=True, exist_ok=True)
    write_profiles(arr_home, {"fake-auth": "claude_oauth"})
    monkeypatch.setattr("arr.auth._keyring_get", lambda service, account: None)
    root = init_workfolder(tmp_path / "wf")
    (root / "arr.yaml").write_text("version: 1\ntoolchain: {run_venv: off}\n", "utf-8")
    return root


@pytest.fixture
def api(wf: Path) -> RealApi:
    return RealApi(wf, base_url=BASE)


# --- A7: list, read, save, create ---------------------------------------------------------------


async def test_list_read_save_and_create_at_the_real_service(api: RealApi, wf: Path) -> None:
    listed = await api.list_actions()
    assert [a.name for a in listed] == sorted(START_ACTIONS)
    assert all(a.valid for a in listed)
    pruefen = await api.get_action("pruefen")
    assert pruefen.submission is not None and pruefen.submission.format == "review"
    file = await api.get_action_file("pruefen")
    assert file.content == (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8")
    broken = file.content.replace("format: review", "format: revue")
    saved = await api.save_action_file(
        "pruefen", SaveActionFileRequest(content=broken, version=file.version)
    )
    assert not saved.action.valid  # saved although invalid, the check below it
    assert "Meintest du „review“?" in saved.action.issues[0].message
    assert (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8") == broken
    (wf / ACTIONS_DIR / "pruefen.md").write_text("außen geändert", "utf-8")
    with pytest.raises(ApiException) as error:
        await api.save_action_file(
            "pruefen", SaveActionFileRequest(content="mein Text", version=saved.file.version)
        )
    assert error.value.error.code is ErrorCode.CONFLICT
    assert "wurde außerhalb geändert" in error.value.error.message
    assert (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8") == "außen geändert"
    created = await api.create_action(
        CreateActionRequest(name="lemma", description=r"Zeige $a \equiv b$ mit 'x' und \"y\"")
    )
    assert created.action.valid
    assert created.action.description == r"Zeige $a \equiv b$ mit 'x' und \"y\""
    with pytest.raises(ApiException) as error:
        await api.create_action(CreateActionRequest(name="lemma"))
    assert error.value.error.code is ErrorCode.CONFLICT
    assert not [p.name for p in (wf / ACTIONS_DIR).iterdir() if p.name.startswith(".")]


async def test_create_makes_the_folder_and_start_actions_never_overwrite(
    api: RealApi, wf: Path
) -> None:
    for path in (wf / ACTIONS_DIR).iterdir():
        path.unlink()
    (wf / ACTIONS_DIR).rmdir()
    assert await api.list_actions() == []
    created = await api.create_action(CreateActionRequest(name="eigene"))
    assert created.action.valid and (wf / ACTIONS_DIR / "eigene.md").is_file()
    (wf / ACTIONS_DIR / "ideen.md").write_text("meins", "utf-8")
    result = await api.install_start_actions()
    assert "ideen" in result.existing and "pruefen" in result.created
    assert (wf / ACTIONS_DIR / "ideen.md").read_text("utf-8") == "meins"
    assert "Start-Actions angelegt" in result.message


# --- A8: no path from the request ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["../geheim", "a/b", "a\\b", "..", "x\x00", "x\n", "Ä", "a" * 65, "", "-x", ".x"]
)
async def test_names_that_are_no_action_names_are_refused(api: RealApi, name: str) -> None:
    for call in (
        api.get_action(name),
        api.get_action_file(name),
        api.save_action_file(name, SaveActionFileRequest(content="x", version="v")),
        api.create_action(CreateActionRequest(name=name)),
    ):
        with pytest.raises(ApiException) as error:
            await call
        assert error.value.error.code is ErrorCode.INVALID
        assert "Ungültiger Name" in error.value.error.message


@pytest.mark.parametrize("bad", ["\x07Glocke", "Esc\x1b", "\x7f", "\x9f", "\ud800"])
async def test_new_action_refuses_control_characters_and_surrogates(api: RealApi, bad: str) -> None:
    """B13: a sentence at the field, no crash."""
    with pytest.raises(ApiException) as error:
        await api.create_action(CreateActionRequest(name="neu", description=bad))
    assert error.value.error.field == "description"
    assert "Steuerzeichen" in error.value.error.message
    assert MockApi().state  # the mock refuses the same
    with pytest.raises(ApiException):
        await MockApi().create_action(CreateActionRequest(name="neu", description=bad))


async def test_saving_through_a_link_fails_with_a_sentence(
    api: RealApi, wf: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "draussen.md"
    outside.write_text("fremd", "utf-8")
    (wf / ACTIONS_DIR / "ideen.md").unlink()
    (wf / ACTIONS_DIR / "ideen.md").symlink_to(outside)
    listed = {a.name: a for a in await api.list_actions()}
    assert not listed["ideen"].valid and "ist ein Link" in listed["ideen"].issues[0].message
    for call in (
        api.get_action_file("ideen"),
        api.save_action_file("ideen", SaveActionFileRequest(content="neu", version="x")),
    ):
        with pytest.raises(ApiException) as error:
            await call
        assert error.value.error.code is ErrorCode.NOT_ALLOWED
        assert "Link" in error.value.error.message
    assert outside.read_text("utf-8") == "fremd"


async def test_a_linked_actions_folder_is_refused_everywhere(
    api: RealApi, wf: Path, tmp_path: Path
) -> None:
    target = tmp_path / "fremd"
    target.mkdir()
    (target / "x.md").write_text("fremd", "utf-8")
    for path in (wf / ACTIONS_DIR).iterdir():
        path.unlink()
    (wf / ACTIONS_DIR).rmdir()
    os.symlink(target, wf / ACTIONS_DIR)
    with pytest.raises(ApiException) as error:
        await api.list_actions()
    assert "ist ein Link oder kein Ordner" in error.value.error.message
    for call in (
        api.get_action_file("x"),
        api.save_action_file("x", SaveActionFileRequest(content="neu", version="v")),
        api.create_action(CreateActionRequest(name="neu")),
        api.install_start_actions(),
    ):
        with pytest.raises(ApiException):
            await call
    assert sorted(p.name for p in target.iterdir()) == ["x.md"]
    assert (target / "x.md").read_text("utf-8") == "fremd"


# --- A2: one reader for the mock and the service ------------------------------------------------


async def test_mock_and_service_check_with_the_same_code(api: RealApi, wf: Path) -> None:
    texts = {
        "a": (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8").replace("pruefen", "a"),
        "b": "---\nname: b\ninptus: [file]\n---\nX\n",
        "c": "---\nname: c\ndescription: d\nsubmission: { format: decision }\n---\nX\n",
        "d": "﻿---\nname: d\n",
    }
    for name, text in texts.items():
        (wf / ACTIONS_DIR / f"{name}.md").write_text(text, "utf-8")
    real = {a.name: a for a in await api.list_actions()}
    tools = {"sympy-check", "latex-writeup"}
    for name, text in texts.items():
        mock = check_action(name, text, tools, {"proof", "arr"})
        assert mock.issues == real[name].issues, name
        assert mock.valid == real[name].valid, name


def test_the_building_blocks_import_nothing_from_the_mock() -> None:
    """A10 (review B9)."""
    folder = Path(__file__).parents[1] / "src" / "arr" / "service" / "gui" / "components"
    for name in ("action_start.py", "input_picker.py", "overlay.py", "action_editor.py"):
        tree = ast.parse((folder / name).read_text("utf-8"))
        modules = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        assert not [m for m in modules if "mock" in m], (name, modules)


# --- A11: a tool skill of the action that is broken (Entscheidung 14, B12) ---------------------


async def test_a_broken_skill_of_the_action_is_a_hint_at_the_real_service(
    api: RealApi, wf: Path
) -> None:
    (wf / "skills" / "latex-writeup" / "SKILL.md").write_text("kein Kopf", "utf-8")
    text = (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8")
    (wf / ACTIONS_DIR / "pruefen.md").write_text(
        text.replace("[sympy-check]", "[sympy-check, latex-writeup]"), "utf-8"
    )
    pruefen = await api.get_action("pruefen")
    assert pruefen.valid
    [hint] = pruefen.issues
    assert hint.severity is Severity.WARNING and hint.line == 6
    assert "Der Skill „latex-writeup“ ist ungültig" in hint.message


async def test_the_page_shows_a_broken_skill_unchecked_and_locked(
    wf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start mask at the real service is the next step; here the mask opens on the real
    data with the preview of the mock, which is what W4c-05 connects."""
    (wf / "skills" / "latex-writeup" / "SKILL.md").write_text("kein Kopf", "utf-8")
    text = (wf / ACTIONS_DIR / "pruefen.md").read_text("utf-8")
    (wf / ACTIONS_DIR / "pruefen.md").write_text(
        text.replace("[sympy-check]", "[sympy-check, latex-writeup, fehlt-ganz]"), "utf-8"
    )
    mock = MockApi()

    async def preview(self: RealApi, request: ActionStartRequest):  # noqa: ANN202
        return await mock.preview_action_start(request.model_copy(update={"project": "collatz"}))

    monkeypatch.setattr(RealApi, "preview_action_start", preview)
    (wf / "projects" / "demo").mkdir(parents=True)
    async with real_user(wf) as (user, _api):
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "Action starten · pruefen")
        assert "„latex-writeup“ fehlt oder ist ungültig" in html
        assert "„fehlt-ganz“ fehlt oder ist ungültig" in html
        assert "der Start lässt ihn bis dahin weg" in html
        with user.client:
            from test_gui_actions import _walk

            boxes = {
                str(n.props.get("id")): n
                for n in _walk(user.client.layout)
                if str(n.props.get("id", "")).startswith("in-skill-")
            }
        for name in ("latex-writeup", "fehlt-ganz"):
            box = boxes[f"in-skill-{name}"]
            assert "disabled" in box.props and "checked" not in box.props, name
        assert "checked" in boxes["in-skill-sympy-check"].props


# --- A9: the page at the real service ---------------------------------------------------------


async def test_the_mask_previews_at_the_real_service(wf: Path) -> None:
    """The page lists the workfolder's actions; „Action starten“ opens the mask at the real
    service and „Start“ shows the preview of the real plan („Das wird gestartet“), with
    „Jetzt starten“ under it; nothing is started (that needs a click on „Jetzt starten“:
    tests/test_gui_action_start.py)."""
    async with real_user(wf) as (user, api):
        await api.create_project(CreateProjectRequest(name="demo"))
        await user.open("/actions")
        html = await see(user, "weiter-oder-stopp")
        for name in START_ACTIONS:
            assert f'href="/actions/{name}"' in html
        assert "nur mit Beispieldaten" not in html and "Der Start folgt" not in html
        await user.open("/actions/pruefen")
        await see(user, "Action starten")
        user.find(marker="start-action").click()
        html = await see(user, 'data-mark="deviations"')
        assert "Prototyp" not in html and "Traceback" not in html
        html = await see(user, "✓ Bereit.")
        user.find(marker="action-start-go").click()
        html = await see(user, "Das wird gestartet")
        assert "Jetzt starten" in html and "Projekt demo" in html
        assert not (wf / "runs").exists() or not list((wf / "runs").iterdir())
        await user.open("/actions/pruefen?tab=datei")
        html = await see(user, "actions/pruefen.md")
        assert "name: pruefen" in html


async def test_the_empty_page_offers_the_start_actions(wf: Path) -> None:
    for path in (wf / ACTIONS_DIR).iterdir():
        path.unlink()
    async with real_user(wf) as (user, _api):
        await user.open("/actions")
        await see(user, "Noch keine Actions")
        await user.should_see(marker="start-actions")
        user.find(marker="start-actions").click()
        await see(user, "Start-Actions angelegt")
    assert sorted(p.stem for p in (wf / ACTIONS_DIR).iterdir()) == sorted(START_ACTIONS)


async def test_a_linked_folder_shows_its_sentence(wf: Path, tmp_path: Path) -> None:
    target = tmp_path / "fremd"
    target.mkdir()
    for path in (wf / ACTIONS_DIR).iterdir():
        path.unlink()
    (wf / ACTIONS_DIR).rmdir()
    os.symlink(target, wf / ACTIONS_DIR)
    async with real_user(wf) as (user, _api):
        await user.open("/actions")
        html = await see(user, "ist ein Link oder kein Ordner")
        assert "Traceback" not in html and str(target) not in page_html(user)


# --- Nacharbeit W4c-03.1 ------------------------------------------------------------------------

POISON = """---
name: gift
description: "<script>alert(1)</script> <img src=x onerror=alert(2)> [k](javascript:alert(3))"
submission: { format: decision, choices: ["<svg onload=alert(4)>", "<iframe src=x>"] }
inputs: ["<b onmouseover=alert(5)>"]
skills: ["<img src=y onerror=alert(6)>"]
"<script>alert(7)</script>": x
---
<script>alert(8)</script> <img src=z onerror=alert(9)> [link](javascript:alert(10))
"""
POISON_FORMAT = POISON.replace(
    'decision, choices: ["<svg onload=alert(4)>", "<iframe src=x>"]', '"<svg onload=alert(11)>"'
).replace("name: gift", "name: gift2")
FOREIGN = {"script", "img", "svg", "iframe"}


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.on: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.on += [name for name, _v in attrs if name.startswith("on")]
        self.links += [v or "" for name, v in attrs if name == "href"]


def parsed(user: Any) -> _Tags:
    from test_gui_actions import _walk

    found = _Tags()
    with user.client:
        for node in _walk(user.client.layout):
            content = getattr(node, "content", None)
            if isinstance(content, str) and content:
                one = _Tags()  # one parser per fragment: none hides the next one
                one.feed(content)
                one.close()
                found.tags += one.tags
                found.on += one.on
                found.links += one.links
    return found


async def test_text_from_action_files_reaches_the_page_only_escaped(wf: Path) -> None:
    """B2: list, overview, the check and the tab „Datei“ with a poisoned file, read with an
    HTML parser: no foreign tags, no `on…` attributes, no `javascript:` links."""
    (wf / ACTIONS_DIR / "gift.md").write_text(POISON, "utf-8")
    (wf / ACTIONS_DIR / "gift2.md").write_text(POISON_FORMAT, "utf-8")
    async with real_user(wf) as (user, _api):
        for path in ("/actions/gift", "/actions/gift?tab=datei", "/actions/gift2"):
            await user.open(path)
            await see(user, "gift")
            await see(user, "Unbekannt")  # the check speaks about the poisoned keys
            tags = parsed(user)
            assert not FOREIGN & set(tags.tags), (path, tags.tags)
            assert tags.on == [], path
            assert not [h for h in tags.links if h.lower().startswith("javascript")], path
            html = page_html(user)
            assert "&lt;script&gt;" in html, path
            if "tab=datei" not in path:  # the overview stands, with the description as text
                start = html.index('data-mark="action-overview"')
                overview = html[start : html.index("</dl>", start)]
                assert "&lt;img src=x onerror=alert(2)&gt;" in overview, path


async def test_saving_over_the_size_limit_is_invalid(api: RealApi, wf: Path) -> None:
    """B6: the limit of an action file also when saving."""
    file = await api.get_action_file("ideen")
    with pytest.raises(ApiException) as error:
        await api.save_action_file(
            "ideen",
            SaveActionFileRequest(content="x" * (MAX_ACTION_BYTES + 1), version=file.version),
        )
    assert error.value.error.code is ErrorCode.INVALID and "zu groß" in error.value.error.message
    assert (await api.get_action_file("ideen")).content == file.content


async def test_a_case_variant_is_not_read_and_named_when_creating(api: RealApi, wf: Path) -> None:
    """B5: only the entry with exactly this name counts; creating names the file that blocks."""
    (wf / ACTIONS_DIR / "Upper.md").write_text("---\nname: upper\n---\nX\n", "utf-8")
    no_case = (wf / ACTIONS_DIR / "upper.md").exists()  # a file system without case
    assert "upper" not in [a.name for a in await api.list_actions()]
    if no_case:
        with pytest.raises(ApiException) as error:
            await api.get_action_file("upper")
        assert error.value.error.code is ErrorCode.NOT_FOUND
        with pytest.raises(ApiException) as error:
            await api.create_action(CreateActionRequest(name="upper"))
        assert "gibt es schon als Datei Upper.md" in error.value.error.message
    else:
        created = await api.create_action(CreateActionRequest(name="upper"))
        assert created.action.valid


@pytest.mark.parametrize("mark", ["‮", "‏", "⁦", "؜"])
async def test_new_action_refuses_direction_marks(api: RealApi, mark: str) -> None:
    with pytest.raises(ApiException) as error:
        await api.create_action(CreateActionRequest(name="neu", description=f"abc{mark}def"))
    assert "Richtungszeichen" in error.value.error.message
