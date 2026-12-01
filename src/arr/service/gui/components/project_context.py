"""The CLAUDE.md of a project: arr's blocks with a checkbox each, a read view, the editor (W4c-02).

arr's sections are marked blocks `<!-- arr:KIND -->…<!-- /arr:KIND -->` (docs/11 §3.4). The
read view shows them as boxes; the checkbox of a block inserts it at the end or takes it out,
the rest of the text stays. A mark without its partner is reported with its line; the file is
saved anyway, the message stands below.

`ContextEditor` works like the skill editor (`skill_editor.py`): one native textarea,
„Speichern“ (⌘↩) and „Verwerfen“ (confirmation), „… wurde außerhalb geändert. Neu laden“,
also while you type (polled); unsaved changes never get lost silently. It reuses the browser
side of the skill editor (`install_editor_js`, found by `data-skill-editor`).

`ProjectContextPanel` needs only an `ApiClient` and the name of a project, so it works without
the project page.
"""

import itertools
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import ui

from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ApiException,
    ContextBlock,
    ErrorCode,
    ProjectContext,
    SaveProjectContextRequest,
    SetContextBlockRequest,
)
from arr.service.gui import format as fmt
from arr.service.gui.components.base import button, esc, icon, raw, set_disabled
from arr.service.gui.components.dialog import ConfirmDialog
from arr.service.gui.components.form import NativeInput, on_value
from arr.service.gui.components.skill_editor import safe_href
from arr.workfolder import block_span

POLL_S = 3.0
"""How often the editor looks whether the CLAUDE.md changed outside."""

RULE_TEXT = (
    "Abschnitte von arr stehen in markierten Blöcken. Was darin steht, ist für Claude Code in "
    "diesem Projekt und geht nie an Research-Agenten. Der übrige Text ist dein Projektwissen; er "
    "geht nur mit, wenn du es beim Start eines Runs wählst."
)
EDITOR_HINT = "Claude Code liest die CLAUDE.md beim Start einer Sitzung in diesem Projekt."
DIRTY_TEXT = (
    "Speichere oder verwirf zuerst deine Änderungen im Editor. Dann lässt sich der Abschnitt "
    "schalten."
)

ChangedHandler = Callable[[ProjectContext], Awaitable[None] | None]
_ids = itertools.count(1)


def _marks(kind: str) -> tuple[str, str]:
    return f"<!-- arr:{kind} -->", f"<!-- /arr:{kind} -->"


def context_view_html(ctx: ProjectContext) -> str:
    """The CLAUDE.md as text, arr's blocks as boxes with their title, lone marks marked."""
    text = ctx.content
    if not text.strip():
        return '<p class="small muted">Die CLAUDE.md ist leer.</p>'
    broken = {i.kind for i in ctx.issues}
    spans: list[tuple[int, int, str]] = []
    for block in ctx.blocks:
        if block.present and block.kind not in broken:
            span = block_span(text, block.kind)
            if span is not None:
                spans.append((span[0], span[1], block.title))
    spans.sort()

    def plain(part: str) -> str:
        out = esc(part)
        for kind in broken:
            for mark in _marks(kind):
                out = out.replace(esc(mark), f'<mark class="ctx-bad">{esc(mark)}</mark>')
        return out

    out, pos = [], 0
    for start, end, title in spans:
        out.append(plain(text[pos:start]))
        out.append(
            f'<div class="ctx-block"><span class="ctx-tag">Abschnitt von arr · {esc(title)}'
            f"</span>{esc(text[start:end])}</div>"
        )
        pos = end
    out.append(plain(text[pos:]))
    return f'<div class="ctx-view mono" data-ctx-view>{"".join(out)}</div>'


class ContextEditor:
    """The editor of one project's CLAUDE.md; build it with `build(ctx)`."""

    def __init__(
        self,
        api: ApiClient,
        *,
        project: str,
        on_saved: ChangedHandler,
        toast: Callable[[str], Any],
    ) -> None:
        self.api = api
        self.project = project
        self.on_saved = on_saved
        self.toast = toast
        self.saved = ""
        self.text = ""
        self.version: str | None = None
        self.outside: str | None = None  # version found that differs from ours
        self.dom_id = f"ctx-editor-{next(_ids)}"
        self.timer: ui.timer | None = None

    @property
    def dirty(self) -> bool:
        """Python's view of „changed“ (the browser keeps its own)."""
        return self.text != self.saved

    def build(self, ctx: ProjectContext) -> None:
        self.dialog = ConfirmDialog()
        self.root = (
            ui.element("section")
            .classes("skill-editor ctx-editor")
            .props(f'id="{self.dom_id}" data-skill-editor data-form-scope')
        )
        self.root.mark("ctx-editor")
        self.root.on("arr-leave", self._leave, ["detail"])
        with self.root:
            with ui.element("div").classes("card-head"):
                raw(
                    '<span class="mono small">CLAUDE.md</span>'
                    '<span class="badge st-warn" data-dirty-flag hidden>● ungespeichert</span>',
                    tag="span",
                )
                self.meta = raw("", tag="span", classes="faint small")
            raw(f'<p class="small muted ed-hint">{esc(EDITOR_HINT)}</p>')
            self.outside_box = ui.element("div")
            self.area = NativeInput("textarea").props(
                f'id="{self.dom_id}-text" rows="24" spellcheck="false" autocomplete="off" '
                f'aria-describedby="{self.dom_id}-status"'
            )
            # names as values, not through NiceGUI's props string (no escaping, no parser)
            self.area._props["aria-label"] = f"Inhalt der CLAUDE.md von {self.project}"
            self.area.classes("ed-area")
            self.area.mark("ctx-text")
            on_value(self.area, self._typed)
            with ui.element("div").classes("ed-bar"):
                self.save_button = button(
                    "Speichern", self._save, classes="btn primary", key_hint="⌘↩"
                ).props("data-form-submit")
                self.save_button.mark("ctx-save")
                button("Verwerfen", self._ask_discard).mark("ctx-discard")
                raw('<span class="faint small mono" data-cursor></span>', tag="span")
            self.status = (
                raw("", tag="div", classes="small ed-status")
                .props(f'id="{self.dom_id}-status" role="status" aria-live="polite"')
                .mark("ctx-status")
            )
            self.checks = ui.element("div").classes("ed-checks")
            self.checks.mark("ctx-checks")
        self.load(ctx)
        self.timer = ui.timer(POLL_S, self._poll)

    # -- state -------------------------------------------------------------------------------

    def load(self, ctx: ProjectContext) -> None:
        """Show this version of the file (opening, reloading, after a block was switched)."""
        self.saved = self.text = ctx.content
        self.version = ctx.version
        self.outside = None
        self.area.set_value(ctx.content)
        self.area.update()
        self.meta.set_content(esc(f"{fmt.size(ctx.size)} · UTF-8"))
        self.outside_box.clear()
        self.render_checks(ctx)
        self._js(f"arr.skillEditor.saved({json.dumps(self.dom_id)}, {json.dumps(ctx.content)})")

    def _typed(self, value: str) -> None:
        self.text = value

    def _js(self, code: str) -> None:
        """Run JavaScript in the editor's page; the clicked element may be gone already (the
        „Neu laden“ of the banner clears the banner), so not through the current slot."""
        self.root.client.run_javascript(code)

    def render_checks(self, ctx: ProjectContext) -> None:
        """Lone marks under the editor, each jumps to its line."""
        self.checks.clear()
        if not ctx.issues:
            return
        with self.checks:
            raw(f"<h3>Prüfung · {len(ctx.issues)} Fehler</h3>")
            for issue in ctx.issues:
                with ui.element("div").classes("check"):
                    raw('<span class="st bad" aria-hidden="true">✕</span>', tag="span")
                    with ui.element("span").classes("txt"):
                        button(
                            f"CLAUDE.md, Zeile {issue.line}",
                            classes="link-btn small b",
                            js=f"() => arr.skillEditor.gotoLine({json.dumps(self.dom_id)}, "
                            f"{issue.line})",
                            title=f"Zu Zeile {issue.line} springen",
                        ).mark(f"ctx-goto-{issue.line}")
                        raw(f"<small>{esc(issue.message)}</small>", tag="span")

    # -- saving ------------------------------------------------------------------------------

    async def _save(self) -> None:
        content = self.text
        if self.version is None:
            return
        set_disabled(self.save_button, True)
        try:
            ctx = await self.api.save_project_context(
                self.project, SaveProjectContextRequest(content=content, version=self.version)
            )
        except ApiException as exc:
            if exc.error.code is ErrorCode.CONFLICT:
                self.show_outside("CLAUDE.md wurde außerhalb geändert.")
                self.status.set_content(
                    '<span class="error"><b>Nicht gespeichert.</b> Die Datei wurde außerhalb '
                    "geändert, dein Text steht noch im Editor.</span>"
                )
            else:
                self.status.set_content(
                    f'<span class="error"><b>Nicht gespeichert.</b> {esc(exc.error.message)}</span>'
                )
            return
        finally:
            set_disabled(self.save_button, False)
        self.saved = content
        self.version = ctx.version
        self.outside = None
        self.outside_box.clear()
        self.meta.set_content(esc(f"{fmt.size(ctx.size)} · UTF-8"))
        self._js(f"arr.skillEditor.saved({json.dumps(self.dom_id)}, {json.dumps(content)})")
        clock = time.strftime("%H:%M", time.localtime(self.api.now()))
        if ctx.issues:
            first = ctx.issues[0]
            text = f"Gespeichert um {clock}, aber Zeile {first.line}: {first.message}"
            self.status.set_content(f'<span class="warn-text">{esc(text)}</span>')
        else:
            self.status.set_content(
                f'<span class="ok-text">{esc(f"Gespeichert um {clock}.")}</span>'
            )
        self.render_checks(ctx)
        result = self.on_saved(ctx)
        if isinstance(result, Awaitable):
            await result

    # -- changes outside ---------------------------------------------------------------------

    async def _poll(self) -> None:
        if self.version is None or self.outside is not None:
            return
        try:
            ctx = await self.api.get_project_context(self.project)
        except ApiException:
            return  # gone or no longer readable: saving says so
        if ctx.version != self.version:
            self.show_outside("CLAUDE.md wurde außerhalb geändert.")
            self.outside = ctx.version

    def show_outside(self, message: str) -> None:
        self.outside_box.clear()
        with (
            self.outside_box,
            ui.element("div")
            .classes("banner warn banner-sm ed-outside")
            .props('role="status"')
            .mark("ctx-outside"),
        ):
            raw(icon("sync_problem"), tag="span")
            with ui.element("div").classes("txt"):
                raw(
                    f"<b>{esc(message)}</b>"
                    "<span>Neu laden zeigt die Datei, wie sie jetzt gespeichert ist. "
                    "Ungespeicherte Änderungen hier gehen dabei verloren.</span>",
                    tag="span",
                )
            button("Neu laden", self._ask_reload, classes="btn").mark("ctx-reload")

    async def _reload(self) -> None:
        try:
            ctx = await self.api.get_project_context(self.project)
        except ApiException as exc:
            self.status.set_content(f'<span class="error">{esc(exc.error.message)}</span>')
            return
        self.load(ctx)
        self.status.set_content(esc("Neu geladen. Du siehst den gespeicherten Stand."))
        result = self.on_saved(ctx)
        if isinstance(result, Awaitable):
            await result

    async def _ask_reload(self) -> None:
        if not self.dirty:
            await self._reload()
            return
        self.dialog.show(
            "Änderungen an der CLAUDE.md verwerfen und neu laden?",
            [
                "Deine Änderungen seit dem letzten Speichern gehen verloren.",
                "Du siehst danach die Datei, wie sie jetzt gespeichert ist.",
            ],
            "Verwerfen und neu laden",
            lambda _v: self._reload(),
        )

    # -- discarding and leaving --------------------------------------------------------------

    def _ask_discard(self) -> None:
        if not self.dirty:
            self.status.set_content(esc("Nichts zu verwerfen: keine ungespeicherten Änderungen."))
            return
        self.dialog.show(
            "Änderungen an der CLAUDE.md verwerfen?",
            [
                "Deine Änderungen seit dem letzten Speichern gehen verloren.",
                "Die Datei bleibt, wie sie zuletzt gespeichert wurde.",
            ],
            "Änderungen verwerfen",
            lambda _v: self._discard(),
        )

    def _discard(self) -> None:
        self.text = self.saved
        self.area.set_value(self.saved)
        self.area.update()
        self._js(f"arr.skillEditor.saved({json.dumps(self.dom_id)}, {json.dumps(self.saved)})")
        self.status.set_content(esc("Änderungen verworfen."))

    def _leave(self, event: Any) -> None:
        detail = event.args.get("detail") if isinstance(event.args, dict) else event.args
        href = safe_href(str(detail or ""))
        if href is not None:
            self.ask_leave(href)

    def ask_leave(self, href: str) -> None:
        """Ask before leaving with unsaved changes."""
        go = f"arr.skillEditor.go({json.dumps(href)})"

        def leave() -> None:
            self._js(go)  # not awaited: the page goes away

        async def save_and_go() -> None:
            await self._save()
            if not self.dirty:
                leave()

        self.dialog.show(
            "Änderungen an der CLAUDE.md verwerfen?",
            [
                "Du verlässt den Editor mit ungespeicherten Änderungen.",
                "Deine Änderungen seit dem letzten Speichern gehen verloren.",
                "Die Datei bleibt, wie sie zuletzt gespeichert wurde.",
            ],
            "Verwerfen und weiter",
            lambda _v: leave(),
            alternative=("Speichern und weiter", save_and_go),
        )


class ProjectContextPanel:
    """The area „CLAUDE.md“ of one project: rule, blocks with checkboxes, read view or editor.

    `edit_href` and `done_href` are the links of „Bearbeiten“ and „Fertig“ (the page decides
    where the editor lives); `on_changed` follows every saved change (e.g. the project's check).
    """

    def __init__(
        self,
        api: ApiClient,
        project: str,
        *,
        toast: Callable[[str], Any],
        editing: bool = False,
        edit_href: str = "",
        done_href: str = "",
        on_changed: ChangedHandler | None = None,
    ) -> None:
        self.api = api
        self.project = project
        self.toast = toast
        self.editing = editing
        self.edit_href = edit_href
        self.done_href = done_href
        self.on_changed = on_changed
        self.ctx: ProjectContext | None = None
        self.editor: ContextEditor | None = None
        self.holder: ui.element | None = None

    async def build(self, ctx: ProjectContext | None = None) -> bool:
        """Load (unless given) and build; False with a message if it cannot be read."""
        if ctx is None:
            try:
                ctx = await self.api.get_project_context(self.project)
            except ApiException as exc:
                raw(
                    f'<div class="banner err banner-sm" role="alert">{icon("error")}'
                    f'<div class="txt"><b>{esc(exc.error.message)}</b></div></div>'
                ).mark("ctx-refused")
                return False
        self.ctx = ctx
        if self.holder is None:  # rebuilt in place after „Reparieren“
            self.holder = ui.element("div")
        self.holder.clear()
        with self.holder:
            self._fill(ctx)
        return True

    def _fill(self, ctx: ProjectContext) -> None:
        if ctx.missing:
            self._missing(ctx)
            return
        with ui.element("section").classes("ctx-panel").mark("ctx-panel"):
            # one dialog per page: the editor brings its own
            self.dialog: ConfirmDialog | None = None if self.editing else ConfirmDialog()
            with ui.element("div").classes("card-head"):
                raw(
                    f'<h3>CLAUDE.md</h3><span class="mono small faint">{esc(ctx.path)}</span>',
                    tag="div",
                    classes="row",
                )
                href = self.done_href if self.editing else self.edit_href
                if href:
                    label = "Fertig" if self.editing else "Bearbeiten"
                    raw(
                        f'<a class="btn btn-sm" href="{esc(href)}" data-ctx-mode>{label}</a>',
                        tag="span",
                    )
            raw(f'<p class="small">{esc(RULE_TEXT)}</p>')
            raw("<h4>Abschnitte von arr</h4>", classes="ctx-sub")
            self.blocks_box = ui.element("div").classes("ctx-blocks").mark("ctx-blocks")
            self.status = (
                raw("", tag="div", classes="small ed-status")
                .props('role="status" aria-live="polite"')
                .mark("ctx-block-status")
            )
            self.issues_box = ui.element("div")
            self.body = ui.element("div").classes("ctx-body")
        self._render_blocks()
        with self.body:
            if self.editing:
                self.editor = ContextEditor(
                    self.api, project=self.project, on_saved=self._saved, toast=self.toast
                )
                self.editor.build(ctx)
            else:
                self.view = raw(context_view_html(ctx), tag="div")

    def _missing(self, ctx: ProjectContext) -> None:
        """No CLAUDE.md: a sentence and „Reparieren“ (creates it from the template)."""
        with ui.element("section").classes("ctx-panel").mark("ctx-panel"):
            raw(f'<h3>CLAUDE.md</h3><span class="mono small faint">{esc(ctx.path)}</span>')
            raw(
                '<p class="small" data-ctx-missing>Dieses Projekt hat keine CLAUDE.md. '
                "„Reparieren“ legt sie aus der Vorlage von arr an, mit dem arr-Block; deine "
                "übrigen Dateien bleiben, wie sie sind.</p>"
            )
            status = raw("", tag="div", classes="small ed-status").props('role="status"')

            async def repair() -> None:
                try:
                    result = await self.api.setup_project(self.project)
                    fresh = await self.api.get_project_context(self.project)
                except ApiException as exc:
                    status.set_content(f'<span class="error">{esc(exc.error.message)}</span>')
                    return
                self.toast(result.message)
                await self.build(fresh)
                if self.on_changed is not None:
                    outcome = self.on_changed(fresh)
                    if isinstance(outcome, Awaitable):
                        await outcome

            button("Reparieren", repair, classes="btn btn-sm").mark("ctx-repair")

    # -- blocks ------------------------------------------------------------------------------

    def _render_blocks(self) -> None:
        assert self.ctx is not None
        ctx = self.ctx
        lone = {i.kind: i for i in ctx.issues}
        self.blocks_box.clear()
        with self.blocks_box:
            for block in ctx.blocks:
                self._block_row(block, lone.get(block.kind))
        self.issues_box.clear()
        if ctx.issues and not self.editing:
            with self.issues_box:
                for issue in ctx.issues:
                    raw(
                        '<div class="check"><span class="st bad" aria-hidden="true">✕</span>'
                        f'<span class="txt"><b>CLAUDE.md, Zeile {issue.line}</b><small>'
                        f"{esc(issue.message)}</small></span>"
                        "</div>"
                    ).mark("ctx-issue")

    def _block_row(self, block: ContextBlock, issue: Any) -> None:
        with ui.element("label").classes("ctx-row"):
            box = ui.element("input").props('type="checkbox"')
            box._props["data-block"] = block.kind  # a value, not through the props string
            box.mark(f"block-{block.kind}")
            if block.present:
                box.props("checked")
            if issue is not None:
                box.props('disabled aria-disabled="true"')
                box._props["title"] = f"Erst die Marke in Zeile {issue.line} korrigieren"
            else:
                on_value(
                    box,
                    lambda value, kind=block.kind: self._toggle(kind, value == "true"),
                    checkbox=True,
                )
            hint = ""
            if issue is not None:
                hint = (
                    f'<small class="warn-text">Lässt sich erst schalten, wenn die Marke in Zeile '
                    f"{issue.line} stimmt.</small>"
                )
            elif not block.present:
                hint = f'<small class="warn-text" data-off-hint>{esc(block.off_hint)}</small>'
            raw(
                f"<b>{esc(block.title)}</b> <code>{esc(_marks(block.kind)[0])}</code>"
                f"<small>{esc(block.description)}</small>{hint}",
                tag="span",
                classes="txt",
            )

    async def _toggle(self, kind: str, present: bool) -> None:
        assert self.ctx is not None
        block = next((b for b in self.ctx.blocks if b.kind == kind), None)
        title = block.title if block is not None else kind
        if self.editor is not None and self.editor.dirty:
            self.status.set_content(f'<span class="warn-text">{esc(DIRTY_TEXT)}</span>')
            self._render_blocks()
            return
        if not present and block is not None and block.changed:
            # switching on later inserts arr's text: ask before changes in the block are lost
            dialog = self.dialog or (self.editor.dialog if self.editor is not None else None)
            assert dialog is not None
            dialog.show(
                f"Abschnitt „{title}“ ausschalten?",
                [
                    "Der Block wurde geändert. Beim Ausschalten gehen diese Änderungen verloren.",
                    "Einschalten setzt später die Fassung von arr ein.",
                    "Der übrige Text der CLAUDE.md bleibt, wie er ist.",
                ],
                "Abschnitt ausschalten",
                lambda _v: self._switch(kind, title, present=False),
            )
            # after `show` (it needs the clicked box): the box stays checked until confirmed
            self._render_blocks()
            return
        await self._switch(kind, title, present=present)

    async def _switch(self, kind: str, title: str, *, present: bool) -> None:
        assert self.ctx is not None
        version = self.editor.version if self.editor is not None else self.ctx.version
        try:
            ctx = await self.api.set_project_block(
                self.project, kind, SetContextBlockRequest(present=present, version=version or "")
            )
        except ApiException as exc:
            if exc.error.code is ErrorCode.CONFLICT and self.editor is not None:
                self.editor.show_outside("CLAUDE.md wurde außerhalb geändert.")
            self.status.set_content(f'<span class="error">{esc(exc.error.message)}</span>')
            self._render_blocks()
            return
        clock = time.strftime("%H:%M", time.localtime(self.api.now()))
        verb = "eingefügt (am Ende)" if present else "herausgenommen"
        self.status.set_content(
            f'<span class="ok-text">{esc(f"„{title}“ {verb}, gespeichert um {clock}.")}</span>'
        )
        if self.editor is not None:
            self.editor.load(ctx)
        await self._saved(ctx)

    async def _saved(self, ctx: ProjectContext) -> None:
        self.ctx = ctx
        self._render_blocks()
        if not self.editing:
            self.view.set_content(context_view_html(ctx))
        if self.on_changed is not None:
            result = self.on_changed(ctx)
            if isinstance(result, Awaitable):
                await result
