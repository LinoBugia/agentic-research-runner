"""The mask „Action starten“ (Auftrag W4c-05), second part: the service's locks are visible
with their reason (A6), text of agents only escaped (A7), only the newest check counts and text
fields wait for a pause (A8), Review W4c-01 B14, no prototype line, „Jetzt starten“ with sample
data (A9), „Wiederholen“ of an action run (A10). No model, no login.
"""

import asyncio
import re
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import until
from nicegui import ui
from nicegui.element import Element
from test_action_run import request
from test_gui import gui_user
from test_gui_action_start import action_user, scanned
from test_gui_action_start import wf as wf  # noqa: F401  (fixture)
from test_gui_actions import _walk, one, open_mask, page_html, see

from arr.runs.action_start import CLAUDE_MD_REASON, NO_SCAN, SEALED
from arr.service.api_models import (
    ActionStartPreview,
    FieldIssue,
    InputKind,
    InputSource,
    PreviewInput,
    StartFolder,
)
from arr.service.gui.components import action_start as mask_module
from arr.service.gui.components.action_start import ActionStartMask
from arr.service.gui.components.input_picker import source_key
from arr.service.mock_api import MockApi

HOSTILE = "<script>alert(1)</script> a\"b'c\nzwei\u202eevil"
RUNNING = "läuft: Quelle kann nur ein beendeter Run sein."
FINDING = "Der Secret-Scan fand in agents/a/transcript.md, Zeile 3 etwas der Art „anthropic“."


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def sources(project: str, kind: InputKind, run_id: str | None = None, path: str | None = None):
    """A service answer with every kind of lock and hostile names in every text field."""
    if kind.from_project:
        return [
            InputSource(kind=InputKind.FILE, label="CLAUDE.md", path="CLAUDE.md",
                        selectable=False, reason=CLAUDE_MD_REASON),
            InputSource(kind=InputKind.FILE, label=HOSTILE, path="h.md", detail=HOSTILE),
            InputSource(kind=InputKind.FOLDER, label=HOSTILE, path="h", has_more=True),
        ]  # fmt: skip
    if run_id is None:
        return [
            InputSource(kind=InputKind.RUN, label="Läuft noch", run_id="r0", detail="läuft",
                        selectable=False, reason=RUNNING, has_more=True),
            InputSource(kind=InputKind.RUN, label=HOSTILE, run_id="r1", detail=HOSTILE,
                        has_more=True),
        ]  # fmt: skip
    locks = {
        InputKind.RUN: SEALED,
        InputKind.SUBMISSION: FINDING,
        InputKind.TRANSCRIPT: NO_SCAN.format(run="r1"),
        InputKind.PHASE: HOSTILE,
    }
    reason = locks.get(kind)
    return [
        InputSource(kind=kind, label=HOSTILE, run_id=run_id, part=HOSTILE, detail=HOSTILE,
                    selectable=reason is None, reason=reason)
    ]  # fmt: skip


async def hostile_api(api: MockApi, monkeypatch: pytest.MonkeyPatch) -> None:
    async def listed(*args: Any, **kwargs: Any) -> list[InputSource]:
        return sources(*args, **kwargs)

    real = api.preview_action_start

    async def preview(request: Any) -> ActionStartPreview:
        result = await real(request)
        row = PreviewInput(kind=InputKind.FILE, source=HOSTILE, target="inputs/01-file-x/",
                           size_bytes=3, files=2, skipped=[HOSTILE, f"Link {HOSTILE}"])  # fmt: skip
        return result.model_copy(update={"inputs": [row]})

    monkeypatch.setattr(api, "list_input_sources", listed)
    monkeypatch.setattr(api, "preview_action_start", preview)


def elements(user: Any) -> Iterator[Element]:
    with user.client:
        yield from list(_walk(user.client.layout))


def described(user: Any) -> dict[str, str]:
    """Locked controls (`disabled`) → the text of the element their `aria-describedby` names."""
    nodes = list(elements(user))
    texts = [str(getattr(n, "content", "") or "") for n in nodes]
    out = {}
    for node in nodes:
        if "disabled" not in node.props or node.tag not in ("input", "button"):
            continue
        ref = node.props.get("aria-describedby")
        if not ref:
            continue
        hit = next((t for t in texts if f'id="{ref}"' in t), None)
        assert hit is not None, f"{ref} names nothing"
        out[ref] = hit
    return out


# --- A6: locks of the service, A7: text of agents ----------------------------------------------


async def test_every_lock_of_the_service_is_visible_with_its_reason_and_escaped(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hostile_api(api, monkeypatch)
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-sperren")
        async def page() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-sperren")
        mask = await open_mask(api, user, holder, "zusammenfassen")
        info = await api.get_action("zusammenfassen")
        with user.client:
            await mask.picker.open(info, "collatz")
            await mask.picker._family("project")
        await see(user, "CLAUDE.md")
        reasons = " ".join(described(user).values())
        assert "Projektwissen" in reasons  # CLAUDE.md, locked by the service
        with user.client:
            await mask.picker._family("run")
        await see(user, "Läuft noch")
        assert RUNNING in " ".join(described(user).values())
        with user.client:
            await mask.picker._open_run("r1")
        await see(user, "Ganzer Run")
        reasons = " ".join(described(user).values())
        for reason in (SEALED, "Der Secret-Scan fand", "arr runs scan r1"):
            assert reason in reasons, reason
        locked = [
            n for n in elements(user) if n.tag == "input" and "disabled" in n.props
        ]  # locked boxes can't be ticked: the picker keeps nothing for them
        assert locked and mask.picker.chosen == {}
        check_escaped(user)
        mask.picker.close()
        with user.client:
            await mask.start()
        await see(user, "Nicht kopiert aus")
        html = check_escaped(user)
        assert "2 Dateien" in html and "Link " in html


def check_escaped(user: Any) -> str:
    """Hostile text reaches the page only as text: no tag, no attribute, no line break, no
    bidi control; quotes only escaped in attributes."""
    html = page_html(user)
    assert "<script" not in html and "\u202e" not in html
    assert "zwei" in html and "⏎" in html  # the line break is made visible
    for node in elements(user):
        for key, value in node.props.items():
            text = str(value)
            assert "<script" not in text and "\u202e" not in text, key
            assert key == "innerHTML" or "\n" not in text, key  # attributes: one line
            if key in ("title", "aria-label", "id", "aria-describedby"):
                assert '"' not in text or "&quot;" in text, (key, text)
        content = str(getattr(node, "content", "") or "")
        for attrs in re.findall(r"<[a-z0-9]+([^>]*)>", content):
            assert "script" not in attrs and "alert" not in attrs, attrs
    return html


# --- A8: the newest check counts, text waits for a pause ---------------------------------------


async def test_only_the_newest_check_counts_and_start_does_not_wait(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-pruefen")
        async def page() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-pruefen")
        mask = await open_mask(api, user, holder, "pruefen")
        real = api.preview_action_start
        gates: list[asyncio.Event] = []
        seen: list[str] = []

        async def delayed(request: Any) -> ActionStartPreview:
            gate = asyncio.Event()
            gates.append(gate)
            seen.append(request.name)
            await gate.wait()
            if request.name == "alt":
                return ActionStartPreview(issues=[FieldIssue(path="name", message="ALT")])
            return await real(request)

        monkeypatch.setattr(api, "preview_action_start", delayed)
        with user.client:
            mask.texts["name"] = "alt"
            old = asyncio.create_task(mask.check())
            await until(lambda: len(gates) == 1)
            mask.texts["name"] = "neu"
            new = asyncio.create_task(mask.check())
            await until(lambda: len(gates) == 2)
            gates[1].set()
            await new
            gates[0].set()  # the older answer arrives last
            await old
        assert mask.issues == [] and "ALT" not in page_html(user)
        # „Start“ does not wait for an old check and shows the request in the mask now
        with user.client:
            mask.texts["name"] = "alt"
            old = asyncio.create_task(mask.check())
            await until(lambda: len(gates) == 3)
            mask.texts["name"] = "jetzt"
            start = asyncio.create_task(mask.start())
            await until(lambda: len(gates) == 4)
            gates[3].set()
            shown = await start
            gates[2].set()
            await old
        assert shown is not None and shown.ok and mask.preview_request is not None
        assert mask.preview_request.name == "jetzt" and mask.issues == []
        assert "Das wird gestartet" in page_html(user) and "ALT" not in page_html(user)


async def test_text_fields_wait_for_a_pause_choices_check_at_once(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert mask_module.CHECK_DELAY == 0.5  # docs/08 K7
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-pause")
        async def page() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-pause")
        mask = await open_mask(api, user, holder, "pruefen")
        real = api.preview_action_start
        calls: list[Any] = []

        async def counting(request: Any) -> ActionStartPreview:
            calls.append(request)
            return await real(request)

        pauses: list[asyncio.Event] = []

        async def pause() -> None:
            gate = asyncio.Event()
            pauses.append(gate)
            await gate.wait()

        monkeypatch.setattr(api, "preview_action_start", counting)
        monkeypatch.setattr(mask, "_pause", pause)
        field = user.find(marker="field-name")
        for text in ("L", "Le", "Lemma"):
            field.trigger("input", text)
        await until(lambda: len(pauses) == 3)
        assert calls == []  # nothing while you type
        for gate in pauses:
            gate.set()
        await until(lambda: calls)
        await asyncio.sleep(0)  # let the two older waits end
        assert [c.name for c in calls] == ["Lemma"]
        one(user, "field-start_folder").trigger("change", StartFolder.PROJECT.value)
        await until(lambda: len(calls) == 2)  # a choice: at once, no pause
        assert calls[-1].start_folder is StartFolder.PROJECT


# --- A9: B14, no prototype line, „Jetzt starten“ with sample data ----------------------------


async def test_the_transcripts_box_names_its_reason_only_when_drawn(api: MockApi) -> None:
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-b14")
        async def page() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-b14")
        mask = await open_mask(api, user, holder, "zusammenfassen")
        runs = await api.list_input_sources("collatz", InputKind.RUN)
        ended = next(r for r in runs if r.selectable)
        whole = (await api.list_input_sources("collatz", InputKind.RUN, ended.run_id))[0]
        for action, drawn in (("zusammenfassen", True), ("pruefen", False)):
            with user.client:
                await mask.picker.open(await api.get_action(action), "collatz")
                mask.picker.family = "run"
                await mask.picker._open_run(ended.run_id)
            await see(user, "mit Protokollen")
            [box] = [n for n in elements(user) if n.props.get("type") == "checkbox"
                     and "mit Protokollen" in page_html_of(n)]  # fmt: skip
            ref = box.props.get("aria-describedby")
            if drawn:
                assert ref == f"sub-{zlib.crc32(source_key(whole).encode()):08x}-why"
                assert "Erst den ganzen Run wählen." in described(user)[ref]
            else:
                assert ref is None and "Erst den ganzen Run wählen." not in page_html(user)


def page_html_of(node: Element) -> str:
    parent = node.parent_slot.parent if node.parent_slot else node
    return " ".join(str(getattr(n, "content", "") or "") for n in _walk(parent))


async def test_no_prototype_line_and_jetzt_starten_with_sample_data(api: MockApi) -> None:
    before = set(api.state.runs)
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "✓ Bereit.")
        one(user, "action-start-go").click()
        html = await see(user, "Das wird gestartet")
        for old in ("Prototyp", "nichts gestartet", "wird nicht angelegt", "würde gestartet"):
            assert old not in html, old
        one(user, "action-launch").click()
        new = await until(lambda: set(api.state.runs) - before)
        [run_id] = new
        await until(lambda: user.back_history[-1] == f"/runs/{run_id}")
    assert api.state.runs[run_id].action == "pruefen"


# --- A10: „Wiederholen“ of an action run -------------------------------------------------------


async def test_repeat_of_an_action_run_opens_the_mask_of_its_action(wf: Path) -> None:  # noqa: F811
    async with action_user(wf) as (user, api):
        started = await api.start_action_run(request(decider="user"))
        await scanned(api, started.run_id, wf)
        run = (await api.get_run(started.run_id)).run
        assert run.action == "pruefen" and run.skill == "pruefen"
        href = 'href="/actions/pruefen?start=1"'
        for page in ("/runs", f"/runs/{run.id}", f"/runs/{run.id}?ansicht=eingaben"):
            await user.open(page)
            await see(user, href)
            assert f"/neuer-run?wie={run.id}" not in page_html(user), page
        await see(user, "öffnet die Maske der Action „pruefen“")


async def test_repeat_of_other_runs_opens_neuer_run(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/runs")
        html = await see(user, "/neuer-run?wie=")
        assert "?start=1" not in html
        run_id = next(iter(api.state.runs))
        await user.open(f"/runs/{run_id}")
        await see(user, f"/neuer-run?wie={run_id}")
