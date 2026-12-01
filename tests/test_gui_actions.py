"""Page „Actions“ and the mask „Action starten“ with the NiceGUI user simulation (prototype,
research-docs/11 §3.5, Auftrag W4c-01 A1–A13). Behaviour in a real browser (overlay over the
page, Esc, focus) was checked in the built-in browser; see the report."""

import asyncio
from collections.abc import Iterator
from html.parser import HTMLParser
from typing import Any

import pytest
from nicegui import ElementFilter, ui
from nicegui.element import Element
from nicegui.testing.user import User
from nicegui.testing.user_interaction import UserInteraction
from test_gui import gui_user

from arr.models import Decider, Effort, Provider
from arr.service.api_models import (
    ActionStartRequest,
    InputKind,
    SaveActionFileRequest,
    StartFolder,
)
from arr.service.gui.components.action_start import PARAMS, ActionStartMask, start_defaults
from arr.service.gui.layout import NAV
from arr.service.mock_actions import HOSTILE_FILE, HOSTILE_SUBMISSION
from arr.service.mock_api import MockApi

HOSTILE_MARKS = ("<script>alert", "<img src=x", "\x1b", "\x07")


def _walk(element: Element) -> Iterator[Element]:
    yield element
    for slot in element.slots.values():
        for child in slot.children:
            yield from _walk(child)


def page_html(user: User) -> str:
    """All HTML and text of the page, with the `data-*` and `value` props of elements."""
    with user.client:
        parts = []
        for node in _walk(user.client.layout):
            for value in (getattr(node, "content", None), getattr(node, "text", None)):
                if isinstance(value, str) and value:
                    parts.append(value)
            for key, value in node.props.items():
                if key.startswith(("data-", "aria-")) or key == "value":
                    parts.append(f'{key}="{value}"')
        return "\n".join(parts)


async def see(user: User, text: str, retries: int = 60) -> str:
    html = ""
    for _ in range(retries):
        html = page_html(user)
        if text in html:
            return html
        await asyncio.sleep(0.05)
    raise AssertionError(f"„{text}“ not on the page:\n{html[:4000]}")


def one(user: User, marker: str, index: int = 0) -> UserInteraction:
    """The `index`-th element with `marker` (user.find acts on all of them)."""
    with user.client:
        elements = list(ElementFilter(marker=marker))
    assert len(elements) > index, f"{marker}: {len(elements)} found"
    return UserInteraction(user, {elements[index]}, None)


def values(user: User) -> dict[str, Any]:
    """`id` → value of the native fields of the page (checkboxes: checked)."""
    out: dict[str, Any] = {}
    with user.client:
        for node in _walk(user.client.layout):
            ident = str(node.props.get("id", ""))
            if node.tag in ("input", "select", "textarea") and ident.startswith("in-"):
                key = ident.rsplit("-", 1)[0] if ident.rsplit("-", 1)[-1].isdigit() else ident
                if node.props.get("type") == "checkbox":
                    out[key] = "checked" in node.props
                else:
                    out[key] = node.props.get("value")
    return out


def assert_escaped(html: str) -> None:
    for mark in HOSTILE_MARKS:
        assert mark not in html, mark


@pytest.fixture
def api() -> MockApi:
    return MockApi()


# --- A1, A2: navigation, list, overview ----------------------------------------------------------


def test_actions_follow_skills_in_the_navigation() -> None:
    keys = [entry[0] if entry else None for entry in NAV]
    assert keys.index("actions") == keys.index("skills") + 1


async def test_page_lists_actions_and_shows_the_overview(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions")
        html = await see(user, "beweis-schreiben")
        assert (
            'href="/actions" class="active" aria-current="page"'
            in html.replace(
                '<a href="/actions" class="active" aria-current="page">',
                'href="/actions" class="active" aria-current="page"',
            )
            or '<a href="/actions" class="active"' in html
        )
        for name in ["pruefen", "zusammenfassen", "ideen", "bewerten", "weiter-oder-stopp"]:
            assert f'href="/actions/{name}"' in html
        assert 'aria-label="gegenlesen, ungültig"' in html  # „⚠ 1“ in the list
        await user.open("/actions/beweis-schreiben")
        html = await see(user, "Turns ohne Abgabe")
        for text in [
            "Aus Notizen einen vollständigen Beweis in LaTeX schreiben",
            "Artefakt (artifact), benannt „beweis“",
            '<span class="tag">Datei</span>',
            '<span class="tag">Ordner</span>',
            'href="/skills/sympy-check"',
            "3 Turns, dann fragt arr einmal nach",
            "<code>beweis.tex</code>",  # the task, set as Markdown
            'data-tex="n \\equiv 3 \\pmod{16}"',
        ]:
            assert text in html, text
        await user.open("/actions/weiter-oder-stopp")
        html = await see(user, "Entscheidung (decision), Wahl aus weiter, ueberarbeiten, stopp")
        assert "geprüft" in html


async def test_unknown_action_empty_and_error_states(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/gibt-es-nicht")
        await see(user, "Action „gibt-es-nicht“ nicht gefunden.")
        await user.open("/actions?zustand=leer")
        await see(user, "Noch keine Actions")
        await user.should_see(marker="new-action")
        await user.open("/actions?zustand=fehler")
        html = await see(user, "Der Ordner actions/ ist nicht lesbar.")
        assert 'data-state="fehler"' in html


# --- A3, A4, A5: file, check, new action ----------------------------------------------------------


async def test_the_whole_file_is_edited_saved_and_checked(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/ideen?tab=datei")
        html = await see(user, "actions/ideen.md")
        assert "name: ideen" in html and "submission: { format: list }" in html
        area = user.find(marker="editor-text")
        text = (await api.get_action_file("ideen")).content.replace("format: list", "format: liste")
        area.trigger("input", text)
        user.find(marker="editor-save").click()
        html = await see(user, "aber ungültig: 1 Fehler")
        assert "Unbekanntes Format „liste“. Meintest du „list“?" in html
        assert "ideen.md, Zeile 4" in html  # jumps to the line
        assert 'aria-describedby="action-blocked"' in html  # „Action starten“ locked, with reason
        assert "Die Action lässt sich speichern, aber erst nach der Korrektur starten." in html
        assert (await api.get_action_file("ideen")).content == text  # saved although invalid
        # discarding asks first
        area.trigger("input", "verworfen")
        user.find(marker="editor-discard").click()
        await see(user, "Änderungen an ideen.md verwerfen?")
        with user.client:
            [confirm] = [n for n in _walk(user.client.layout) if "dialog-confirm" in n._markers]
        UserInteraction(user, {confirm}, None).click()
        await see(user, "Änderungen verworfen.")
        # changed outside: never overwritten
        file = await api.get_action_file("ideen")
        await api.save_action_file(
            "ideen", SaveActionFileRequest(content=GOOD_IDEEN, version=file.version)
        )
        area.trigger("input", text + "\nmein Text")
        user.find(marker="editor-save").click()
        html = await see(user, "ideen.md wurde außerhalb geändert.")
        assert "dein Text steht noch im Editor" in html
        assert (await api.get_action_file("ideen")).content == GOOD_IDEEN
        user.find(marker="editor-reload").click()
        await see(user, "Änderungen an ideen.md verwerfen und neu laden?")
        with user.client:
            confirm = [n for n in _walk(user.client.layout) if "dialog-confirm" in n._markers]
        UserInteraction(user, set(confirm), None).click()
        html = await see(user, "Neu geladen. Du siehst den gespeicherten Stand.")
        assert "description: Ideen sammeln" in html  # the text of the reloaded file
        assert 'aria-label="ideen, ungültig"' not in html  # list and head follow the reload
        assert "geprüft" in html


GOOD_IDEEN = """---
name: ideen
description: Ideen sammeln
submission: { format: list }
---
Sammle Ideen.
"""


async def test_an_invalid_action_cannot_be_started(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/gegenlesen?start=1")
        html = await see(user, "Unbekannter Schlüssel „inptus“. Meintest du „inputs“?")
        assert 'aria-describedby="action-blocked"' in html
        assert "Vorschau: das würde gestartet" not in html
        assert 'data-param="action"' not in html  # the mask did not open


async def test_new_action_creates_a_valid_file(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions")
        await see(user, "＋ Neue Action")
        one(user, "new-action").click()
        await see(user, "Action anlegen")
        user.find(marker="field-action-name").trigger("input", "lemma-pruefen")
        user.find(marker="field-action-description").trigger("input", "Lemma 3 prüfen")
        user.find(marker="form-confirm").click()
        for _ in range(60):
            if "lemma-pruefen" in api.state.action_texts:
                break
            await asyncio.sleep(0.05)
        action = await api.get_action("lemma-pruefen")
        assert action.valid and action.description == "Lemma 3 prüfen"
        one(user, "new-action").click()
        user.find(marker="field-action-name").trigger("input", "Lemma")
        user.find(marker="form-confirm").click()
        await see(user, "Ungültiger Name „Lemma“.")


# --- A6, A8, A10, A11: the mask on the page ---------------------------------------------------


def params_in_page(user: User) -> list[str]:
    with user.client:
        return [
            str(n.props["data-param"]) for n in _walk(user.client.layout) if "data-param" in n.props
        ]


async def test_mask_has_the_19_parameters_with_their_standards(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "Action starten · pruefen")
        assert params_in_page(user) == [key for _nr, key, _label in PARAMS]
        assert len(PARAMS) == 19 and [nr for nr, _k, _l in PARAMS] == list(range(1, 20))
        for _nr, _key, label in PARAMS:
            assert label in html, label
        got = values(user)
        assert got == {
            "in-project": "collatz",
            "in-name": "",
            "in-addition": "",
            "in-start_folder": "empty",
            "in-project-knowledge": False,
            "in-provider": "claude",
            "in-model": "claude-opus-5-5",
            "in-auth": "max-privat",
            "in-effort": "high",
            "in-skill-sympy-check": True,  # from the action
            "in-skill-latex-writeup": False,
            "in-tool-shell": True,
            "in-tool-web": False,
            "in-compact_at": "60",
            "in-wall_time_s": "2 h",
            "in-turns_per_agent": "40",
            "in-budget_usd": "20 $",
            "in-decider": "gatekeeper_then_user",
            "in-approval_timeout_s": "20 min",
        }
        # shown only, from the action
        for text in ["Aus der Action, nur gezeigt", "Gutachten (review)", "Datei, Abgabe"]:
            assert text in html, text
        assert "✓ Keine Abweichungen von deinen Standards" in html


async def test_start_without_addition_shows_the_preview_and_never_starts(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    async def counting(run_input: Any) -> None:
        calls.append(run_input)

    monkeypatch.setattr(api, "start_run", counting)
    runs_before = set(api.state.runs)
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        await see(user, "✓ Bereit.")
        user.find(marker="action-start-go").click()
        html = await see(user, "Vorschau: das würde gestartet")
        for text in [
            "Prototyp: Es wird nichts gestartet.",
            "Startordner",
            "leer: nur die Eingaben unter inputs/",
            "Kontextdatei (Gliederung)",
            "Wer du bist",
            "Kein Zusatz: die Action läuft nur mit ihrem Auftrag.",
            "Prüfe die Fassung des Beweises",
            "Modell: claude-opus-5-5",
            "Laufzeit: 2 h",
            "Entscheider für Berechtigungen: Aufsichts-Agent, bei Zweifel du, Frist 20 min",
        ]:
            assert text in html, text
        # a deviation, an addition, then start again
        one(user, "tool-web").trigger("change", True)
        html = await see(user, "1 Abweichung von deinen Standards")  # Nacharbeit 6
        assert "1 Abweichungen" not in html
        field = user.find(marker="field-addition")
        field.trigger("input", "Nur Lemma 3.")
        field.trigger("change", "Nur Lemma 3.")
        user.find(marker="action-start-go").click()
        html = await see(user, "Werkzeuge: Terminal an, Web an")
        assert '<div class="prose small act-addition"><p>Nur Lemma 3.</p>' in html
    assert calls == [] and set(api.state.runs) == runs_before


async def test_unreadable_values_stand_at_their_field_and_lock_start(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        await see(user, "✓ Bereit.")
        field = user.find(marker="field-budget_usd")
        field.trigger("input", "viel")
        field.trigger("change", "viel")
        html = await see(user, "Gib einen Betrag an, z. B. 20 $.")
        assert "Start gesperrt" in html
        with user.client:
            [go] = list(ElementFilter(marker="action-start-go"))
        assert "disabled" in go.props
        field.trigger("input", "2000 $")  # readable, but above the limit of the check
        field.trigger("change", "2000 $")
        await see(user, "Das Budget muss über 0 $")


# --- A9, A11, A12: the mask on its own, with the input selection ------------------------------


async def test_the_mask_works_without_the_actions_page(api: MockApi) -> None:
    """A12: built on a page of its own from an action and standards; it gives a request."""
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/nur-maske")
        async def only_mask() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/nur-maske")
        mask = holder["mask"]
        action = await api.get_action("zusammenfassen")
        settings = await api.get_workfolder_settings()
        defaults = start_defaults(action, settings, "collatz")
        with user.client:
            await mask.open(action, defaults)
        request = mask.request()
        assert isinstance(request, ActionStartRequest)
        assert request.model_dump() == defaults.model_dump()
        assert request.start_folder is StartFolder.EMPTY and request.addition == ""
        assert (request.provider, request.effort) == (Provider.CLAUDE, Effort.HIGH)
        assert request.decider is Decider.GATEKEEPER_THEN_USER
        assert request.approval_timeout_s == 20 * 60 and request.compact_at == 60

        # the picker offers only kinds of the action and only ended runs
        picker = mask.picker
        with user.client:
            await picker.open(action, "collatz")
        html = await see(user, "Run, Phase, Kanal, Protokoll")  # opens where the action takes
        assert 'aria-selected="true"' in html.split("Aus einem Run")[0].split("Aus dem Projekt")[1]
        with user.client:
            await picker._family("project")
        html = await see(user, "Diese Action nimmt keine Dateien.")
        assert "Diese Action nimmt keine Ordner." in html
        assert "arr kopiert die Eingaben beim Start in den Startordner" in html
        assert_escaped(html)
        assert "&lt;img src=x onerror=alert(1)&gt;�[31m ⏎ alt.md" in html
        with user.client:
            await picker._family("run")
        html = await see(user, "Quelle kann nur ein beendeter Run sein.")
        runs = await api.list_input_sources("collatz", InputKind.RUN)
        ended = next(r for r in runs if r.selectable)
        with user.client:
            await picker._open_run(ended.run_id)
        html = await see(user, "Protokolle")
        assert "mit Protokollen (Standard aus)" in html
        assert "Diese Action nimmt keine" not in html.split("Abgaben")[0]  # whole run allowed
        assert "Diese Action nimmt keine Abgaben." in html  # zusammenfassen: no submissions
        assert_escaped(html)
        assert "&lt;script&gt;alert(&#x27;abgabe&#x27;)&lt;/script&gt;� ⏎ Kurzfassung" in html

        # choose the whole run with transcripts and a channel, take them over
        whole = (await api.list_input_sources("collatz", InputKind.RUN, ended.run_id))[0]
        channel = (await api.list_input_sources("collatz", InputKind.CHANNEL, ended.run_id))[0]
        with user.client:
            picker._toggle(whole, True)
            picker._with_transcripts(whole, True)
            picker._toggle(channel, True)
            await picker._take()
        request = mask.request()
        assert request is not None
        assert [(i.kind, i.with_transcripts) for i in request.inputs] == [
            (InputKind.RUN, True),
            (InputKind.CHANNEL, False),
        ]
        with user.client:
            preview = await mask.start()
        assert preview is not None and preview.ok
        assert [p.target.split("-")[1] for p in preview.inputs] == ["run", "channel"]
        assert "mit Protokollen" in preview.inputs[0].source
        html = await see(user, "Vorschau: das würde gestartet")
        assert "inputs/01-run-ganzer-run" in html


async def test_hostile_names_reach_the_mask_and_the_preview_only_escaped(api: MockApi) -> None:
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-feindlich")
        async def hostile() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-feindlich")
        mask = holder["mask"]
        action = await api.get_action("pruefen")
        defaults = start_defaults(action, await api.get_workfolder_settings(), "collatz")
        with user.client:
            await mask.open(action, defaults)
            await mask.picker.open(action, "collatz")
        tree = await api.list_input_sources("collatz", InputKind.FILE)
        bad_file = next(f for folder in tree for f in folder.children if f.label == HOSTILE_FILE)
        runs = await api.list_input_sources("collatz", InputKind.RUN)
        ended = next(r for r in runs if r.selectable)
        subs = await api.list_input_sources("collatz", InputKind.SUBMISSION, ended.run_id)
        bad_sub = next(s for s in subs if HOSTILE_SUBMISSION in (s.detail or ""))
        with user.client:
            mask.picker._toggle(bad_file, True)
            mask.picker.run_label = "<b>Run</b>\nmit\x1bZeichen"
            mask.picker._toggle(bad_sub, True)
            await mask.picker._take()
            preview = await mask.start()
        assert preview is not None and preview.ok
        html = await see(user, "Vorschau: das würde gestartet")
        assert_escaped(html)
        assert "<b>Run</b>" not in html
        assert "&lt;b&gt;Run&lt;/b&gt; ⏎ mit�Zeichen" in html
        assert "inputs/01-file-img-src-x-onerror-alert-1-31m-alt.md/" in html


# --- Nacharbeit W4c-01.1: escaping exactly once, hostile names, linked boxes, invalid skills ---


class _Visible(HTMLParser):
    """Visible text and start tags of HTML, as a browser reads them."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def visible(user: User) -> tuple[str, list[str]]:
    """The visible text (one string) and the start tags of all HTML of the page."""
    parser = _Visible()
    with user.client:
        for node in _walk(user.client.layout):
            content = getattr(node, "content", None)
            if isinstance(content, str) and content:
                parser.feed(content + "\n")
            text = getattr(node, "text", None)
            if isinstance(text, str) and text:
                parser.text.append(text + "\n")
    parser.close()
    return "".join(parser.text), parser.tags


async def open_mask(api: MockApi, user: User, holder: dict, action: str) -> ActionStartMask:
    mask = holder["mask"]
    info = await api.get_action(action)
    defaults = start_defaults(info, await api.get_workfolder_settings(), "collatz")
    with user.client:
        await mask.open(info, defaults)
    return mask


def poison(api: MockApi, run_id: str, name: str, channel: str, agent: str) -> None:
    """Give an ended run a hostile name, one hostile channel and one hostile agent."""
    run = api._detail(run_id)
    run.name = name
    old_channel = next(iter(run.channels))
    ch = run.channels.pop(old_channel)
    ch.info = ch.info.model_copy(update={"name": channel})
    run.channels[channel] = ch
    old_agent = next(iter(run.agents))
    run.agents[agent] = run.agents.pop(old_agent)


AMP_NAME = "Lemma 3 & 4 <b>x</b> 'q' \"d\""


async def test_names_are_escaped_exactly_once_in_picker_and_mask(api: MockApi) -> None:
    """Nacharbeit 2: what you see is the name itself, never `&amp;` or `&lt;`."""
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    ended = next(r for r in runs if r.selectable)
    poison(api, ended.run_id or "", AMP_NAME, "kanal & <i>co</i>", 'agent-"1"')
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-amp")
        async def amp() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-amp")
        mask = await open_mask(api, user, holder, "zusammenfassen")
        picker = mask.picker
        with user.client:
            await picker.open(await api.get_action("zusammenfassen"), "collatz")
        await see(user, "Lemma 3")
        text, tags = visible(user)
        assert AMP_NAME in text  # the run list (a button)
        assert "&amp;" not in text and "&lt;" not in text and "&#x27;" not in text
        assert "i" not in tags  # „<b>x</b>“ above is text, our own bold tags stay
        with user.client:
            await picker._open_run(ended.run_id)
        await see(user, "Protokolle")
        text, tags = visible(user)
        assert AMP_NAME in text  # heading of the run
        assert "#kanal & <i>co</i>" in text and 'Protokoll von agent-"1"' in text
        assert "&amp;" not in text and "i" not in tags
        channel = next(
            c
            for c in await api.list_input_sources("collatz", InputKind.CHANNEL, ended.run_id)
            if c.part == "kanal & <i>co</i>"
        )
        with user.client:
            picker._toggle(channel, True)
            await picker._take()
            preview = await mask.start()
        assert preview is not None and preview.ok
        await see(user, "Vorschau: das würde gestartet")
        text, tags = visible(user)
        assert f"#kanal & <i>co</i> · Run „{AMP_NAME}“" in text  # the line in the mask
        assert f"#kanal & <i>co</i> aus Run „{AMP_NAME}“" in text  # the source in the preview
        assert "&amp;" not in text and "i" not in tags


async def test_hostile_channel_agent_and_run_names_render_as_text(api: MockApi) -> None:
    """Nacharbeit 4: markup, control characters and line breaks in names of channels, agents
    and runs, checked with an HTML parser."""
    runs = await api.list_input_sources("collatz", InputKind.RUN)
    ended = next(r for r in runs if r.selectable)
    bad_run = "<script>alert('run')</script>\x1b[2J\nzweite Zeile"
    bad_channel = "<img src=x onerror=alert(1)>\x07\nkanal"
    bad_agent = "<svg onload=alert(2)>\x00agent"
    poison(api, ended.run_id or "", bad_run, bad_channel, bad_agent)
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-boese")
        async def evil() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-boese")
        mask = await open_mask(api, user, holder, "zusammenfassen")
        with user.client:
            await mask.picker.open(await api.get_action("zusammenfassen"), "collatz")
            await mask.picker._open_run(ended.run_id)
        await see(user, "Protokolle")
        text, tags = visible(user)
        assert not {"script", "img", "svg"} & set(tags)
        shown_run = "<script>alert('run')</script>�[2J ⏎ zweite Zeile"
        assert shown_run in text
        assert "#<img src=x onerror=alert(1)>� ⏎ kanal" in text
        assert "Protokoll von <svg onload=alert(2)>�agent" in text
        assert not any(ch in text for ch in "\x00\x07\x1b")
        parts = {
            kind: await api.list_input_sources("collatz", kind, ended.run_id)
            for kind in (InputKind.CHANNEL, InputKind.TRANSCRIPT, InputKind.RUN)
        }
        with user.client:
            mask.picker._toggle(parts[InputKind.RUN][0], True)
            mask.picker._toggle(
                next(c for c in parts[InputKind.CHANNEL] if c.part == bad_channel), True
            )
            mask.picker._toggle(
                next(t for t in parts[InputKind.TRANSCRIPT] if t.part == bad_agent), True
            )
            await mask.picker._take()
            preview = await mask.start()
        assert preview is not None and preview.ok
        await see(user, "Vorschau: das würde gestartet")
        text, tags = visible(user)
        assert not {"script", "img", "svg"} & set(tags)
        assert shown_run in text and not any(ch in text for ch in "\x00\x07\x1b")


async def test_with_transcripts_follows_the_whole_run(api: MockApi) -> None:
    """Nacharbeit 5: „mit Protokollen“ only with the whole run chosen, and gone with it."""
    holder: dict[str, ActionStartMask] = {}
    async with gui_user(api) as user:

        @ui.page("/maske-protokolle")
        async def logs() -> None:
            holder["mask"] = ActionStartMask(api)

        await user.open("/maske-protokolle")
        mask = await open_mask(api, user, holder, "zusammenfassen")
        picker = mask.picker
        runs = await api.list_input_sources("collatz", InputKind.RUN)
        ended = next(r for r in runs if r.selectable)
        with user.client:
            await picker.open(await api.get_action("zusammenfassen"), "collatz")
            await picker._open_run(ended.run_id)
        whole = (await api.list_input_sources("collatz", InputKind.RUN, ended.run_id))[0]

        def box() -> Element:
            with user.client:
                [element] = list(ElementFilter(marker="pick-with-transcripts"))
            return element

        await see(user, "Erst den ganzen Run wählen.")
        assert "disabled" in box().props and "checked" not in box().props
        with user.client:
            picker._with_transcripts(whole, True)  # locked: nothing is chosen silently
        assert picker.chosen == {}
        with user.client:
            picker._toggle(whole, True)
        assert "disabled" not in box().props
        UserInteraction(user, {box()}, None).trigger("change", True)  # as the browser sends it
        assert "checked" in box().props
        assert [i.with_transcripts for i in picker.chosen.values()] == [True]
        with user.client:
            picker._toggle(whole, False)
        assert picker.chosen == {}
        assert "disabled" in box().props and "checked" not in box().props
        with user.client:
            picker._toggle(whole, True)  # chosen again: transcripts start off
        assert "checked" not in box().props
        assert [i.with_transcripts for i in picker.chosen.values()] == [False]


async def test_an_invalid_skill_is_visible_but_locked(api: MockApi) -> None:
    """Nacharbeit 8: `latex-writeup` cannot be ticked; the reason stands next to it."""
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "Ungültig: behebe ihn unter")
        with user.client:
            [box] = [
                n
                for n in _walk(user.client.layout)
                if n.props.get("id") == "in-skill-latex-writeup"
            ]
            [ok] = [
                n for n in _walk(user.client.layout) if n.props.get("id") == "in-skill-sympy-check"
            ]
        assert "disabled" in box.props and box.props.get("aria-describedby")
        assert "disabled" not in ok.props
        assert 'href="/skills/latex-writeup"' in html


async def test_a_broken_skill_of_the_action_does_not_block_the_start(api: MockApi) -> None:
    """Entscheidung 14 (B12): the action names `latex-writeup` (broken in the mock). The check
    names it with line and sentence, the mask shows it unchecked and locked with the way out,
    and the start (preview) works without it."""
    file = await api.get_action_file("pruefen")
    text = file.content.replace("[sympy-check]", "[sympy-check, latex-writeup]")
    saved = await api.save_action_file(
        "pruefen", SaveActionFileRequest(content=text, version=file.version)
    )
    assert saved.action.valid
    [hint] = saved.action.issues
    assert hint.line == 6 and "„latex-writeup“ ist ungültig" in hint.message
    async with gui_user(api) as user:
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "„latex-writeup“ fehlt oder ist ungültig")
        assert "Repariere ihn unter" in html and "nimm ihn aus der Action" in html
        with user.client:
            [box] = [
                n
                for n in _walk(user.client.layout)
                if n.props.get("id") == "in-skill-latex-writeup"
            ]
        assert "disabled" in box.props and "checked" not in box.props
        await see(user, "✓ Bereit.")
        user.find(marker="action-start-go").click()
        html = await see(user, "Vorschau: das würde gestartet")
        start = html.index('data-mark="preview"')
        preview = html[start : html.index("</section>", start)]
        assert "Skills: sympy-check" in preview and "latex-writeup" not in preview


async def test_the_list_counts_only_errors_not_hints(api: MockApi) -> None:
    """B6 of W4c-03: one error and one hint give „⚠ 1“."""
    file = await api.get_action_file("pruefen")
    text = file.content.replace("[sympy-check]", "[sympy-check, latex-writeup]").replace(
        "turns: 1", "turns: 0"
    )
    saved = await api.save_action_file(
        "pruefen", SaveActionFileRequest(content=text, version=file.version)
    )
    assert len(saved.action.issues) == 2 and not saved.action.valid
    async with gui_user(api) as user:
        await user.open("/actions/pruefen")
        html = await see(user, 'aria-label="pruefen, ungültig"')
        start = html.index('aria-label="pruefen, ungültig"')
        item = html[start : html.index("</a>", start)]
        assert "warning</span>1</span>" in item
        assert "1 Fehler" in html
