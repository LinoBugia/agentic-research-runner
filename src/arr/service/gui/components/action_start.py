"""Mask „Action starten“ (research-docs/11 §3.2a, §3.5; Auftrag W4c-01 §6.5, W4c-05): an
overlay with the 19 parameters of an action start, the input selection, a fixed summary and
„Start“.

A building block of its own: it gets one action and the standard values (`start_defaults`) and
gives a start request (`request()`); it does not know the page „Actions“, so a flow can use it
per action later. Starting has two steps: „Start“ checks the request and shows the preview of
the real plan (`preview_action_start`, „Das wird gestartet“); only „Jetzt starten“ under it
starts a run (`start_action_run`) with exactly the request of that preview and leads to the
run view. Any change to the mask takes the preview away. One click, one run: while the start
is under way the button is locked. Opening a page never starts anything. Problems of the
request stand at their field, and „Start“ is locked meanwhile; a refusal of the start with
problems puts them there as well, any other error stands as a sentence at the mask.

Values differing from your standards are marked („● geändert (Standard …) · zurücksetzen“, K7).
Text fields are checked when you leave them and by „Start“, never while you type; choices
once they have rested 500 ms (docs/08 K7). Only the answer of the newest check counts, and any
change makes a running check, a running „Start“ and a shown preview stale. Names that may come
from agents (inputs, runs, skipped entries) are shown escaped (`input_picker.shown`) and reach
attributes only as values, never through a prop text.
"""

import asyncio
import logging
import re
import zlib
from collections.abc import Callable
from typing import Any

from nicegui import background_tasks, ui

from arr.actions import number_text
from arr.models import Decider, Effort, Provider
from arr.service.api_client import ApiClient
from arr.service.api_models import (
    ActionInfo,
    ActionInput,
    ActionParamInfo,
    ActionStartPreview,
    ActionStartRequest,
    ActionSubmission,
    ApiException,
    ErrorCode,
    FieldIssue,
    ProfileInfo,
    ProjectInfo,
    SkillInfo,
    SkillKind,
    StartFolder,
    WorkfolderSettingsInfo,
)
from arr.service.gui.components.action_words import (
    DECIDER_WORD,
    KIND_WORD,
    PROVIDER_WORD,
    count_text,
    provider_of_model,
)
from arr.service.gui.components.base import button, esc, markdown_html, raw, set_disabled
from arr.service.gui.components.form import Field, checkbox
from arr.service.gui.components.input_picker import (
    InputPicker,
    one_line,
    shown,
    size_text,
    source_key,
)
from arr.service.gui.components.overlay import Overlay
from arr.service.gui.pages.neuer_run import (
    MODELS,
    duration_text,
    money_text,
    parse_duration,
    parse_money,
)

PARAMS: list[tuple[int, str, str]] = [
    (1, "action", "Action"),
    (2, "project", "Projekt"),
    (3, "name", "Name des Runs"),
    (4, "addition", "Zusatz zum Auftrag"),
    (5, "inputs", "Eingaben"),
    (6, "start_folder", "Startordner"),
    (7, "read_dirs", "Zusätzliche Lese-Ordner"),
    (8, "project_knowledge", "Projektwissen"),
    (9, "provider", "Anbieter"),
    (10, "model", "Modell"),
    (11, "auth", "Login-Profil"),
    (12, "effort", "Effort"),
    (13, "skills", "Skills"),
    (14, "tools", "Werkzeuge"),
    (15, "compact_at", "Auto-Compact"),
    (16, "wall_time_s", "Laufzeit"),
    (17, "turns_per_agent", "Turns je Agent"),
    (18, "budget_usd", "Budget"),
    (19, "decider", "Entscheider für Berechtigungen"),
]
"""The 19 parameters of research-docs/11 §3.2a: number, key in the mask, label."""
SECTIONS = [("Was läuft", 1, 4), ("Womit", 5, 8), ("Wer", 9, 15), ("Grenzen", 16, 19)]

FORMAT_WORD = {
    "text": "Text",
    "artifact": "Artefakt",
    "review": "Gutachten",
    "rating": "Bewertung",
    "list": "Liste",
    "decision": "Entscheidung",
}
EFFORTS = {
    Provider.CLAUDE: [Effort.LOW, Effort.MEDIUM, Effort.HIGH, Effort.XHIGH, Effort.MAX],
    Provider.CODEX: [Effort.MINIMAL, Effort.LOW, Effort.MEDIUM, Effort.HIGH, Effort.XHIGH],
}
DECIDERS = [Decider.GATEKEEPER_THEN_USER, Decider.USER, Decider.GATEKEEPER]
START_FOLDER_WORD = {
    StartFolder.EMPTY: "leer: nur die Eingaben",
    StartFolder.PROJECT: "Projekt: eine Kopie des Projekts, dazu die Eingaben",
}
TASK_SHORT = 180
UNEXPECTED = (
    "Beim Start ist ein unerwarteter Fehler aufgetreten; Einzelheiten stehen im Log des "
    "Dienstes. Versuche es noch einmal."
)
log = logging.getLogger(__name__)
CHECK_DELAY = 0.5
"""Seconds a choice must rest before it is checked (docs/08 K7)."""


def submission_text(sub: ActionSubmission | None) -> str:
    """„Gutachten (review)“, with name and choices."""
    if sub is None:
        return "–"
    text = f"{FORMAT_WORD.get(sub.format, sub.format)} ({sub.format})"
    if sub.name:
        text += f", benannt „{sub.name}“ (Fassungen)"
    if sub.choices:
        text += f", Wahl aus {', '.join(sub.choices)}"
    return text


def kinds_text(action: ActionInfo) -> str:
    """„Datei, Abgabe“ or „keine Eingaben“."""
    return ", ".join(KIND_WORD[k] for k in action.inputs) or "keine Eingaben"


def start_defaults(
    action: ActionInfo, settings: WorkfolderSettingsInfo, project: str
) -> ActionStartRequest:
    """The standard values of a start: agent and limits from `arr.yaml`, skills of the action,
    the rest as research-docs/11 §3.2a proposes (start folder empty, terminal on, web off,
    auto-compact at 60 %)."""
    std = settings.defaults.get(Provider.CLAUDE)
    return ActionStartRequest(
        action=action.name,
        project=project,
        provider=Provider.CLAUDE,
        model=std.model if std else None,
        auth=std.auth if std else None,
        effort=std.effort if std else None,
        skills=[n for n in action.skills if n not in action.skills_unusable],
        wall_time_s=settings.limits.wall_time_s or 7200,
        turns_per_agent=settings.limits.turns_per_agent or 40,
        budget_usd=settings.limits.budget_usd or 20.0,
        decider=settings.approvals.decider,
        approval_timeout_s=settings.approvals.timeout_s,
    )


class ActionStartMask:
    """The overlay „Action starten“; build once per page, `open(action, defaults)` to show."""

    def __init__(
        self,
        api: ApiClient,
        *,
        toast: Callable[..., Any] | None = None,
        on_closed: Callable[[], Any] | None = None,
    ) -> None:
        self.api = api
        self.toast = toast
        self.on_closed = on_closed
        self.picker = InputPicker(api, self._add_inputs)  # first: ⌘↩ finds it before the mask
        self.overlay = Overlay(marker="action-start", on_closed=self._closed)
        self.action: ActionInfo | None = None
        self.standard: ActionStartRequest | None = None
        self.req: dict[str, Any] = {}
        self.texts: dict[str, str] = {}
        self.fields: dict[str, Field] = {}
        self.errors: dict[str, ui.html] = {}
        self.row_errors: list[ui.html] = []
        self.issues: list[FieldIssue] = []
        self.local: dict[str, str] = {}
        self.preview: ActionStartPreview | None = None
        self.settings: WorkfolderSettingsInfo | None = None
        self.projects: list[ProjectInfo] = []
        self.profiles: list[ProfileInfo] = []
        self.tool_skills: list[SkillInfo] = []
        self.is_open = False
        self.preview_request: ActionStartRequest | None = None
        """The request whose preview is shown; „Jetzt starten“ starts exactly this one."""
        self.started: str | None = None
        """The run ID once „Jetzt starten“ has started a run (the mask starts no second)."""
        self._seq = 0  # number of the newest check; an older answer is dropped
        self._pending = 0  # number of the newest choice; a later one cancels the wait
        self._version = 0  # number of the newest change of the mask (checks don't count)
        self._preview_version = -1  # the version of the mask the shown preview belongs to
        self._unchecked = False  # text typed since the last check began
        self._launching = False
        self.start_error = ""
        with self.overlay.footer:
            self.overlay.cancel_button().mark("action-start-cancel")
            self.start_button = button(
                "Start", self.start, classes="btn primary", primary=True, key_hint="⌘↩"
            )
            self.start_button.mark("action-start-go").props('id="action-start-go"')

    # -- opening and closing -----------------------------------------------------------------

    async def open(self, action: ActionInfo, defaults: ActionStartRequest) -> None:
        """Fill the mask for `action` with `defaults` (the standards) and show it."""
        self.action = action
        await self._load_lists()
        # a tool skill of the action that is missing or broken is no standard: it stays out
        # (shown unchecked and locked, with the way out; Entscheidung 14 of the user)
        unusable = set(action.skills_unusable)
        defaults = defaults.model_copy(
            update={"skills": [n for n in defaults.skills if n not in unusable]}
        )
        self.standard = defaults
        self.req = defaults.model_dump()
        self.req["inputs"] = list(defaults.inputs)
        self.texts = {
            "name": defaults.name,
            "addition": defaults.addition,
            "compact_at": str(defaults.compact_at),
            "wall_time_s": duration_text(defaults.wall_time_s),
            "turns_per_agent": str(defaults.turns_per_agent),
            "budget_usd": money_text(defaults.budget_usd),
            "approval_timeout_s": duration_text(defaults.approval_timeout_s),
        }
        for param in action.params:  # W4c-07: one text per parameter, the standard first
            given = defaults.params.get(param.name)
            self.texts[param_key(param.name)] = given if given is not None else param_text(param)
        self.preview = None
        self.preview_request = None
        self.started = None
        self._launching = False
        self._unchecked = False
        self.start_error = ""
        self.issues = []
        self.local = {}
        self.overlay.set_title(f"Action starten · {action.name}", action.description)
        self._render()
        self.overlay.open()
        self.is_open = True
        await self.check()

    async def _load_lists(self) -> None:
        try:
            self.projects = await self.api.list_projects()
            self.profiles = await self.api.list_profiles()
            self.tool_skills = await self.api.list_skills(SkillKind.TOOL)
            self.settings = await self.api.get_workfolder_settings()
        except ApiException as exc:
            if self.toast is not None:
                self.toast(exc.error.message, error=True)

    def close(self) -> None:
        self.overlay.close()

    def _closed(self) -> None:
        self.is_open = False
        if self.on_closed is not None:
            self.on_closed()

    # -- the request -------------------------------------------------------------------------

    def request(self) -> ActionStartRequest | None:
        """The start request of the current values; None while a typed value is unreadable."""
        self.local = {}
        values = dict(self.req)
        values["name"] = self.texts["name"].strip()
        values["addition"] = self.texts["addition"]
        if self.action is not None:
            values["params"] = {
                p.name: self.texts.get(param_key(p.name), "") for p in self.action.params
            }
        parsed: dict[str, Any] = {
            "compact_at": _int(self.texts["compact_at"].strip().removesuffix("%").strip()),
            "wall_time_s": parse_duration(self.texts["wall_time_s"]),
            "turns_per_agent": _int(self.texts["turns_per_agent"]),
            "budget_usd": parse_money(self.texts["budget_usd"]),
            "approval_timeout_s": parse_duration(self.texts["approval_timeout_s"]),
        }
        hints = {
            "compact_at": "Gib eine ganze Zahl von 1 bis 100 an, z. B. 60.",
            "wall_time_s": "Gib eine Dauer an, z. B. 2 h oder 90 min.",
            "turns_per_agent": "Gib eine ganze Zahl an, z. B. 40.",
            "budget_usd": "Gib einen Betrag an, z. B. 20 $.",
            "approval_timeout_s": "Gib eine Frist an, z. B. 20 min.",
        }
        for key, value in parsed.items():
            if value is None:
                self.local[key] = hints[key]
            else:
                values[key] = value
        if self.local:
            return None
        return ActionStartRequest.model_validate(values)

    def _next_check(self) -> int:
        """A new check begins: answers of older ones no longer count."""
        self._seq += 1
        self._pending += 1  # a pending wait after a choice is covered by this check
        self._unchecked = False
        return self._seq

    async def check(self) -> None:
        """Check the request like the start would; errors to their fields, „Start“ locked.
        Only the newest check shows its answer (Review W4c-01 B11)."""
        seq = self._next_check()
        request = self.request()
        if request is None:
            issues: list[FieldIssue] = []
        else:
            try:
                result = await self.api.preview_action_start(request)
            except ApiException as exc:
                result = ActionStartPreview(
                    issues=[FieldIssue(path="action", message=exc.error.message)]
                )
            issues = result.issues
        if seq != self._seq:
            return  # a newer check or „Start“ began meanwhile
        self.issues = issues
        self._show_errors()
        self._render_summary()

    async def start(self) -> ActionStartPreview | None:
        """„Start“: check the request now (never with an older answer) and show the preview
        of exactly this request; nothing starts yet. Its answer counts unless the mask
        changed meanwhile (a check alone does not make it stale)."""
        self._next_check()
        version = self._version
        request = self.request()
        if request is None:
            self._show_errors()
            self._render_summary()
            return None
        try:
            result = await self.api.preview_action_start(request)
        except ApiException as exc:
            if version == self._version:
                self._set_start_error(exc.error.message)
            return None
        if version != self._version:
            return None  # the mask changed while the preview was planned
        self.issues = result.issues
        self._show_errors()
        self._render_summary()
        if not result.ok:
            return result
        self.preview = result
        self.preview_request = request
        self._preview_version = version
        self._render_preview(result)
        return result

    async def launch(self) -> str | None:
        """„Jetzt starten“: start the request of the shown preview, once, and go to its run.
        A refusal with problems puts them at their fields (the preview goes); any other error
        stands as a sentence at the mask. Returns the run ID."""
        request = self.preview_request
        if self._launching or self.started is not None or request is None:
            return None
        if self._preview_version != self._version or self.request() != request:
            self._clear_preview()  # the mask changed since the preview: nothing starts
            return None
        self._launching = True
        self._lock_launch(True)
        set_disabled(self.start_button, True)
        try:
            started = await self.api.start_action_run(request)
        except ApiException as exc:
            self._launching = False
            self._refused(exc)
            return None
        except Exception:
            log.exception("Action-Run nicht gestartet")
            self._launching = False
            self._clear_preview()
            self._show_errors()
            self._set_start_error(UNEXPECTED)
            return None
        self.started = started.run_id
        if self.toast is not None:
            self.toast("Run gestartet", ("Zum Run", f"/runs/{started.run_id}"))
        ui.navigate.to(f"/runs/{started.run_id}")
        return started.run_id

    def _refused(self, exc: ApiException) -> None:
        issues = list(exc.error.issues or [])
        self._clear_preview()
        if exc.error.code is ErrorCode.CONFIG_INVALID and issues:
            self._seq += 1  # an older check must not hide these problems
            self.issues = issues
            self._show_errors()
            self._render_summary()
            self._focus_first_problem()
            return
        self._show_errors()  # „Start“ as the checks say
        self._set_start_error(exc.error.message)

    def _set_start_error(self, message: str) -> None:
        """A sentence at the mask that stays until you change something."""
        self.start_error = message
        self.start_error_box.set_content(
            f'<div class="banner err" role="alert" data-mark="start-error" tabindex="-1" '
            f'id="act-start-error"><div class="txt"><b>Nicht gestartet.</b> {esc(message)}'
            "</div></div>"
            if message
            else ""
        )
        if message:
            self._focus("#act-start-error")

    def _focus_first_problem(self) -> None:
        """After a refusal: the first field with a problem, else the list of problems."""
        for issue in self.issues:
            field = self.fields.get(self._issue_key(issue))
            if field is not None:
                self._focus(f"#{field.input_id}")
                return
        self._focus("#act-checks")

    def _lock_launch(self, locked: bool) -> None:
        button_ = getattr(self, "launch_button", None)
        if button_ is not None and not button_.is_deleted:
            set_disabled(button_, locked)

    def _focus(self, selector: str) -> None:
        self.overlay.element.client.run_javascript(
            f"arr.whenEl({selector!r}, (el) => {{ el.scrollIntoView({{block: 'center'}}); "
            "el.focus({preventScroll: true}); })"
        )

    def back_to_mask(self) -> None:
        """„Zurück zur Maske“: the preview goes, the focus returns to „Start“."""
        self._clear_preview()
        self._focus("#action-start-go")

    # -- rendering ---------------------------------------------------------------------------

    def _render(self) -> None:
        assert self.action is not None
        self.fields = {}
        self.errors = {}
        self.overlay.body.clear()
        with self.overlay.body, ui.element("div").classes("act-grid").props("data-form-scope"):
            with ui.element("div").classes("act-form"):
                self.start_error_box = raw("", tag="div").mark("action-start-error")
                self.preview_box = ui.element("div").mark("action-preview")
                self._section_what()
                self._section_with()
                self.who_box = ui.element("section").classes("card act-sec")
                self._section_who()
                self._section_limits()
            with ui.element("aside").classes("act-side").props('aria-label="Zusammenfassung"'):
                raw("<h3>Zusammenfassung</h3>")
                self.summary_box = raw("", tag="div").props('aria-live="polite"')
                self.summary_box.mark("action-summary")

    def _param(self, key: str) -> ui.element:
        """The container of one parameter (`data-param`, one per row of PARAMS)."""
        return ui.element("div").classes("act-param").props(f'data-param="{key}"')

    def _error_slot(self, key: str) -> None:
        self.errors[key] = raw("", tag="span", classes="error").props(
            f'id="err-{key}" aria-live="polite"'
        )

    def _section_head(self, index: int) -> None:
        title, first, last = SECTIONS[index]
        raw(
            f'<h3 id="act-sec-{index}">{esc(title)} <span class="faint small">'
            f"Nr. {first}–{last}</span></h3>"
        )

    def _section_what(self) -> None:
        action = self.action
        assert action is not None
        with ui.element("section").classes("card act-sec"):
            self._section_head(0)
            with self._param("action"):
                raw(
                    '<span class="act-label">Action <span class="ico ico-sm" aria-hidden="true">'
                    f'lock</span></span><b class="mono">{esc(action.name)}</b> '
                    f'<span class="muted">{esc(action.description)}</span>'
                )
                self._error_slot("action")
            raw(self._from_action_html(action), tag="div")
            if action.params:
                self._params_block(action)
            with self._param("project"):
                options = [(p.name, f"{p.name} · {p.title}") for p in self.projects]
                if self.req["project"] not in [p.name for p in self.projects]:
                    options.insert(0, (self.req["project"], self.req["project"] or "– wählen –"))
                self.fields["project"] = Field(
                    "Projekt",
                    name="project",
                    kind="select",
                    value=self.req["project"],
                    options=options,
                    help_text="Woher Dateien, Ordner und Runs als Eingaben kommen.",
                    on_change=self._set_project,
                )
            with self._param("name"):
                self.fields["name"] = Field(
                    "Name des Runs",
                    name="name",
                    value=self.texts["name"],
                    optional="optional",
                    help_text=f"Ohne Namen: „{action.name} · Projekt“.",
                    on_change=lambda v: self._text("name", v),
                    on_commit=self._commit,
                    attrs='autocomplete="off"',
                )
            with self._param("addition"):
                self.fields["addition"] = Field(
                    "Zusatz zum Auftrag",
                    name="addition",
                    kind="textarea",
                    rows=4,
                    value=self.texts["addition"],
                    optional="optional",
                    help_text="Steht unter dem Auftrag der Action. Leer heißt: die Action läuft "
                    "nur mit ihrem Auftrag.",
                    on_change=lambda v: self._text("addition", v),
                    on_commit=self._commit,
                )

    def _params_block(self, action: ActionInfo) -> None:
        """„Parameter“ (W4c-07): one text field per `{{name}}` of the task, in task order,
        with the standard filled in; a field without standard is required. Name, `doc` and
        standard come from the file: escaped by `Field` (text and values)."""
        with ui.element("div").classes("act-params").props('data-mark="params"'):
            raw('<span class="act-label">Parameter</span>', tag="span")
            raw(
                '<span class="help">Werte für die Platzhalter im Auftrag; die Vorschau zeigt den '
                "Auftrag mit eingesetzten Werten.</span>",
                tag="span",
            )
            self._error_slot("params")  # a problem of all values together, e.g. the size
            for param in action.params:
                key = param_key(param.name)
                standard = param_text(param) if not param.required else None
                kind = "Zahl" if param.kind == "number" else "Text"
                self.fields[key] = Field(
                    param.name,
                    name=key,
                    value=self.texts[key],
                    optional="Pflichtfeld" if param.required else kind.lower(),
                    default=standard,
                    help_text=one_line(param.doc) or f"{kind}{_bounds_text(param)}.",
                    on_change=lambda v, k=key: self._text(k, v),
                    on_commit=self._commit,
                    attrs='autocomplete="off"'
                    + (' aria-required="true"' if param.required else ""),
                )

    def _from_action_html(self, action: ActionInfo) -> str:
        """Fixed by the action, shown only: task (short, unfolds), submission, kinds, turns."""
        short = " ".join(action.task.split())
        if len(short) > TASK_SHORT:
            short = short[:TASK_SHORT].rsplit(" ", 1)[0] + " …"
        turns = "1 Turn" if action.turns == 1 else f"{action.turns} Turns"
        return (
            '<div class="act-fixed" data-mark="from-action"><div class="small faint">Aus der '
            "Action, nur gezeigt</div>"
            f'<details class="act-task"><summary><b>Auftrag</b> · <span>{esc(short)}</span> '
            '<span class="faint small">(aufklappen)</span></summary>'
            f'<div class="prose small">{markdown_html(action.task)}</div></details>'
            '<dl class="kv-tight small">'
            f"<dt>Abgabe</dt><dd>{esc(submission_text(action.submission))}</dd>"
            f"<dt>Erlaubte Eingaben</dt><dd>{esc(kinds_text(action))}</dd>"
            f"<dt>Turns ohne Abgabe</dt><dd>{esc(turns)}, dann fragt arr einmal nach</dd>"
            "</dl></div>"
        )

    def _section_with(self) -> None:
        action = self.action
        assert action is not None
        with ui.element("section").classes("card act-sec"):
            self._section_head(1)
            with self._param("inputs"):
                raw('<span class="act-label">Eingaben</span>', tag="span")
                self.inputs_box = ui.element("div").classes("act-inputs")
                self._render_inputs()
                if action.inputs:
                    button("＋ Eingabe", self._open_picker, classes="btn btn-sm").mark(
                        "add-input"
                    ).props('id="add-input"')
                else:
                    button(
                        "＋ Eingabe",
                        classes="btn btn-sm",
                        disabled=True,
                        title="Diese Action nimmt keine Eingaben.",
                    ).mark("add-input")
                    raw('<span class="help">Diese Action nimmt keine Eingaben.</span>', tag="span")
                self._error_slot("inputs")
            with self._param("start_folder"):
                std = self.standard.start_folder if self.standard else StartFolder.EMPTY
                self.fields["start_folder"] = Field(
                    "Startordner",
                    name="start_folder",
                    kind="select",
                    value=self.req["start_folder"].value,
                    options=[(f.value, START_FOLDER_WORD[f]) for f in StartFolder],
                    default=std.value,
                    default_text="leer",
                    help_text="Die Eingaben liegen in beiden Fällen unter inputs/.",
                    on_change=lambda v: self._choose("start_folder", StartFolder(v)),
                )
            with self._param("read_dirs"):
                raw(
                    '<span class="act-label">Zusätzliche Lese-Ordner <span class="opt">optional'
                    "</span></span>",
                    tag="span",
                )
                self.dirs_box = ui.element("div").classes("act-dirs")
                self._render_dirs()
                raw(
                    '<span class="help">Der Agent darf sie lesen, ohne Kopie. Ihr Inhalt geht '
                    "als Kontext an den Anbieter des Agenten.</span>",
                    tag="span",
                )
                self._error_slot("read_dirs")
            with self._param("project_knowledge"):
                raw('<span class="act-label">Projektwissen</span>', tag="span")
                checkbox(
                    "Projektwissen mitgeben (aus der CLAUDE.md des Projekts, ohne die Abschnitte "
                    "von arr)",
                    checked=bool(self.req["project_knowledge"]),
                    on_change=lambda v: self._choose("project_knowledge", bool(v)),
                    marker="project-knowledge",
                    attrs='id="in-project-knowledge"',
                )
                self._flag("project_knowledge", "aus")

    def _section_who(self) -> None:
        self.who_box.clear()
        provider = Provider(self.req["provider"])
        std = self._std_agent(provider)
        with self.who_box:
            self._section_head(2)
            with self._param("provider"):
                self.fields["provider"] = Field(
                    "Anbieter",
                    name="provider",
                    kind="select",
                    value=provider.value,
                    options=[(p.value, PROVIDER_WORD[p]) for p in Provider],
                    default=Provider.CLAUDE.value,
                    default_text="Claude",
                    on_change=self._set_provider,
                )
            with self._param("model"):
                choices = {m: label for m, label in MODELS if provider_of_model(m) is provider}
                if std.get("model"):
                    choices.setdefault(std["model"], std["model"])
                if self.req["model"]:
                    choices.setdefault(self.req["model"], self.req["model"])
                self.fields["model"] = Field(
                    "Modell",
                    name="model",
                    kind="select",
                    value=self.req["model"] or "",
                    options=list(choices.items()),
                    default=std.get("model"),
                    default_text=choices.get(std.get("model") or "", std.get("model") or ""),
                    on_change=lambda v: self._choose("model", v),
                )
            with self._param("auth"):
                profiles = [p for p in self.profiles if p.provider is provider]
                options = [
                    (p.name, p.name + (" (gesperrt)" if p.disabled else "")) for p in profiles
                ]
                if self.req["auth"] and self.req["auth"] not in [p.name for p in profiles]:
                    options.insert(0, (self.req["auth"], self.req["auth"]))
                self.fields["auth"] = Field(
                    "Login-Profil",
                    name="auth",
                    kind="select",
                    value=self.req["auth"] or "",
                    options=options or [("", "– kein Profil –")],
                    default=std.get("auth"),
                    on_change=lambda v: self._choose("auth", v or None),
                )
            with self._param("effort"):
                effort = self.req["effort"]
                std_effort = std.get("effort")
                self.fields["effort"] = Field(
                    "Effort",
                    name="effort",
                    kind="select",
                    value=effort.value if effort else "",
                    options=[("", "Standard des Modells")]
                    + [(e.value, e.value) for e in EFFORTS[provider]],
                    default=std_effort.value if std_effort else "",
                    default_text=std_effort.value if std_effort else "des Modells",
                    on_change=lambda v: self._choose("effort", Effort(v) if v else None),
                )
            with self._param("skills"):
                self._skills_html()
            with self._param("tools"):
                raw('<span class="act-label">Werkzeuge</span>', tag="span")
                with ui.element("div").classes("row"):
                    checkbox(
                        "Terminal",
                        checked=bool(self.req["shell"]),
                        on_change=lambda v: self._choose("shell", bool(v)),
                        marker="tool-shell",
                        attrs='id="in-tool-shell"',
                    )
                    checkbox(
                        "Web",
                        checked=bool(self.req["web"]),
                        on_change=lambda v: self._choose("web", bool(v)),
                        marker="tool-web",
                        attrs='id="in-tool-web"',
                    )
                self._flag("tools", "Terminal an, Web aus")
                raw(
                    '<span class="help">Web an: der Agent darf Seiten laden; Gelesenes geht an '
                    "den Anbieter.</span>",
                    tag="span",
                )
            with self._param("compact_at"):
                self.fields["compact_at"] = Field(
                    "Auto-Compact bei (%)",
                    name="compact_at",
                    value=self.texts["compact_at"],
                    default="60",
                    default_text="60 %",
                    help_text="Ab diesem Anteil des Kontextfensters verdichtet arr die Sitzung.",
                    on_change=lambda v: self._text("compact_at", v),
                    on_commit=self._commit,
                    width="90px",
                )

    def _skills_html(self) -> None:
        action = self.action
        assert action is not None
        raw('<span class="act-label">Skills</span>', tag="span")
        if not self.tool_skills:
            raw('<span class="help">Keine Werkzeug-Skills im Workfolder.</span>', tag="span")
        known = {s.name for s in self.tool_skills}
        missing = [name for name in action.skills_unusable if name not in known]
        with ui.element("div").classes("act-skills"):
            for name in missing:  # named by the action, not in the workfolder
                self._locked_skill(name, from_action=True)
            for skill in self.tool_skills:
                if not skill.valid:
                    self._locked_skill(skill.name, from_action=skill.name in action.skills)
                    continue
                from_action = skill.name in action.skills
                note = " · aus der Action" if from_action else ""
                box = checkbox(
                    skill.name,
                    checked=skill.name in self.req["skills"],
                    on_change=lambda v, n=skill.name: self._skill(n, bool(v)),
                    marker=f"skill-{skill.name}",
                    attrs=f'id="in-skill-{dom_name(skill.name)}"',
                )
                if note:
                    with box:
                        raw(f'<span class="faint small">{esc(note)}</span>', tag="span")
        self._flag("skills", "die der Action")
        self._error_slot("skills")

    def _locked_skill(self, name: str, *, from_action: bool) -> None:
        """A tool skill that cannot be chosen: visible, unchecked, locked, with the way out."""
        dom = f"in-skill-{dom_name(name)}"
        box = checkbox(
            name,
            checked=False,
            on_change=lambda _v: None,
            marker=f"skill-{name}",
            attrs=f'id="{dom}" disabled aria-disabled="true" aria-describedby="{dom}-why"',
        )
        if from_action:
            with box:
                raw('<span class="faint small"> · aus der Action</span>', tag="span")
            reason = (
                f"„{esc(name)}“ fehlt oder ist ungültig. Repariere ihn unter "
                f'<a href="/skills/{esc(name)}">Skills</a> oder nimm ihn aus der Action (Reiter '
                "Datei); der Start lässt ihn bis dahin weg."
            )
        else:
            reason = (
                f'Ungültig: behebe ihn unter <a href="/skills/{esc(name)}">Skills</a>, dann '
                "lässt er sich wählen."
            )
        raw(f'<span class="small lock-reason" id="{dom}-why">{reason}</span>', tag="span").mark(
            f"skill-locked-{name}"
        )

    def _section_limits(self) -> None:
        std = self.standard
        assert std is not None
        with ui.element("section").classes("card act-sec"):
            self._section_head(3)
            with ui.element("div").classes("act-limits"):
                with self._param("wall_time_s"):
                    self.fields["wall_time_s"] = Field(
                        "Laufzeit",
                        name="wall_time_s",
                        value=self.texts["wall_time_s"],
                        default=duration_text(std.wall_time_s),
                        on_change=lambda v: self._text("wall_time_s", v),
                        on_commit=self._commit,
                        width="110px",
                    )
                with self._param("turns_per_agent"):
                    self.fields["turns_per_agent"] = Field(
                        "Turns je Agent",
                        name="turns_per_agent",
                        value=self.texts["turns_per_agent"],
                        default=str(std.turns_per_agent),
                        on_change=lambda v: self._text("turns_per_agent", v),
                        on_commit=self._commit,
                        width="110px",
                    )
                with self._param("budget_usd"):
                    self.fields["budget_usd"] = Field(
                        "Budget",
                        name="budget_usd",
                        value=self.texts["budget_usd"],
                        default=money_text(std.budget_usd),
                        help_text="Gilt auch bei Abo-Profilen über den rechnerischen Preis (≈).",
                        on_change=lambda v: self._text("budget_usd", v),
                        on_commit=self._commit,
                        width="110px",
                    )
            with self._param("decider"):
                self.fields["decider"] = Field(
                    "Entscheider für Berechtigungen",
                    name="decider",
                    kind="select",
                    value=Decider(self.req["decider"]).value,
                    options=[(d.value, DECIDER_WORD[d]) for d in DECIDERS],
                    default=std.decider.value,
                    default_text=DECIDER_WORD[std.decider],
                    on_change=lambda v: self._choose("decider", Decider(v)),
                )
                self.fields["approval_timeout_s"] = Field(
                    "Frist einer Anfrage",
                    name="approval_timeout_s",
                    value=self.texts["approval_timeout_s"],
                    default=duration_text(std.approval_timeout_s),
                    help_text="Danach gilt die Anfrage als abgelehnt.",
                    on_change=lambda v: self._text("approval_timeout_s", v),
                    on_commit=self._commit,
                    width="110px",
                )

    def _flag(self, key: str, standard: str) -> None:
        """„● geändert (Standard …)“ for values without a field of their own."""
        self.errors[f"flag-{key}"] = raw("", tag="span", classes="changed").props(
            f'data-mark="changed-{key}"'
        )
        self._render_flag(key, standard)

    def _render_flag(self, key: str, standard: str) -> None:
        slot = self.errors.get(f"flag-{key}")
        if slot is None:
            return
        slot.set_content(
            f"● geändert (Standard {esc(standard)})" if key in self._deviations_keys() else ""
        )

    def _render_flags(self) -> None:
        self._render_flag("project_knowledge", "aus")
        self._render_flag("tools", "Terminal an, Web aus")
        self._render_flag("skills", "die der Action")

    # -- inputs and folders ------------------------------------------------------------------

    def _render_inputs(self) -> None:
        self.inputs_box.clear()
        self.row_errors = []
        items: list[ActionInput] = self.req["inputs"]
        with self.inputs_box:
            if not items:
                raw('<p class="small muted">Noch keine Eingaben.</p>')
                return
            with ui.element("ul").classes("plain act-input-list"):
                for index, item in enumerate(items):
                    with (
                        ui.element("li")
                        .classes("act-input")
                        .props(f'id="input-{index}" data-mark="input-row"')
                    ):
                        extra = " · mit Protokollen" if item.with_transcripts else ""
                        # „daten/lemma.md“: two files of the project may share a name
                        name = item.path if item.kind.from_project and item.path else item.label
                        raw(
                            f'<span class="tag">{esc(KIND_WORD[item.kind])}</span>'
                            f'<span class="mono-wrap">{shown(name)}{esc(extra)}</span>'
                            f'<span class="faint small">{esc(size_text(item.size_bytes))}</span>',
                            tag="span",
                        )
                        button(
                            "Entfernen",
                            lambda i=index: self._remove_input(i),
                            classes="link-btn small",
                            title="Diese Eingabe entfernen",
                        ).mark(f"remove-input-{index}")
                        self.row_errors.append(
                            raw("", tag="span", classes="error").props(
                                f'id="err-input-{index}" data-mark="input-error"'
                            )
                        )

    async def _open_picker(self) -> None:
        if self.action is None:
            return
        await self.picker.open(self.action, self.req["project"])

    async def _add_inputs(self, items: list[ActionInput]) -> None:
        have = {source_key(i) for i in self.req["inputs"]}
        for item in items:
            key = source_key(item)
            if key in have:
                continue
            have.add(key)
            self.req["inputs"].append(item)
        self._render_inputs()
        self._changed()
        await self.check()
        self.overlay.element.client.run_javascript("arr.whenEl('#add-input', (b) => b.focus())")

    async def _remove_input(self, index: int) -> None:
        if 0 <= index < len(self.req["inputs"]):
            self.req["inputs"].pop(index)
        self._render_inputs()
        self._changed()
        await self.check()

    def _render_dirs(self) -> None:
        self.dirs_box.clear()
        with self.dirs_box:
            for folder in self.req["read_dirs"]:
                with ui.element("span").classes("dir"):
                    raw(esc(folder), tag="span")
                    button(
                        "×",
                        lambda f=folder: self._remove_dir(f),
                        classes="icon-btn",
                        title=f"{folder} entfernen",
                    )
            with ui.element("div").classes("dir-add"):
                box = ui.element("input").props(
                    'type="text" placeholder="~/Documents/…" id="dir-new" '
                    'aria-label="Lese-Ordner hinzufügen"'
                )
                value = {"text": ""}
                box.on(
                    "input",
                    lambda e: value.__setitem__("text", str(e.args)),
                    js_handler="(e) => emit(e.target.value)",
                )
                box.on("keydown.enter", lambda _e: self._add_dir(value["text"]))
                button(
                    "＋",
                    lambda: self._add_dir(value["text"]),
                    classes="btn btn-sm",
                    title="Lese-Ordner hinzufügen",
                ).mark("add-dir")

    async def _add_dir(self, folder: str) -> None:
        folder = folder.strip()
        if folder and folder not in self.req["read_dirs"]:
            self.req["read_dirs"].append(folder)
        self._render_dirs()
        self._changed()
        await self.check()

    async def _remove_dir(self, folder: str) -> None:
        self.req["read_dirs"] = [f for f in self.req["read_dirs"] if f != folder]
        self._render_dirs()
        self._changed()
        await self.check()

    # -- changes -----------------------------------------------------------------------------

    def _clear_preview(self) -> None:
        self.preview = None
        self.preview_request = None
        self.preview_box.clear()

    def _changed(self) -> None:
        """Any change, typed text too, makes a running check or „Start“ and a shown preview
        stale (Review W4c-05 B1): their answers no longer count, the preview goes. It also
        ends a start error. Only a change counts here, never a check (Review W4c-05 B10)."""
        self._seq += 1
        self._version += 1
        if self.preview is not None or self.preview_request is not None:
            self._clear_preview()
        if self.start_error:
            self._set_start_error("")

    def _text(self, key: str, value: str) -> None:
        """Typing never checks (docs/08 K7): the field is checked when you leave it, and
        „Start“ checks it; meanwhile „Start“ stays usable. An event with the same value
        (a field reports `change` when it loses the focus) is no change (Review W4c-05 B10)."""
        if self.texts.get(key) == value:
            return
        self.texts[key] = value
        self._changed()
        self._unchecked = True
        set_disabled(self.start_button, False)

    def _schedule(self) -> None:
        """Check now (handlers of fields are synchronous: „zurücksetzen“ calls them so)."""
        background_tasks.create(self.check(), name="arr-action-check")

    def _commit(self) -> None:
        """A text field was left (or reset): check it."""
        self._schedule()

    def _check_soon(self) -> None:
        """A choice changed: check once choices have rested `CHECK_DELAY` (docs/08 K7)."""
        self._pending += 1
        background_tasks.create(self._check_later(self._pending), name="arr-action-check-later")

    async def _check_later(self, pending: int) -> None:
        await self._pause()
        if pending == self._pending and self.is_open:
            await self.check()

    async def _pause(self) -> None:
        await asyncio.sleep(CHECK_DELAY)

    def _choose(self, key: str, value: Any) -> None:
        self.req[key] = value
        self._changed()
        self._render_flags()
        self._check_soon()

    def _skill(self, name: str, on: bool) -> None:
        skills = [s for s in self.req["skills"] if s != name]
        if on:
            skills.append(name)
        self._choose("skills", skills)

    def _set_project(self, value: str) -> None:
        if value != self.req["project"] and self.req["inputs"]:
            if self.toast is not None:
                self.toast("Die Eingaben gehörten zum vorigen Projekt und wurden entfernt.")
            self.req["inputs"] = []
            self._render_inputs()
        self._choose("project", value)

    def _std_agent(self, provider: Provider) -> dict[str, Any]:
        """Standard model, profile and effort of `provider` (from `arr.yaml`)."""
        std = self.settings.defaults.get(provider) if self.settings else None
        if std is None:
            return {}
        return {"model": std.model, "auth": std.auth, "effort": std.effort}

    def _set_provider(self, value: str) -> None:
        provider = Provider(value)
        if provider.value == Provider(self.req["provider"]).value:
            return
        std = self._std_agent(provider)
        self.req.update(
            provider=provider,
            model=std.get("model"),
            auth=std.get("auth"),
            effort=std.get("effort"),
        )
        self._changed()
        self._section_who()
        self._check_soon()

    # -- errors, summary, preview ------------------------------------------------------------

    def _issue_key(self, issue: FieldIssue) -> str:
        return issue.path.split("[")[0]

    def _show_errors(self) -> None:
        messages: dict[str, list[str]] = {}
        for issue in self.issues:
            messages.setdefault(self._issue_key(issue), []).append(issue.message)
        for key, message in self.local.items():
            messages.setdefault(key, []).append(message)
        for key, field in self.fields.items():
            field.set_error(" ".join(messages.get(key, [])) or None)
        for key, slot in self.errors.items():
            if key.startswith("flag-"):
                continue
            slot.set_content(esc(" ".join(messages.get(key, []))))
        rows = {}
        for issue in self.issues:
            if issue.path.startswith("inputs["):
                rows[issue.path[7:-1]] = issue.message
        for index, slot in enumerate(self.row_errors):
            slot.set_content(esc(rows.get(str(index), "")))
        blocked = bool(self.issues or self.local)
        set_disabled(self.start_button, blocked and not self._unchecked)
        if blocked:
            self.start_button.props('aria-describedby="act-checks"')
        else:
            self.start_button.props(remove="aria-describedby")

    def _deviations(self) -> list[str]:
        """Values that differ from your standards, as short lines."""
        std = self.standard
        if std is None:
            return []
        req = self.req
        out = []
        if Provider(req["provider"]) is not std.provider:
            out.append(f"Anbieter {PROVIDER_WORD[Provider(req['provider'])]}")
        if req["model"] != std.model and Provider(req["provider"]) is std.provider:
            out.append(f"Modell {req['model']}")
        if req["auth"] != std.auth and Provider(req["provider"]) is std.provider:
            out.append(f"Profil {req['auth']}")
        if req["effort"] != std.effort and Provider(req["provider"]) is std.provider:
            effort = req["effort"].value if req["effort"] else "Standard des Modells"
            out.append(f"Effort {effort}")
        if StartFolder(req["start_folder"]) is not std.start_folder:
            out.append("Startordner: Projekt")
        if req["read_dirs"]:
            out.append(f"Lese-Ordner: {', '.join(req['read_dirs'])}")
        if bool(req["project_knowledge"]) != std.project_knowledge:
            out.append("Projektwissen an")
        if sorted(req["skills"]) != sorted(std.skills):
            out.append(f"Skills: {', '.join(req['skills']) or 'keine'}")
        if bool(req["web"]) != std.web:
            out.append("Web an" if req["web"] else "Web aus")
        if bool(req["shell"]) != std.shell:
            out.append("Terminal aus" if not req["shell"] else "Terminal an")
        for key, label in (
            ("compact_at", "Auto-Compact"),
            ("wall_time_s", "Laufzeit"),
            ("turns_per_agent", "Turns je Agent"),
            ("budget_usd", "Budget"),
        ):
            if self.texts[key].strip() != self._std_text(key):
                out.append(f"{label} {self.texts[key].strip()}")
        if Decider(req["decider"]) is not std.decider:
            out.append(f"Entscheider: {DECIDER_WORD[Decider(req['decider'])]}")
        if self.texts["approval_timeout_s"].strip() != duration_text(std.approval_timeout_s):
            out.append(f"Frist {self.texts['approval_timeout_s'].strip()}")
        for param in self.action.params if self.action else []:
            if param.required:
                continue
            value = self.texts.get(param_key(param.name), "").strip()
            if value and value != param_text(param):
                out.append(f"{param.name} = {value}")
        return out

    def _std_text(self, key: str) -> str:
        std = self.standard
        assert std is not None
        return {
            "compact_at": str(std.compact_at),
            "wall_time_s": duration_text(std.wall_time_s),
            "turns_per_agent": str(std.turns_per_agent),
            "budget_usd": money_text(std.budget_usd),
        }[key]

    def _deviations_keys(self) -> set[str]:
        std = self.standard
        if std is None:
            return set()
        keys = set()
        if bool(self.req["project_knowledge"]) != std.project_knowledge:
            keys.add("project_knowledge")
        if bool(self.req["web"]) != std.web or bool(self.req["shell"]) != std.shell:
            keys.add("tools")
        if sorted(self.req["skills"]) != sorted(std.skills):
            keys.add("skills")
        return keys

    def _render_summary(self) -> None:
        action = self.action
        if action is None:
            return
        req = self.req
        name = self.texts["name"].strip() or f"{action.name} · {req['project']}"
        inputs: list[ActionInput] = req["inputs"]
        kinds = sorted({KIND_WORD[i.kind] for i in inputs})
        input_text = f"{len(inputs)} ({', '.join(kinds)})" if inputs else "keine"
        folder = "leer" if StartFolder(req["start_folder"]) is StartFolder.EMPTY else "Projekt"
        effort = req["effort"].value if req["effort"] else "Standard"
        tools = ("Terminal" if req["shell"] else "kein Terminal") + (
            ", Web" if req["web"] else ", ohne Web"
        )
        lines = [
            ("Run", f"{name}"),
            ("Action", f"{action.name} in {req['project']}"),
            (
                "Agent",
                f"{PROVIDER_WORD[Provider(req['provider'])]} · {req['model'] or '–'} · "
                f"{req['auth'] or '–'} · Effort {effort}",
            ),
            ("Werkzeuge", tools),
            ("Eingaben", f"{input_text} · Startordner {folder}"),
            (
                "Grenzen",
                f"{self.texts['wall_time_s']} · {self.texts['turns_per_agent']} Turns · "
                f"{self.texts['budget_usd']}",
            ),
            ("Zusatz", "ja" if self.texts["addition"].strip() else "keiner"),
        ]
        if action.params:
            shown_values = [
                f"{p.name} = "
                + (self.texts.get(param_key(p.name), "").strip() or param_text(p) or "–")
                for p in action.params
            ]
            lines.append(("Parameter", " · ".join(shown_values)))
        rows = "".join(f"<dt>{esc(k)}</dt><dd>{shown(v)}</dd>" for k, v in lines)
        devs = self._deviations()
        if devs:
            items = "".join(f"<li>{esc(d)}</li>" for d in devs)
            dev_html = (
                f'<div class="dev small" data-mark="deviations"><b>⚠ '
                f"{count_text(len(devs), 'Abweichung', 'Abweichungen')} von deinen Standards</b>"
                f"<ul>{items}</ul></div>"
            )
        else:
            dev_html = (
                '<p class="small ok-text" data-mark="deviations">✓ Keine Abweichungen von deinen '
                "Standards</p>"
            )
        problems = [(i.path.split("[")[0], i.message) for i in self.issues]
        problems += list(self.local.items())
        if problems:
            items = "".join(
                f'<li><a href="#" data-jump="f-{esc(key)}">{esc(message)}</a></li>'
                if key in self.fields
                else f"<li>{esc(message)}</li>"
                for key, message in problems
            )
            checks = (
                '<div class="act-checks" id="act-checks" role="status" tabindex="-1">'
                f'<b class="error">'
                f"✕ {len(problems)} Fehler: Start gesperrt</b><ul>{items}</ul></div>"
            )
        else:
            checks = (
                '<div class="act-checks" id="act-checks" role="status" tabindex="-1">'
                '<span class="ok-text">'
                "✓ Bereit. „Start“ zeigt die Vorschau.</span></div>"
            )
        self.summary_box.set_content(
            f'<dl class="kv-tight small">{rows}</dl>{dev_html}{checks}'
            '<p class="small muted">„Start“ zeigt zuerst, was gestartet wird; der Run beginnt '
            "erst mit „Jetzt starten“.</p>"
        )

    def _render_preview(self, preview: ActionStartPreview) -> None:
        self.preview_box.clear()
        if preview.inputs:
            rows = "".join(
                f"<tr><td>{esc(KIND_WORD[i.kind])}</td><td>{shown(i.source)}</td>"
                f'<td class="mono">{shown(i.target)}</td><td>{esc(files_text(i.files))}</td>'
                f"<td>{esc(size_text(i.size_bytes))}</td></tr>"
                for i in preview.inputs
            )
            inputs = (
                '<table class="tbl compact"><thead><tr><th>Art</th><th>Quelle</th>'
                "<th>Ziel im Startordner</th><th>Dateien</th><th>Größe</th></tr></thead>"
                f"<tbody>{rows}</tbody></table>"
            )
            skipped = "".join(
                f'<p class="small" data-mark="preview-skipped">Nicht kopiert aus '
                f'<span class="mono">{shown(i.target)}</span>:</p><ul class="small">'
                + "".join(f"<li>{shown(line)}</li>" for line in i.skipped)
                + "</ul>"
                for i in preview.inputs
                if i.skipped
            )
            inputs += skipped
        else:
            inputs = '<p class="small muted">Keine Eingaben.</p>'
        outline = "".join(f"<li>{shown(line)}</li>" for line in preview.context_outline)
        addition = (
            f'<div class="prose small act-addition">{markdown_html(preview.addition)}</div>'
            if preview.addition
            else '<p class="small muted">Kein Zusatz: die Action läuft nur mit ihrem Auftrag.</p>'
        )
        agent = "".join(f"<li>{shown(line)}</li>" for line in preview.agent)
        limits = "".join(f"<li>{shown(line)}</li>" for line in preview.limits)
        with self.preview_box, ui.element("section").classes("card act-preview"):
            raw(
                '<div data-mark="preview">'
                '<h3 id="act-preview-h" tabindex="-1">Das wird gestartet</h3>'
                '<p class="small">Prüfe die Angaben. Erst „Jetzt starten“ legt den Run '
                f"„{shown(preview.run_name)}“ an und kopiert die Eingaben.</p>"
                f"<h4>Startordner</h4><p class='small'>{shown(preview.start_folder)}</p>"
                f"<h4>Eingaben</h4>{inputs}"
                f'<h4>Kontextdatei (Gliederung)</h4><ol class="small">{outline}</ol>'
                f'<h4>Auftrag</h4><div class="prose small">{markdown_html(preview.task)}</div>'
                f"<h4>Zusatz zum Auftrag</h4>{addition}"
                f'<h4>Agent</h4><ul class="small">{agent}</ul>'
                f'<h4>Grenzen</h4><ul class="small">{limits}</ul>'
                "</div>"
            )
            with ui.element("div").classes("btn-row act-launch"):
                self.launch_button = button("Jetzt starten", self.launch, classes="btn primary")
                self.launch_button.mark("action-launch")
                button("Zurück zur Maske", self.back_to_mask, classes="btn").mark("action-back")
        self.overlay.element.client.run_javascript(
            "arr.whenEl('#act-preview-h', (h) => { h.scrollIntoView({block: 'start'}); "
            "h.focus({preventScroll: true}); })"
        )


def param_key(name: str) -> str:
    """The key of a parameter in the mask: its field, its text and its problems
    (`params.<name>`, as the plan names the field)."""
    return f"params.{name}"


def param_text(param: ActionParamInfo) -> str:
    """The standard of a parameter as the field shows it („5“, not „5.0“); empty without."""
    if param.default is None:
        return ""
    if isinstance(param.default, (int, float)) and not isinstance(param.default, bool):
        return number_text(param.default)
    return str(param.default)


def _bounds_text(param: ActionParamInfo) -> str:
    low = number_text(param.min) if param.min is not None else None
    high = number_text(param.max) if param.max is not None else None
    if low is not None and high is not None:
        return f" von {low} bis {high}"
    if low is not None:
        return f" ab {low}"
    return f" bis {high}" if high is not None else ""


def dom_name(name: str) -> str:
    """A name as part of an element ID: as it is when it is a plain slug, else its checksum
    (an ID goes into a prop text, which must never carry text from files)."""
    if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name):
        return name
    return f"x{zlib.crc32(name.encode()):08x}"


def files_text(files: int | None) -> str:
    """„1 Datei“, „12 Dateien“, empty when unknown."""
    return "" if files is None else count_text(files, "Datei", "Dateien")


def _int(text: str) -> int | None:
    value = text.strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) < 7 else None
