"""Editor for the file of an action: the whole file in one text field (research-docs/11 §3.1,
§3.5 „Action-Definition“), built like the skill editor (`skill_editor.py`, docs/08 §5.7, K7, K8).

„Speichern“ (⌘↩) also saves an invalid file, the check follows right below with a jump to the
line of each problem. A file changed outside since it was opened is not overwritten
(„… wurde außerhalb geändert. Neu laden“, also while you type: polled). Unsaved changes never
get lost silently: the browser side of the skill editor (`install_editor_js`, keyed on
`data-skill-editor`) marks the editor as changed, asks before a link leaves it and before the
tab closes.
"""

import itertools
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import ui

from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ActionFile,
    ActionInfo,
    ApiException,
    ErrorCode,
    SaveActionFileRequest,
    Severity,
)
from arr.service.gui import format as fmt
from arr.service.gui.components.base import button, esc, icon, raw, set_disabled
from arr.service.gui.components.dialog import ConfirmDialog
from arr.service.gui.components.form import NativeInput, on_value
from arr.service.gui.components.skill_editor import safe_href

POLL_S = 3.0
"""How often the editor looks whether the file changed outside."""
SNAPSHOT_HINT = (
    "Ein gestarteter Run nutzt seine Kopie der Action; Änderungen gelten ab dem nächsten."
)

SavedHandler = Callable[[ActionInfo], Awaitable[None] | None]
_ids = itertools.count(1)


class ActionEditor:
    """The editor of one action file; build it inside the page's content with `build()`."""

    def __init__(
        self, api: ApiClient, *, name: str, on_saved: SavedHandler, toast: Callable[..., Any]
    ) -> None:
        self.api = api
        self.name = name
        self.path = f"{name}.md"
        self.on_saved = on_saved
        self.toast = toast
        self.saved = ""
        self.text = ""
        self.version: str | None = None
        self.outside: str | None = None
        self.dom_id = f"action-editor-{next(_ids)}"
        self.timer: ui.timer | None = None

    def _js(self, code: str) -> None:
        """Run JavaScript through the page's client: a handler whose button was just removed
        („Neu laden“ clears its own box) has no slot to run it from."""
        self.client.run_javascript(code)

    @property
    def dirty(self) -> bool:
        """Python's view of „changed“ (the browser keeps its own)."""
        return self.text != self.saved

    async def build(self) -> bool:
        """Load the file and build the editor; False (with a message) if it cannot be read."""
        try:
            file = await self.api.get_action_file(self.name)
        except ApiException as exc:
            raw(
                f'<div class="banner err banner-sm" role="alert">{icon("error")}<div class="txt">'
                f"<b>{esc(exc.error.message)}</b></div></div>"
            ).mark("editor-refused")
            return False
        self.client = ui.context.client
        self.dialog = ConfirmDialog()
        self.root = (
            ui.element("section")
            .classes("skill-editor")
            .props(f'id="{self.dom_id}" data-skill-editor data-form-scope')
        )
        self.root.mark("action-editor")
        self.root.on("arr-leave", self._leave, ["detail"])
        with self.root:
            with ui.element("div").classes("card-head"):
                raw(
                    f'<span class="mono small">actions/{esc(self.path)}</span>'
                    '<span class="badge st-warn" data-dirty-flag hidden>● ungespeichert</span>',
                    tag="span",
                )
                self.meta = raw("", tag="span", classes="faint small")
            raw(f'<p class="small muted ed-hint">{esc(SNAPSHOT_HINT)}</p>')
            self.outside_box = ui.element("div")
            self.area = NativeInput("textarea").props(
                f'id="{self.dom_id}-text" rows="24" spellcheck="false" autocomplete="off" '
                f'aria-label="Inhalt von {esc(self.path)}" aria-describedby="{self.dom_id}-status"'
            )
            self.area.classes("ed-area")
            self.area.mark("editor-text")
            on_value(self.area, self._typed)
            with ui.element("div").classes("ed-bar"):
                self.save_button = button(
                    "Speichern", self._save, classes="btn primary", key_hint="⌘↩"
                ).props("data-form-submit")
                self.save_button.mark("editor-save")
                button("Verwerfen", self._ask_discard).mark("editor-discard")
                raw('<span class="faint small mono" data-cursor></span>', tag="span")
            self.status = (
                raw("", tag="div", classes="small ed-status")
                .props(f'id="{self.dom_id}-status" role="status" aria-live="polite"')
                .mark("editor-status")
            )
            self.checks = ui.element("div").classes("ed-checks")
            self.checks.mark("editor-checks")
        self._load(file)
        self.timer = ui.timer(POLL_S, self._poll)
        return True

    # -- state -------------------------------------------------------------------------------

    def _load(self, file: ActionFile) -> None:
        self.saved = self.text = file.content
        self.version = file.version
        self.outside = None
        self.area.set_value(file.content)
        self.area.update()
        self.meta.set_content(esc(f"{fmt.size(file.size)} · UTF-8"))
        self.outside_box.clear()
        self._js(f"arr.skillEditor.saved({json.dumps(self.dom_id)}, {json.dumps(file.content)})")

    def _typed(self, value: str) -> None:
        self.text = value

    # -- saving ------------------------------------------------------------------------------

    async def _save(self) -> None:
        content = self.text
        set_disabled(self.save_button, True)
        try:
            result = await self.api.save_action_file(
                self.name, SaveActionFileRequest(content=content, version=self.version)
            )
        except ApiException as exc:
            if exc.error.code is ErrorCode.CONFLICT:
                self._show_outside(f"{self.path} wurde außerhalb geändert.")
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
        self.version = result.file.version
        self.outside = None
        self.outside_box.clear()
        self.meta.set_content(esc(f"{fmt.size(result.file.size)} · UTF-8"))
        self._js(f"arr.skillEditor.saved({json.dumps(self.dom_id)}, {json.dumps(content)})")
        action = result.action
        clock = time.strftime("%H:%M", time.localtime(self.api.now()))
        hints = sum(1 for i in action.issues if i.severity is Severity.WARNING)
        if action.valid and hints:
            word = "1 Hinweis" if hints == 1 else f"{hints} Hinweise"
            text, css = f"Gespeichert um {clock}. Prüfung: keine Fehler, {word}.", "ok-text"
        elif action.valid:
            text, css = f"Gespeichert um {clock}. Prüfung: keine Fehler.", "ok-text"
        else:
            n = sum(1 for i in action.issues if i.severity is not Severity.WARNING)
            text = (
                f"Gespeichert um {clock}, aber ungültig: {n} Fehler. Die Action lässt sich erst "
                "nach der Korrektur starten."
            )
            css = "warn-text"
        self.status.set_content(f'<span class="{css}">{esc(text)}</span>')
        self.render_checks(action)
        done = self.on_saved(action)
        if isinstance(done, Awaitable):
            await done

    def render_checks(self, action: ActionInfo) -> None:
        """The check under the editor; each problem with a line jumps there."""
        self.checks.clear()
        if not action.issues:
            return
        errors = sum(1 for i in action.issues if i.severity is not Severity.WARNING)
        hints = len(action.issues) - errors
        parts = [f"{errors} Fehler"] if errors else []
        if hints:
            parts.append("1 Hinweis" if hints == 1 else f"{hints} Hinweise")
        with self.checks:
            raw(f"<h3>Prüfung · {', '.join(parts)}</h3>")
            for issue in action.issues:
                with ui.element("div").classes("check"):
                    if issue.severity is Severity.WARNING:  # a skill: the start leaves it out
                        raw('<span class="st warn" aria-hidden="true">!</span>', tag="span")
                    else:
                        raw('<span class="st bad" aria-hidden="true">✕</span>', tag="span")
                    with ui.element("span").classes("txt"):
                        if issue.line:
                            line = issue.line
                            button(
                                f"{self.path}, Zeile {line}",
                                classes="link-btn small b",
                                js=f"() => arr.skillEditor.gotoLine({json.dumps(self.dom_id)}, "
                                f"{line})",
                                title=f"Zu Zeile {line} springen",
                            ).mark(f"goto-line-{line}")
                        else:
                            raw(f"<b>{esc(self.path)}</b>", tag="span")
                        raw(f"<small>{esc(issue.message)}</small>", tag="span")

    def goto_line(self, line: int) -> None:
        """Select line `line` in the text field (deep link from the check)."""
        self._js(
            f"setTimeout(() => arr.skillEditor.gotoLine({json.dumps(self.dom_id)}, {int(line)}), "
            "50)"
        )

    # -- changes outside ---------------------------------------------------------------------

    async def _poll(self) -> None:
        if self.version is None or self.outside is not None:
            return
        try:
            file = await self.api.get_action_file(self.name)
        except ApiException:
            return
        if file.version != self.version:
            self._show_outside(f"{self.path} wurde außerhalb geändert.")
            self.outside = file.version

    def _show_outside(self, message: str) -> None:
        self.outside_box.clear()
        with (
            self.outside_box,
            ui.element("div")
            .classes("banner warn banner-sm ed-outside")
            .props('role="status"')
            .mark("editor-outside"),
        ):
            raw(icon("sync_problem"), tag="span")
            with ui.element("div").classes("txt"):
                raw(
                    f"<b>{esc(message)}</b>"
                    "<span>Neu laden zeigt die Datei, wie sie jetzt gespeichert ist. "
                    "Ungespeicherte Änderungen hier gehen dabei verloren.</span>",
                    tag="span",
                )
            button("Neu laden", self._ask_reload, classes="btn").mark("editor-reload")

    async def _reload(self) -> None:
        try:
            file = await self.api.get_action_file(self.name)
        except ApiException as exc:
            self.status.set_content(f'<span class="error">{esc(exc.error.message)}</span>')
            return
        self._load(file)
        self.status.set_content(esc("Neu geladen. Du siehst den gespeicherten Stand."))
        try:
            action = await self.api.get_action(self.name)
        except ApiException:
            return
        self.render_checks(action)  # the check, list and head follow the reloaded file
        done = self.on_saved(action)
        if isinstance(done, Awaitable):
            await done

    async def _ask_reload(self) -> None:
        if not self.dirty:
            await self._reload()
            return
        self.dialog.show(
            f"Änderungen an {self.path} verwerfen und neu laden?",
            [
                "Deine Änderungen seit dem letzten Speichern gehen verloren.",
                "Du siehst danach die Datei, wie sie jetzt gespeichert ist.",
            ],
            "Verwerfen und neu laden",
            lambda _v: self._reload(),
        )

    # -- discarding and leaving ----------------------------------------------------------------

    def _ask_discard(self) -> None:
        if not self.dirty:
            self.status.set_content(esc("Nichts zu verwerfen: keine ungespeicherten Änderungen."))
            return
        self.dialog.show(
            f"Änderungen an {self.path} verwerfen?",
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
        """Ask before leaving with unsaved changes (link, other action, other tab)."""
        go = f"arr.skillEditor.go({json.dumps(href)})"

        def leave() -> None:
            self._js(go)

        async def save_and_go() -> None:
            await self._save()
            if not self.dirty:
                leave()

        self.dialog.show(
            f"Änderungen an {self.path} verwerfen?",
            [
                "Du verlässt den Editor mit ungespeicherten Änderungen.",
                "Deine Änderungen seit dem letzten Speichern gehen verloren.",
                "Die Datei bleibt, wie sie zuletzt gespeichert wurde.",
            ],
            "Verwerfen und weiter",
            lambda _v: leave(),
            alternative=("Speichern und weiter", save_and_go),
        )
