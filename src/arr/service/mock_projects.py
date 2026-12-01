"""Project prototype on the sample data (W4c-02): CLAUDE.md with arr's blocks, skills per
project, „In VS Code öffnen“. `MockApi` hands its calls to `ProjectsProto`; nothing here
touches the disk or starts a program.

The text functions (`insert_block`, `remove_block`, `context_issues`) are pure and meant to
serve the real service later. arr's sections of a CLAUDE.md are marked blocks
`<!-- arr:KIND -->…<!-- /arr:KIND -->` (docs/11 §3.4); `BLOCK_KINDS` lists the kinds with
title and text, so more can follow (MCP tools, skills). Today there is one: `user-agent`.

Sample states follow the position of a project in the list, not its name (the four data sets
have different names): the first has the arr block and all skills, the second no arr block
(off on purpose) and a selection, the third a mark without its partner. Projects added later
start like the first.
"""

from dataclasses import dataclass, field
from typing import Literal

from arr.errors import ArrError
from arr.service.api_models import (
    Action,
    ApiException,
    ContextBlock,
    ContextIssue,
    ErrorCode,
    OpenFolderResult,
    ProjectCheck,
    ProjectContext,
    ProjectInfo,
    ProjectSkill,
    ProjectSkills,
    SaveProjectContextRequest,
    SetContextBlockRequest,
    SetProjectSkillsRequest,
    Severity,
    SkillInfo,
)
from arr.service.real_api.skill_files import version_of
from arr.skills import MAX_SKILL_FILE_BYTES
from arr.workfolder import USER_AGENT_BLOCK, block_span, read_template, replace_block

Audience = Literal["user", "research", "both"]


@dataclass(frozen=True)
class BlockKind:
    """One kind of section arr inserts into a project's CLAUDE.md."""

    kind: str
    title: str
    description: str
    off_hint: str
    text: str  # the block as arr inserts it, marks included


def marks(kind: str) -> tuple[str, str]:
    """Opening and closing mark of a block (as `arr.workfolder` writes them)."""
    return f"<!-- arr:{kind} -->", f"<!-- /arr:{kind} -->"


def _template_block(kind: str) -> str:
    template = read_template("project", "CLAUDE.md")
    span = block_span(template, kind)
    assert span is not None, f"template without {kind} block"
    return template[span[0] : span[1]]


BLOCK_KINDS: list[BlockKind] = [
    BlockKind(
        kind=USER_AGENT_BLOCK,
        title="Arbeiten mit arr",
        description="Hinweise für Claude Code: wie es Runs anlegt, auf deine Freigabe wartet "
        "und Ergebnisse liest.",
        off_hint="Aus: Claude Code kennt in diesem Projekt die Hinweise zu arr nicht. Das zählt "
        "nicht als unvollständig, und „Reparieren“ fügt den Block nicht wieder ein.",
        text=_template_block(USER_AGENT_BLOCK),
    ),
]
BLOCKS = {b.kind: b for b in BLOCK_KINDS}
ARR_SKILL = "arr"
ARR_REASON = "Pflicht: Über diesen Skill arbeitet Claude Code mit arr."
ALL_REASON = "„Alle Skills“ ist gewählt."


# --- pure text functions --------------------------------------------------------------------


def context_issues(text: str) -> list[ContextIssue]:
    """Marks without their partner, with the line of the lone mark and a German sentence."""
    issues = []
    for kind in BLOCKS:
        try:
            block_span(text, kind)
        except ArrError as exc:
            opening, closing = marks(kind)
            at = text.find(opening)
            if at < 0:
                at = text.find(closing)
            line = text.count("\n", 0, max(at, 0)) + 1
            issues.append(ContextIssue(kind=kind, line=line, message=str(exc)))
    return issues


def has_block(text: str, kind: str) -> bool:
    """Whether the text holds a complete block of this kind (False for a lone mark)."""
    try:
        return block_span(text, kind) is not None
    except ArrError:
        return False


def insert_block(text: str, kind: str) -> str:
    """Append arr's block of this kind at the end; a text that has it stays the same."""
    if has_block(text, kind):
        return text
    return replace_block(text, kind, BLOCKS[kind].text)


def remove_block(text: str, kind: str) -> str:
    """Take every block of this kind out (as `replace_block` keeps only one); the text around
    stays as it is, up to blank lines at the seams."""
    while (span := block_span(text, kind)) is not None:
        text = _cut(text, span)
    return text


def _cut(text: str, span: tuple[int, int]) -> str:
    head, tail = text[: span[0]], text[span[1] :]
    cut = head.rstrip(" \t")
    if not cut or cut.endswith("\n"):
        head = cut  # spaces in front of the mark on its own line
    head, tail = head.rstrip("\n"), tail.lstrip("\n")
    if head and tail:
        return f"{head}\n\n{tail}"
    if head:
        return head + "\n"
    return tail


# --- sample data ----------------------------------------------------------------------------


AUDIENCES: dict[str, Audience] = {
    "arr": "user",
    "sympy-check": "research",  # the case „only for research agents“ (never offered)
}
"""Audience of the sample skills; all others are for both (`SkillInfo` stays unchanged)."""


def audience_of(skill: SkillInfo) -> Audience:
    if skill.name in AUDIENCES:
        return AUDIENCES[skill.name]
    if skill.audience in ("user", "research", "both"):
        return skill.audience  # type: ignore[return-value]
    return "both"


def _sample_text(project: ProjectInfo) -> str:
    return (
        f"# Projekt: {project.title}\n\n"
        "## Ziel und Stand\n"
        f"Wir sammeln Vermutungen und Beweisideen zu „{project.title}“. Belegt ist bisher, "
        "was in notes/stand.md steht; offene Fragen stehen in notes/fragen.md.\n\n"
        "## Notation und Konventionen\n"
        "- Sätze und Lemmata nummeriert wie in tex/haupt.tex.\n"
        "- Rechnungen als Skripte in code/, Ergebnisse als Markdown in results/.\n"
    )


@dataclass
class _Entry:
    content: str
    mode: Literal["all", "list"] = "all"
    chosen: set[str] = field(default_factory=set)


def _sample_entry(project: ProjectInfo, index: int) -> _Entry:
    base = _sample_text(project)
    with_block = insert_block(base, USER_AGENT_BLOCK)
    if index == 1:  # without the arr block, a selection of skills
        return _Entry(base, "list", {ARR_SKILL, "exploration", "latex-writeup"})
    if index == 2:  # the closing mark was deleted by hand
        _, closing = marks(USER_AGENT_BLOCK)
        return _Entry(with_block.replace(closing + "\n", "").replace(closing, ""))
    return _Entry(with_block)


@dataclass
class ProjectsProto:
    """State and logic of the prototype for one data set (a field of `MockApi`'s state)."""

    entries: dict[str, _Entry] = field(default_factory=dict)

    def entry(self, projects: list[ProjectInfo], name: str) -> _Entry:
        if name not in self.entries:
            for index, project in enumerate(projects):
                if project.name == name:
                    self.entries[name] = _sample_entry(project, index)
                    break
            else:
                raise ApiException.of(
                    ErrorCode.NOT_FOUND, f"Projekt „{name}“ nicht gefunden.", field="name"
                )
        return self.entries[name]

    # --- CLAUDE.md --------------------------------------------------------------------------

    def context(self, project: ProjectInfo, projects: list[ProjectInfo]) -> ProjectContext:
        content = self.entry(projects, project.name).content
        data = content.encode("utf-8")
        return ProjectContext(
            project=project.name,
            path=f"{project.path}/CLAUDE.md",
            content=content,
            version=version_of(data),
            size=len(data),
            blocks=[
                ContextBlock(
                    kind=b.kind,
                    title=b.title,
                    description=b.description,
                    off_hint=b.off_hint,
                    present=has_block(content, b.kind),
                )
                for b in BLOCK_KINDS
            ],
            issues=context_issues(content),
        )

    def _current(self, project: ProjectInfo, projects: list[ProjectInfo], version: str) -> _Entry:
        current = self.context(project, projects)
        if current.version != version:
            raise ApiException.of(
                ErrorCode.CONFLICT,
                "CLAUDE.md wurde außerhalb geändert. arr hat nichts überschrieben. Lade die Datei "
                "neu, bevor du speicherst.",
                action=Action(label="Neu laden", url=f"/projekte/{project.name}?ansicht=claude-md"),
            )
        return self.entry(projects, project.name)

    def save_context(
        self, project: ProjectInfo, projects: list[ProjectInfo], request: SaveProjectContextRequest
    ) -> ProjectContext:
        entry = self._current(project, projects, request.version)
        if len(request.content.encode("utf-8")) > MAX_SKILL_FILE_BYTES or "\x00" in (
            request.content
        ):
            raise ApiException.of(
                ErrorCode.INVALID,
                f"Die CLAUDE.md wäre zu groß oder ist kein Text (höchstens "
                f"{MAX_SKILL_FILE_BYTES // 1024} KB).",
                field="content",
            )
        entry.content = request.content  # also with a lone mark: the message shows below
        return self.context(project, projects)

    def set_block(
        self,
        project: ProjectInfo,
        projects: list[ProjectInfo],
        kind: str,
        request: SetContextBlockRequest,
    ) -> ProjectContext:
        if kind not in BLOCKS:
            raise ApiException.of(ErrorCode.INVALID, f"Einen Abschnitt „{kind}“ kennt arr nicht.")
        entry = self._current(project, projects, request.version)
        lone = [i for i in context_issues(entry.content) if i.kind == kind]
        if lone:
            raise ApiException.of(
                ErrorCode.INVALID,
                f"Zeile {lone[0].line}: {lone[0].message} Erst dann lässt sich der Abschnitt "
                "ein- oder ausschalten.",
            )
        if request.present:
            entry.content = insert_block(entry.content, kind)
        else:
            entry.content = remove_block(entry.content, kind)
        return self.context(project, projects)

    def setup_refusal(self, project: ProjectInfo, projects: list[ProjectInfo]) -> str | None:
        """Why „Reparieren“ cannot set up the project: a lone mark (the service refuses it the
        same way, with the sentence of `block_span`); None if it can."""
        issues = context_issues(self.entry(projects, project.name).content)
        return issues[0].message if issues else None

    def claude_md_check(self, project: ProjectInfo, projects: list[ProjectInfo]) -> ProjectCheck:
        """The check `claude_md`: with the arr block, off on purpose, or a lone mark."""
        content = self.entry(projects, project.name).content
        issues = [i for i in context_issues(content) if i.kind == USER_AGENT_BLOCK]
        if issues:
            return ProjectCheck(
                key="claude_md",
                ok=False,
                severity=Severity.WARNING,
                message=f"CLAUDE.md: Marke ohne Partner in Zeile {issues[0].line}",
                detail=issues[0].message,
                action=Action(
                    label="CLAUDE.md bearbeiten",
                    url=f"/projekte/{project.name}?ansicht=claude-md&bearbeiten=1",
                ),
            )
        if has_block(content, USER_AGENT_BLOCK):
            return ProjectCheck(key="claude_md", ok=True, message="CLAUDE.md mit arr-Block")
        return ProjectCheck(
            key="claude_md", ok=True, message="CLAUDE.md ohne arr-Block (bewusst aus)"
        )

    # --- skills -----------------------------------------------------------------------------

    def skills(
        self, project: ProjectInfo, projects: list[ProjectInfo], skills: list[SkillInfo]
    ) -> ProjectSkills:
        entry = self.entry(projects, project.name)
        offered = sorted(
            (s for s in skills if audience_of(s) != "research"),
            key=lambda s: (s.name != ARR_SKILL, s.name),
        )
        rows = []
        for skill in offered:
            if skill.name == ARR_SKILL:
                active, locked, reason = True, True, ARR_REASON
            elif entry.mode == "all":
                active, locked, reason = True, True, ALL_REASON
            else:
                active, locked, reason = skill.name in entry.chosen, False, None
            rows.append(
                ProjectSkill(
                    name=skill.name,
                    kind=skill.kind,
                    description=skill.description,
                    active=active,
                    locked=locked,
                    reason=reason,
                )
            )
        hidden = sorted(s.name for s in skills if audience_of(s) == "research")
        return ProjectSkills(project=project.name, mode=entry.mode, skills=rows, hidden=hidden)

    def set_skills(
        self,
        project: ProjectInfo,
        projects: list[ProjectInfo],
        skills: list[SkillInfo],
        request: SetProjectSkillsRequest,
    ) -> ProjectSkills:
        entry = self.entry(projects, project.name)
        by_name = {s.name: s for s in skills}
        if request.mode == "list":
            for name in request.skills:
                skill = by_name.get(name)
                if skill is None:
                    raise ApiException.of(
                        ErrorCode.INVALID, f"Einen Skill „{name}“ gibt es im Workfolder nicht."
                    )
                if audience_of(skill) == "research":
                    raise ApiException.of(
                        ErrorCode.INVALID,
                        f"Der Skill „{name}“ ist nur für Research-Agenten gedacht und kann "
                        "Claude Code nicht angeboten werden.",
                    )
            entry.chosen = {*request.skills, ARR_SKILL}
        entry.mode = request.mode
        return self.skills(project, projects, skills)

    # --- VS Code ----------------------------------------------------------------------------

    def open_in_vscode(self, project: ProjectInfo) -> OpenFolderResult:
        return OpenFolderResult(
            path=project.path,
            opened=False,
            message=f"In VS Code öffnen kommt mit der fertigen App. Pfad: {project.path}",
        )
