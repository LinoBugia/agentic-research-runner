"""Skills for Claude Code in one project (W4c-02, docs/11 §3.5 „Projekte“).

On top the choice „Alle Skills“ (`skills: all` in `project.yaml`) or „Auswahl“ (a list); below
one checkbox per skill with name, kind and description in one line. Only skills Claude Code may
get are offered (audience `user` or `both`); the skill `arr` is required, checked and locked.
With „Alle Skills“ every box is checked and locked. A change applies at once.

`ProjectSkillsPanel` needs only an `ApiClient` and the name of a project.
"""

from collections.abc import Callable
from typing import Any

from nicegui import ui

from arr.service.api_client import ApiClient
from arr.service.api_models import ApiException, ProjectSkills, SetProjectSkillsRequest
from arr.service.gui.components.base import esc, icon, raw
from arr.service.gui.components.form import on_value, radio
from arr.service.gui.pages.skills import KIND_TAG

INTRO = (
    "Welche Skills Claude Code in diesem Projekt kennt. Angeboten werden nur Skills für Claude "
    "Code; Skills nur für Research-Agenten erscheinen hier nicht."
)
EFFECT = (
    "Im Prototyp ändern sich nur die Beispieldaten. In der fertigen App schreibt arr die Wahl in "
    "die project.yaml und setzt die Verweise unter .claude/skills/ neu; sie gilt ab der nächsten "
    "Sitzung von Claude Code."
)


class ProjectSkillsPanel:
    """The area „Skills für Claude Code“ of one project."""

    def __init__(
        self,
        api: ApiClient,
        project: str,
        *,
        toast: Callable[[str], Any],
        group: str = "skills-mode",
    ) -> None:
        self.api = api
        self.project = project
        self.toast = toast
        self.data: ProjectSkills | None = None
        self.group = group  # name of the radio group „Alle Skills“ / „Auswahl“

    async def build(self, data: ProjectSkills | None = None) -> bool:
        """Load (unless given) and build; False with a message if it cannot be read."""
        if data is None:
            try:
                data = await self.api.get_project_skills(self.project)
            except ApiException as exc:
                raw(
                    f'<div class="banner err banner-sm" role="alert">{icon("error")}'
                    f'<div class="txt"><b>{esc(exc.error.message)}</b></div></div>'
                ).mark("skills-refused")
                return False
        self.data = data
        with ui.element("section").classes("pskills").mark("pskills"):
            raw("<h3>Skills für Claude Code</h3>")
            raw(f'<p class="small">{esc(INTRO)}</p>')
            self.mode_box = (
                ui.element("fieldset").classes("pskills-mode").props('aria-label="Welche Skills"')
            )
            self.list_box = ui.element("div").classes("pskills-list").mark("pskills-list")
            self.hidden_box = ui.element("div")
            raw(f'<p class="small muted">{esc(EFFECT)}</p>')
            self.status = (
                raw("", tag="div", classes="small ed-status")
                .props('role="status" aria-live="polite"')
                .mark("pskills-status")
            )
        self._render()
        return True

    def _render(self) -> None:
        data = self.data
        assert data is not None
        self.mode_box.clear()
        with self.mode_box:
            for value, label, help_text in (
                ("all", "Alle Skills", "auch Skills, die später dazukommen"),
                ("list", "Auswahl", "nur die angehakten"),
            ):
                with ui.element("label").classes("inline pskills-choice"):
                    radio(
                        self.group,
                        value,
                        checked=data.mode == value,
                        on_change=self._set_mode,
                    )
                    raw(
                        f"<b>{esc(label)}</b> <span class='faint small'>{esc(help_text)}</span>",
                        tag="span",
                    )
        self.list_box.clear()
        with self.list_box:
            for skill in data.skills:
                with ui.element("label").classes("pskill" + (" locked" if skill.locked else "")):
                    box = ui.element("input").props(
                        f'type="checkbox" data-skill="{esc(skill.name)}"'
                    )
                    box.mark(f"pskill-{skill.name}")
                    if skill.active:
                        box.props("checked")
                    if skill.locked:
                        box.props(
                            f'disabled aria-disabled="true" title="{esc(skill.reason or "")}"'
                        )
                    else:
                        on_value(
                            box,
                            lambda value, name=skill.name: self._toggle(name, value == "true"),
                            checkbox=True,
                        )
                    reason = ""
                    if skill.locked and skill.reason and skill.name == "arr":
                        reason = f'<span class="faint small pskill-why">{esc(skill.reason)}</span>'
                    raw(
                        f'<span class="mono b">{esc(skill.name)}</span>'
                        f'<span class="tag">{esc(KIND_TAG.get(skill.kind, skill.kind))}</span>'
                        f'<span class="muted small pskill-d" title="{esc(skill.description)}">'
                        f"{esc(skill.description)}</span>{reason}",
                        tag="span",
                        classes="pskill-line",
                    )
        self.hidden_box.clear()
        if data.hidden:
            with self.hidden_box:
                names = ", ".join(esc(n) for n in data.hidden)
                raw(
                    '<p class="small muted" data-hidden-skills>Nur für Research-Agenten, hier '
                    f'nicht angeboten: <span class="mono">{names}</span>.</p>'
                )

    async def _apply(self, request: SetProjectSkillsRequest) -> None:
        try:
            self.data = await self.api.set_project_skills(self.project, request)
        except ApiException as exc:
            self.status.set_content(f'<span class="error">{esc(exc.error.message)}</span>')
            self._render()
            return
        active = sum(1 for s in self.data.skills if s.active)
        total = len(self.data.skills)
        what = "Alle Skills" if self.data.mode == "all" else "Auswahl"
        self.status.set_content(
            f'<span class="ok-text">{esc(f"Gespeichert: {what}, {active} von {total} aktiv.")}'
            "</span>"
        )
        self._render()

    async def _set_mode(self, mode: str) -> None:
        assert self.data is not None
        if mode == self.data.mode:
            return
        active = [s.name for s in self.data.skills if s.active]
        await self._apply(
            SetProjectSkillsRequest(mode="all" if mode == "all" else "list", skills=active)
        )

    async def _toggle(self, name: str, active: bool) -> None:
        assert self.data is not None
        chosen = {s.name for s in self.data.skills if s.active}
        if active:
            chosen.add(name)
        else:
            chosen.discard(name)
        names = [s.name for s in self.data.skills if s.name in chosen]
        await self._apply(SetProjectSkillsRequest(mode="list", skills=names))
