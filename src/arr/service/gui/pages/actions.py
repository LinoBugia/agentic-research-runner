"""Actions: the library of actions in `actions/` of the workfolder, their file and the mask
„Action starten“ (research-docs/11 §3.1, §3.5).

Left the list (name, description, format of the submission and the input kinds as small tags,
„⚠ n“ for errors) with „＋ Neue Action“; right the chosen action with two tabs: „Übersicht“
(description, submission, input kinds, skills, turns, the task set as Markdown) and „Datei“
(the whole file in one text field, `ActionEditor`). „Action starten“ opens the start mask over
the page (`ActionStartMask`); it is locked for an invalid action, with the reason. The empty
state offers „Start-Actions anlegen“. On a service that cannot start actions yet (it locks
`preview_action_start`, one probe while the page builds) the button is locked with that
reason; with sample data the mask opens.

Deep links: `/actions/<name>`, `?tab=datei` (with `&zeile=n`), `?start=1`.
"""

from nicegui import ui

from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ActionInfo,
    ActionStartRequest,
    ApiException,
    CreateActionRequest,
    ErrorCode,
    Severity,
)
from arr.service.gui.app import STATIC_DIR, STATIC_URL, get_api
from arr.service.gui.components.action_editor import ActionEditor
from arr.service.gui.components.action_start import (
    ActionStartMask,
    kinds_text,
    start_defaults,
    submission_text,
)
from arr.service.gui.components.action_words import KIND_WORD
from arr.service.gui.components.badge import badge_html
from arr.service.gui.components.banner import empty_state_html
from arr.service.gui.components.base import button, esc, icon, markdown_html, query_int, raw
from arr.service.gui.components.form import Field
from arr.service.gui.components.form_dialog import FormDialog
from arr.service.gui.components.overlay import use_actions_css
from arr.service.gui.components.page_state import (
    clean_href,
    load_into,
    skeleton_html,
    state_api,
    use_screen_assets,
)
from arr.service.gui.components.skill_editor import install_editor_js
from arr.service.gui.layout import Frame
from arr.service.gui.texts import Status

TABS = [("uebersicht", "Übersicht"), ("datei", "Datei")]
CHECKED = Status("st-ok", "check", "geprüft")
START_LATER = "Der Start folgt im nächsten Schritt."
MAX_SHOWN = 500


def error_count(action: ActionInfo) -> int:
    """Problems that make the action unusable (hints about skills do not)."""
    return sum(1 for issue in action.issues if issue.severity is not Severity.WARNING)


UNSAVED = (
    "Du hast ungespeicherte Änderungen an {path}. Speichere oder verwirf sie zuerst, dann geht "
    "es hier weiter."
)


def action_item_html(action: ActionInfo, selected: bool) -> str:
    """One entry of the list: name, description in one line, format and input kinds, „⚠ n“."""
    errors = error_count(action)
    flag = (
        f'<span class="badge st-warn">{icon("warning", small=True)}{errors}</span>'
        if not action.valid
        else ""
    )
    tags = []
    if action.submission is not None:
        tags.append(f'<span class="tag act-fmt">{esc(action.submission.format)}</span>')
    tags += [f'<span class="tag">{esc(KIND_WORD[k])}</span>' for k in action.inputs]
    current = ' aria-current="page"' if selected else ""
    css = "list-item sel" if selected else "list-item"
    label = f"{action.name}, ungültig" if not action.valid else action.name
    return (
        f'<a class="{css}" href="/actions/{esc(action.name)}"{current} aria-label="{esc(label)}">'
        f'<div class="t">{esc(action.name)}{flag}</div>'
        f'<div class="d act-oneline">{esc(action.description or "–")}</div>'
        f'<div class="act-tags">{"".join(tags)}</div></a>'
    )


class ActionsPage:
    """State of one Actions page (one browser tab)."""

    def __init__(
        self,
        frame: Frame,
        api: ApiClient,
        *,
        name: str,
        tab: str,
        start: bool = False,
        zeile: int = 0,
    ) -> None:
        self.frame = frame
        self.api = api
        self.name = name
        self.tab = tab if tab in dict(TABS) else "uebersicht"
        self.want_start = start
        self.zeile = zeile
        self.editor: ActionEditor | None = None
        self.action: ActionInfo | None = None
        self.start_locked: str | None = None
        """Why „Action starten“ is locked on this service (None: the mask opens)."""

    async def build(self) -> None:
        with self.frame.content:
            self.dialog = FormDialog()
            self.mask = ActionStartMask(
                self.api, toast=self.frame.toast, on_closed=self._mask_closed
            )
            self.box = ui.element("div")
        await self._load()

    async def _load(self) -> None:
        self.box.clear()
        self.editor = None
        await load_into(
            self.box,
            self._actions,
            self._render,
            retry_href=clean_href(f"/actions/{self.name}" if self.name else "/actions"),
            skeleton=skeleton_html(6, shape="rows", reason="Die Actions werden geprüft …"),
        )

    async def _actions(self) -> list[ActionInfo]:
        actions = await self.api.list_actions()
        self.start_locked = await self._probe_start(actions)
        return actions

    async def _probe_start(self, actions: list[ActionInfo]) -> str | None:
        """One probe while the page builds: a service that locks `preview_action_start` cannot
        start actions yet (W4c-05 lifts it). The mock answers with a preview."""
        if not actions:
            return None
        try:
            await self.api.preview_action_start(
                ActionStartRequest(action=actions[0].name, project="")
            )
        except ApiException as exc:
            if exc.error.code is ErrorCode.NOT_ALLOWED:
                return START_LATER
        return None

    def _href(self) -> str:
        return f"/actions/{self.name}" if self.name else "/actions"

    # -- rendering ---------------------------------------------------------------------------

    async def _render(self, actions: list[ActionInfo]) -> None:
        if not actions:
            raw('<div class="page-head"><h1 tabindex="-1">Actions</h1></div>')
            raw(
                empty_state_html(
                    "bolt",
                    "Noch keine Actions",
                    "Eine Action ist eine Datei mit Auftrag, Abgabe und Eingabe-Arten im Ordner "
                    "actions des Workfolders. Leg die Start-Actions mit einem Klick an oder eine "
                    "eigene.",
                )
            )
            with (
                ui.element("div").classes("btn-row").style("justify-content:center;margin-top:12px")
            ):
                button(
                    "Start-Actions anlegen", self._create_start_actions, classes="btn primary"
                ).mark("start-actions")
                button("＋ Neue Action", self._new_dialog, classes="btn").mark("new-action")
            return
        more = len(actions) > MAX_SHOWN
        actions = actions[:MAX_SHOWN]
        names = [a.name for a in actions]
        selected = self.name if self.name in names else names[0]
        with ui.element("div").classes("split act-split"):
            with ui.element("nav").classes("subnav").props('aria-label="Actions"'):
                button("＋ Neue Action", self._new_dialog, classes="btn sk-new").mark("new-action")
                if more:
                    raw(
                        f'<p class="small muted" role="status" data-mark="actions-more">Gezeigt '
                        f"werden die ersten {MAX_SHOWN} Actions. Weitere liegen im Ordner "
                        "actions; räum ihn auf, damit alle erscheinen.</p>"
                    )
                self.list_box = raw("", tag="div", classes="list").mark("action-list")
            self.detail = ui.element("div")
        self._render_list(actions, selected)
        if self.name and self.name not in names:
            with self.detail:
                raw(
                    f'<div class="banner err" role="alert">{icon("error")}<div class="txt">'
                    f"<b>Action „{esc(self.name)}“ nicht gefunden.</b> Wähle links eine "
                    "Action.</div></div>"
                )
            return
        action = next(a for a in actions if a.name == selected)
        with self.detail:
            await self._render_detail(action)
        if self.want_start:
            self.want_start = False
            await self._open_start()

    def _render_list(self, actions: list[ActionInfo], selected: str) -> None:
        self.list_box.set_content("".join(action_item_html(a, a.name == selected) for a in actions))

    async def _render_detail(self, action: ActionInfo) -> None:
        self.action = action
        self.head = ui.element("div")
        self._render_head(action)
        tabs = []
        for key, label in TABS:
            current = ' class="active" aria-current="page"' if key == self.tab else ""
            count = (
                f' <span class="n">{len(action.issues)}</span>'
                if key == "datei" and action.issues
                else ""
            )
            tabs.append(
                f'<a{current} href="/actions/{esc(action.name)}?tab={key}">{esc(label)}{count}</a>'
            )
        raw(
            '<nav class="tabs" aria-label="Ansicht" style="margin-bottom:12px">'
            f"{''.join(tabs)}</nav>"
        )
        if self.tab == "datei":
            editor = ActionEditor(
                self.api, name=action.name, on_saved=self._saved, toast=self.frame.toast
            )
            if await editor.build():
                self.editor = editor
                editor.render_checks(action)
                if self.zeile > 0:
                    editor.goto_line(self.zeile)
        else:
            self.overview_box = ui.element("div")
            self._render_overview(action)

    def _render_head(self, action: ActionInfo) -> None:
        errors = [i for i in action.issues if i.severity is not Severity.WARNING]
        hints = [i for i in action.issues if i.severity is Severity.WARNING]
        if not action.valid:
            status = badge_html(Status("st-warn", "warning", f"{len(errors)} Fehler"))
        elif hints:
            word = "Hinweis" if len(hints) == 1 else "Hinweise"
            status = badge_html(CHECKED) + badge_html(
                Status("st-neutral", "info", f"{len(hints)} {word}")
            )
        else:
            status = badge_html(CHECKED)
        self.head.clear()
        with self.head:
            with ui.element("div").classes("page-head").style("margin-bottom:8px"):
                raw(
                    f'<h1 id="action-title" tabindex="-1">{esc(action.name)}</h1>'
                    f'<span class="tag">Action</span>{status}',
                    tag="div",
                    classes="row",
                )
                with ui.element("div").classes("actions"):
                    if action.valid and self.start_locked is None:
                        button("Action starten", self._open_start, classes="btn primary").mark(
                            "start-action"
                        ).props('id="start-action"')
                    else:
                        why = "action-blocked" if not action.valid else "start-later"
                        title = (
                            "Behebe zuerst die Fehler in der Datei."
                            if not action.valid
                            else self.start_locked or ""
                        )
                        button(
                            "Action starten",
                            classes="btn primary",
                            disabled=True,
                            title=title,
                        ).mark("start-action").props(f'aria-describedby="{why}"')
            raw(f'<p class="muted">{esc(action.description)}</p>')
            if action.valid and self.start_locked is not None:
                raw(
                    f'<p class="small muted" id="start-later" data-mark="start-later">'
                    f"{icon('lock', small=True)} {esc(self.start_locked)} Bis dahin kannst du "
                    "die Action hier ansehen, bearbeiten und neu anlegen.</p>"
                )
            if not action.valid:
                first = errors[0] if errors else action.issues[0]
                where = f"Zeile {first.line}: " if first.line else ""
                more = f" (und {len(errors) - 1} weitere)" if len(errors) > 1 else ""
                href = f"/actions/{esc(action.name)}?tab=datei" + (
                    f"&zeile={first.line}" if first.line else ""
                )
                raw(
                    '<div class="banner err banner-sm" role="alert" id="action-blocked" '
                    f'style="margin-bottom:12px">{icon("error")}<div class="txt"><b>{esc(where)}'
                    f"{esc(first.message)}{esc(more)}</b> Die Action lässt sich speichern, aber "
                    f'erst nach der Korrektur starten. <a href="{href}">Zur Stelle in der Datei'
                    "</a></div></div>"
                )

    def _render_overview(self, action: ActionInfo) -> None:
        self.overview_box.clear()
        tags = "".join(f'<span class="tag">{esc(KIND_WORD[k])}</span> ' for k in action.inputs)
        skills = (
            ", ".join(
                f'<a href="/skills/{esc(s)}" class="mono">{esc(s)}</a>' for s in action.skills
            )
            or "keine"
        )
        turns = "1 Turn" if action.turns == 1 else f"{action.turns} Turns"
        with self.overview_box:
            raw(
                '<dl class="kv act-kv" data-mark="action-overview">'
                f"<dt>Beschreibung</dt><dd>{esc(action.description or '–')}</dd>"
                f"<dt>Abgabe</dt><dd>{esc(submission_text(action.submission))}</dd>"
                f"<dt>Eingabe-Arten</dt><dd>{tags or esc(kinds_text(action))}</dd>"
                f"<dt>Skills</dt><dd>{skills}</dd>"
                f"<dt>Turns ohne Abgabe</dt><dd>{esc(turns)}, dann fragt arr einmal nach</dd>"
                "</dl>"
                '<h3 style="margin-top:16px">Auftrag</h3>'
                f'<div class="prose act-task-full">{markdown_html(action.task) or "–"}</div>'
            )

    # -- saving ------------------------------------------------------------------------------

    async def _saved(self, action: ActionInfo) -> None:
        """After saving: list badge and head show the new check; the editor stays."""
        self.action = action
        try:
            actions = await self.api.list_actions()
        except ApiException:
            actions = []
        if actions:
            self._render_list(actions, action.name)
        self._render_head(action)

    # -- start mask --------------------------------------------------------------------------

    async def _open_start(self) -> None:
        action = self.action
        if action is None:
            return
        if not action.valid:
            self.frame.toast("Behebe zuerst die Fehler in der Datei, dann lässt sie sich starten.")
            return
        try:
            settings = await self.api.get_workfolder_settings()
            projects = await self.api.list_projects()
        except ApiException as exc:
            self.frame.toast(exc.error.message, error=True)
            return
        if not projects:
            self.frame.toast("Leg zuerst ein Projekt an: Eine Action läuft immer in einem Projekt.")
            return
        defaults = start_defaults(action, settings, projects[0].name)
        await self.mask.open(action, defaults)
        ui.navigate.history.replace(f"/actions/{action.name}?start=1")

    def _mask_closed(self) -> None:
        if self.action is not None:
            tab = "?tab=datei" if self.tab == "datei" else ""
            ui.navigate.history.replace(f"/actions/{self.action.name}{tab}")

    # -- new action and the start actions ----------------------------------------------------

    async def _create_start_actions(self) -> None:
        """Create the missing start actions; an action with the same name stays as it is."""
        try:
            result = await self.api.install_start_actions()
        except ApiException as exc:
            self.frame.toast(exc.error.message, error=True)
            return
        self.frame.toast(result.message)
        await self._load()

    def _new_dialog(self) -> None:
        if self.editor is not None and self.editor.dirty:
            self.frame.toast(UNSAVED.format(path=self.editor.path), error=True)
            return
        fields: dict[str, Field] = {}

        def build() -> None:
            fields["name"] = Field(
                "Name",
                name="action-name",
                help_text="Kleinbuchstaben, Ziffern und „-“, z. B. lemma-pruefen. Er ist auch "
                "der Dateiname.",
                attrs='autocomplete="off"',
            )
            fields["description"] = Field(
                "Beschreibung",
                name="action-description",
                optional="optional",
                help_text="Ein Satz für dich: was die Action tut.",
                attrs='autocomplete="off"',
            )

        async def submit() -> str | None:
            request = CreateActionRequest(
                name=fields["name"].value.strip(),
                description=fields["description"].value.strip(),
            )
            try:
                result = await self.api.create_action(request)
            except ApiException as exc:
                fields["name"].set_error(exc.error.message)
                return "Die Action wurde nicht angelegt."
            self.frame.toast(result.message)
            ui.navigate.to(f"/actions/{result.action.name}?tab=datei")
            return None

        self.dialog.open("Neue Action", "Action anlegen", build, submit)


def register() -> None:
    """Register `/actions` and `/actions/<name>`."""

    async def show(name: str, tab: str, zustand: str, start: str, zeile: str) -> None:
        api = state_api(get_api(), zustand)
        use_screen_assets()
        use_actions_css()
        install_editor_js()
        version = int(max(p.stat().st_mtime for p in STATIC_DIR.iterdir()))
        ui.add_head_html(f'<script src="{STATIC_URL}/actions.js?v={version}" defer></script>')
        frame = Frame(
            api,
            active="actions",
            title=name or "Actions",
            crumbs=[("Actions", "/actions"), (name, None)] if name else None,
            focus="#action-title" if name and start != "1" else None,
        )
        await frame.start()
        page = ActionsPage(
            frame, api, name=name, tab=tab, start=start == "1", zeile=query_int(zeile, 6) or 0
        )
        await page.build()

    @ui.page("/actions")
    async def actions(tab: str = "", zustand: str = "", start: str = "", zeile: str = "") -> None:
        await show("", tab, zustand, start, zeile)

    @ui.page("/actions/{name}")
    async def action(
        name: str, tab: str = "", zustand: str = "", start: str = "", zeile: str = ""
    ) -> None:
        await show(name, tab, zustand, start, zeile)
