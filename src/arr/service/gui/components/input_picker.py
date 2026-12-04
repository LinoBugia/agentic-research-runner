"""Selection of the inputs of an action start (research-docs/11 §4.2, Auftrag W4c-01 §6.6,
W4c-05 §6.2).

Two families: from the project (the tree of the chosen project, one level at a time: a folder
loads its entries when you open it; several files at once, or a folder) and from a run (first
the run, then the part: whole run, phase, submission, channel, transcript; „mit Protokollen“
only for a whole run, off by default). Kinds the action does not take stay visible but locked,
with the reason „Diese Action nimmt keine …“. Entries the service locks (a running run, a run
without a secret scan, a part with a finding, a whole run with sealed submissions, the
project's `CLAUDE.md`) stay visible but locked, with the service's reason. A level that ends
at the service's limit (`MAX_LISTED`) says that not everything is shown; an error while
loading a level or a run is a sentence in its place, the rest stays usable.

A native modal dialog above the start mask; Esc closes only the picker. Names of files, runs,
channels, agents and summaries of submissions may be text of agents: they reach the page only
escaped, with control characters and line breaks made visible (`shown`).
"""

import itertools
import logging
import re
import zlib
from collections.abc import Callable
from typing import Any

from nicegui import ui

from arr.runs import action_start as start_rules
from arr.service.api_client import ApiClient
from arr.service.api_models import ActionInfo, ActionInput, ApiException, InputKind, InputSource
from arr.service.gui import format as fmt
from arr.service.gui.components.action_words import KIND_WORD
from arr.service.gui.components.base import button, esc, raw, set_disabled
from arr.service.gui.components.form import checkbox
from arr.service.gui.components.overlay import use_actions_css

KIND_PLURAL = {
    InputKind.FILE: "Dateien",
    InputKind.FOLDER: "Ordner",
    InputKind.RUN: "ganzen Runs",
    InputKind.PHASE: "Phasen",
    InputKind.SUBMISSION: "Abgaben",
    InputKind.CHANNEL: "Kanäle",
    InputKind.TRANSCRIPT: "Protokolle",
}
RUN_PARTS = [
    (InputKind.RUN, "Ganzer Run"),
    (InputKind.PHASE, "Phasen"),
    (InputKind.SUBMISSION, "Abgaben"),
    (InputKind.CHANNEL, "Kanäle"),
    (InputKind.TRANSCRIPT, "Protokolle"),
]
HINT = (
    "arr kopiert die Eingaben beim Start in den Startordner des Agenten (inputs/). Text aus "
    "einem Run ist Text von Agenten: Der Auftrag kennzeichnet ihn als Daten, nicht als "
    "Anweisung."
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
"""Control characters and the bidi controls that reorder text (shown as „�“)."""
_ids = itertools.count(1)

AddHandler = Callable[[list[ActionInput]], Any]
log = logging.getLogger(__name__)


def one_line(text: str | None) -> str:
    """Text of agents as one line, not yet escaped: line breaks as „⏎“, control characters as
    „�“. For building blocks that escape themselves (`button`, `checkbox`)."""
    value = (text or "").replace("\r\n", "\n").replace("\n", " ⏎ ").replace("\t", " ")
    return _CONTROL.sub("�", value)


def shown(text: str | None) -> str:
    """Text of agents as one escaped line, for HTML of our own (`raw`)."""
    return esc(one_line(text))


def not_taken(kind: InputKind) -> str:
    """The reason for a kind the action does not take."""
    return f"Diese Action nimmt keine {KIND_PLURAL[kind]}."


def size_text(size: int | None) -> str:
    """„12 kB“, empty when unknown."""
    return fmt.size(size) if size is not None else ""


def source_key(item: ActionInput | InputSource) -> str:
    """Identity of a source, so the same one is not taken twice."""
    return f"{item.kind.value}|{item.path or ''}|{item.run_id or ''}|{item.part or ''}"


class InputPicker:
    """The dialog; build once (inside the start mask), `open()` for an action and project."""

    def __init__(self, api: ApiClient, on_add: AddHandler) -> None:
        self.api = api
        self.on_add = on_add
        use_actions_css()
        self.id = f"input-picker-{next(_ids)}"
        self.heading_id = f"{self.id}-h"
        self.action: ActionInfo | None = None
        self.project = ""
        self.family = "project"
        self.run_id: str | None = None
        self.run_label = ""
        self.sub_boxes: dict[str, ui.element] = {}
        self.levels: dict[str, tuple[ui.element, ui.element]] = {}
        """Path of a folder → (its open/close button, the list of its entries)."""
        self.chosen: dict[str, ActionInput] = {}
        self.element = (
            ui.element("dialog")
            .classes("dlg wide act-picker")
            .props(f'id="{self.id}" aria-modal="true" aria-labelledby="{self.heading_id}"')
        )
        self.element.mark("input-picker")
        with self.element:
            raw(
                f'<div class="dh"><h2 id="{self.heading_id}" tabindex="-1">Eingabe wählen</h2>'
                "</div>"
            )
            self.body = ui.element("div").classes("db")
            with ui.element("div").classes("df"):
                button("Abbrechen", js=f"() => arr.closeDialog('{self.id}')").mark("picker-cancel")
                self.take_button = button("Eingaben übernehmen", self._take, primary=True)
                self.take_button.classes(replace="btn primary").mark("picker-take")

    def allowed(self, kind: InputKind) -> bool:
        return self.action is not None and kind in self.action.inputs

    async def open(self, action: ActionInfo, project: str) -> None:
        """Show the picker for `action` in `project`; it starts in the first allowed family."""
        self.action = action
        self.project = project
        self.chosen = {}
        self.run_id = None
        from_project = any(k.from_project for k in action.inputs)
        self.family = "project" if from_project or not action.inputs else "run"
        await self._render()
        self.element.client.run_javascript(f"arr.openDialog('{self.id}', '{self.heading_id}')")

    def close(self) -> None:
        self.element.client.run_javascript(f"arr.closeDialog('{self.id}')")

    # -- rendering ---------------------------------------------------------------------------

    async def _render(self) -> None:
        assert self.action is not None
        self.body.clear()
        takes = ", ".join(KIND_WORD[k] for k in self.action.inputs) or "keine Eingaben"
        with self.body:
            raw(f'<p class="small muted">{esc(HINT)}</p>')
            raw(
                f'<p class="small">Diese Action nimmt: <b data-mark="picker-takes">{esc(takes)}'
                "</b></p>"
            )
            with (
                ui.element("div")
                .classes("tabs act-family")
                .props('role="tablist" aria-label="Woher"')
            ):
                for key, label in (
                    ("project", f"Aus dem Projekt {self.project}"),
                    ("run", "Aus einem Run"),
                ):
                    tab = button(label, lambda k=key: self._family(k), classes="tab-btn")
                    tab.props(f'role="tab" aria-selected="{str(key == self.family).lower()}"')
                    if key == self.family:
                        tab.classes("active")
                    tab.mark(f"picker-family-{key}")
            self.list_box = ui.element("div").classes("act-sources").props('role="tabpanel"')
        with self.list_box:
            try:
                if self.family == "project":
                    await self._render_project()
                elif self.run_id is None:
                    await self._render_runs()
                else:
                    await self._render_run(self.run_id)
            except ApiException as exc:
                raw(f'<p class="error small" role="alert">{esc(exc.error.message)}</p>')
        self._render_take()

    async def _family(self, key: str) -> None:
        self.family = key
        self.run_id = None
        await self._render()

    async def _render_project(self) -> None:
        self.levels = {}
        tree = await self.api.list_input_sources(self.project, InputKind.FILE)
        if not tree:
            raw('<p class="small muted">Das Projekt hat keine Dateien.</p>')
            return
        with ui.element("ul").classes("plain act-tree"):
            self._level(tree)

    def _level(self, entries: list[InputSource]) -> None:
        """One level of the tree (inside its `<ul>`), with the hint at the service's limit."""
        for entry in entries:
            with ui.element("li") as line:
                try:
                    if entry.kind is InputKind.FOLDER and entry.has_more and not entry.children:
                        self._folder(entry)
                        continue
                    self._item(entry)
                    if entry.children:  # sample data: the whole tree at once
                        with ui.element("ul").classes("plain"):
                            self._level(entry.children)
                except Exception:  # one entry must not end the tree
                    log.exception("Eintrag der Auswahl nicht gezeichnet")
                    line.clear()
                    with line:
                        raw(
                            "Dieser Eintrag lässt sich nicht zeigen.",
                            tag="span",
                            classes="error small",
                        )
        if len(entries) >= start_rules.MAX_LISTED:
            raw(
                f"Gezeigt werden höchstens {start_rules.MAX_LISTED} Einträge je Ordner; hier "
                "fehlen weitere. Wähle den Ordner als Ganzes oder räum ihn auf.",
                tag="li",
                classes="small muted",
            ).props('data-mark="tree-limit"')

    def _folder(self, entry: InputSource) -> None:
        """A folder whose entries load when you open it (`list_input_sources(…, path=…)`)."""
        path = entry.path or ""
        dom = f"lvl-{zlib.crc32(path.encode()):08x}"
        with ui.element("div").classes("act-folder"):
            toggle = button("▸", lambda e=entry: self._toggle_level(e), classes="icon-btn act-fold")
            toggle.props(f'aria-controls="{dom}"').mark("tree-toggle")
            self._set_toggle(toggle, entry, opened=False)
            self._item(entry)
        box = ui.element("ul").classes("plain").props(f'id="{dom}"')
        self.levels[path] = (toggle, box)

    async def _toggle_level(self, entry: InputSource) -> None:
        path = entry.path or ""
        toggle, box = self.levels[path]
        if box.is_deleted:
            return
        if toggle.props.get("aria-expanded") == "true":
            box.clear()
            self._set_toggle(toggle, entry, opened=False)
            return
        self._set_toggle(toggle, entry, opened=True)
        box.clear()
        try:
            entries = await self.api.list_input_sources(self.project, InputKind.FILE, path=path)
        except ApiException as exc:
            with box:
                raw(esc(exc.error.message), tag="li", classes="error small").props(
                    'role="alert" data-mark="tree-error"'
                )
            return
        if box.is_deleted:
            return
        with box:
            if not entries:
                raw("Leer.", tag="li", classes="small muted")
            self._level(entries)

    @staticmethod
    def _set_toggle(toggle: ui.element, entry: InputSource, *, opened: bool) -> None:
        word = "zuklappen" if opened else "aufklappen"
        text = f"Ordner {one_line(entry.label)} {word}"  # values, never a prop text (B2)
        toggle._props["aria-expanded"] = str(opened).lower()
        toggle._props["title"] = text
        toggle._props["aria-label"] = text
        toggle.update()
        toggle.clear()
        with toggle:
            raw("▾" if opened else "▸", tag="span")

    async def _render_runs(self) -> None:
        runs = await self.api.list_input_sources(self.project, InputKind.RUN)
        if not runs:
            raw(
                f'<p class="small muted">Im Projekt {esc(self.project)} gibt es noch keine '
                "Runs.</p>"
            )
            return
        with ui.element("ul").classes("plain act-runs"):
            for run in runs:
                with ui.element("li").classes("act-run" + ("" if run.selectable else " locked")):
                    if run.selectable:
                        button(
                            one_line(run.label),  # `button` escapes it
                            lambda r=run.run_id: self._open_run(r),
                            classes="link-btn b",
                            title="Teile dieses Runs zeigen",
                        ).mark(f"picker-run-{run.run_id}")
                    else:
                        dom = f"run-{zlib.crc32(source_key(run).encode()):08x}"
                        locked = button(one_line(run.label), classes="link-btn b", disabled=True)
                        locked.props(f'aria-describedby="{dom}-why"').mark("picker-run-locked")
                    raw(f'<span class="faint small">{shown(run.detail)}</span>', tag="span")
                    if run.reason:
                        why = f' id="{dom}-why"' if not run.selectable else ""
                        raw(
                            f'<span class="small lock-reason"{why}>{shown(run.reason)}</span>',
                            tag="span",
                        )

    async def _open_run(self, run_id: str | None) -> None:
        self.run_id = run_id
        await self._render()

    async def _render_run(self, run_id: str) -> None:
        runs = await self.api.list_input_sources(self.project, InputKind.RUN)
        run = next((r for r in runs if r.run_id == run_id), None)
        button("← Alle Runs", lambda: self._open_run(None), classes="link-btn small").mark(
            "picker-back"
        )
        if run is None:
            raw('<p class="small">Diesen Run gibt es nicht mehr.</p>')
            return
        self.run_label = run.label
        raw(f'<h3 class="act-run-title">{shown(run.label)}</h3>')
        raw(f'<p class="faint small">{shown(run.detail)}</p>')
        for kind, title in RUN_PARTS:
            error = None
            try:
                parts = await self.api.list_input_sources(self.project, kind, run_id)
            except ApiException as exc:  # one part fails, the others stay usable
                parts, error = [], exc.error.message
            allowed = self.allowed(kind)
            with ui.element("section").classes("act-part" + ("" if allowed else " locked")):
                reason = (
                    "" if allowed else f' · <span class="lock-reason">{esc(not_taken(kind))}</span>'
                )
                raw(f'<h4>{esc(title)}<span class="small">{reason}</span></h4>')
                if error is not None:
                    raw(esc(error), tag="p", classes="error small").props('role="alert"')
                    continue
                if not parts:
                    raw('<p class="small muted">Keine.</p>')
                    continue
                with ui.element("ul").classes("plain"):
                    for part in parts:
                        with ui.element("li"):
                            self._item(part)
                            if kind is InputKind.RUN:
                                self._transcripts_box(part)

    def _item(self, source: InputSource) -> None:
        """One selectable line: checkbox, name, size, detail, and the lock reason."""
        key = source_key(source)
        reason = source.reason if not source.selectable else None
        if reason is None and not self.allowed(source.kind):
            reason = not_taken(source.kind)
        dom = f"src-{zlib.crc32(key.encode()):08x}"
        attrs = f'id="{dom}"'
        if reason:
            attrs += f' disabled aria-disabled="true" aria-describedby="{dom}-why"'
        with ui.element("div").classes("act-item" + (" locked" if reason else "")):
            label = source.label if source.kind is not InputKind.FOLDER else f"{source.label}/"
            box = checkbox(
                "",
                checked=key in self.chosen,
                on_change=lambda v, s=source: self._toggle(s, bool(v)),
                attrs=attrs,
                marker=f"pick-{source.kind.value}",
            )
            with box:
                kind_word = KIND_WORD[source.kind]
                raw(
                    f'<span class="tag">{esc(kind_word)}</span> <span class="mono-wrap">'
                    f"{shown(label)}</span>",
                    tag="span",
                )
            meta = " · ".join(x for x in (size_text(source.size_bytes),) if x)
            if source.detail and source.kind is not InputKind.FOLDER:
                meta = " · ".join(x for x in (meta, shown(source.detail)) if x)
            elif source.detail:
                meta = " · ".join(x for x in (shown(source.detail), meta) if x)
            if meta:
                raw(f'<span class="faint small">{meta}</span>', tag="span")
            if reason:
                raw(
                    f'<span class="small lock-reason" id="{dom}-why">{shown(reason)}</span>',
                    tag="span",
                )

    def _transcripts_box(self, source: InputSource) -> None:
        """„mit Protokollen“ under the whole run; usable only while the run is chosen."""
        self.sub_boxes[source_key(source)] = ui.element("div").classes("act-sub")
        self._draw_transcripts(source)

    def _draw_transcripts(self, source: InputSource) -> None:
        key = source_key(source)
        box = self.sub_boxes.get(key)
        if box is None or box.is_deleted:
            return
        chosen = self.chosen.get(key)
        locked = chosen is None
        why = locked and self.allowed(InputKind.RUN) and source.selectable
        dom = f"sub-{zlib.crc32(key.encode()):08x}-why"
        attrs = 'disabled aria-disabled="true"' if locked else ""
        if why:  # only a reason that is drawn describes the box (Review W4c-01 B14)
            attrs += f' aria-describedby="{dom}"'
        box.clear()
        with box:
            checkbox(
                "mit Protokollen (Standard aus)",
                checked=bool(chosen and chosen.with_transcripts),
                on_change=lambda v, s=source: self._with_transcripts(s, bool(v)),
                attrs=attrs,
                marker="pick-with-transcripts",
            )
            if why:
                raw(
                    f'<span class="small lock-reason" id="{dom}">Erst den ganzen Run wählen.'
                    "</span>",
                    tag="span",
                )

    # -- selection ---------------------------------------------------------------------------

    def _input(self, source: InputSource) -> ActionInput:
        label = source.label
        if not source.kind.from_project:
            label = f"{source.label} · Run „{self.run_label}“"
        return ActionInput(
            kind=source.kind,
            path=source.path,
            run_id=source.run_id,
            part=source.part,
            label=label,
            size_bytes=source.size_bytes,
        )

    def _toggle(self, source: InputSource, on: bool) -> None:
        key = source_key(source)
        if on and (not source.selectable or not self.allowed(source.kind)):
            return  # a locked entry is never taken, whatever event arrives (Review B3)
        if on:
            self.chosen.setdefault(key, self._input(source))
        else:
            self.chosen.pop(key, None)
        if source.kind is InputKind.RUN:
            self._draw_transcripts(source)  # both boxes always agree
        self._render_take()

    def _with_transcripts(self, source: InputSource, on: bool) -> None:
        key = source_key(source)
        item = self.chosen.get(key)
        if item is None:  # only with the whole run chosen
            self._draw_transcripts(source)
            return
        self.chosen[key] = item.model_copy(update={"with_transcripts": on})
        self._render_take()

    def _render_take(self) -> None:
        n = len(self.chosen)
        label = "Eingabe übernehmen" if n == 1 else f"{n} Eingaben übernehmen"
        self.take_button.clear()
        with self.take_button:
            raw(esc(label), tag="span")
        set_disabled(self.take_button, n == 0)

    async def _take(self) -> None:
        items = list(self.chosen.values())
        if not items:
            return
        self.close()
        result = self.on_add(items)
        if hasattr(result, "__await__"):
            await result
