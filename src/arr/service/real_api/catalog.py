"""Area `catalog`: projects, skills and auth profiles (W3-01, for „Neuer Run“,
docs/08-ux-konzept.md §5.4, §5.6, §5.7), and the skill editor (W4-02).

Projects come from `projects/` with their setup checks, skills from `discover_skills` with
the parameters of their `group.yaml`, profiles from `profiles.yaml` only: no test, no secret
(W3-05 adds testing and logins in `profiles`; W3-04 adds creating projects in `setup`).
The checks show what `setup_project` would still do; arr has no `arr mcp` before W4-01, so
the `.mcp.json` check looks at the file only.

Every skill is checked when it is listed (`check_skill`): SKILL.md, `group.yaml` (YAML,
parameters, placeholders, patterns, resolution with the parameters' defaults), role files in
the skill, skills of the agents and the phase plan (`arr.plan.check`). A group of an old
topology gets one message, `old_topology_message` (W4b-06b). Every problem names file, line where
known, and what to do; a skill with problems cannot be started. Writing goes through
`skill_files` (no links, atomic, conflicts), and the skill is checked again right after.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from arr.errors import ArrError, ConfigError, ConfigIssue
from arr.models import (
    GroupSpec,
    ParamSpec,
    ProjectSettings,
    Provider,
    ProviderDefaults,
    ResolvedRun,
    RunInput,
    TopologyKind,
    WorkfolderSettings,
    is_placeholder,
)
from arr.plan.check import check as check_plan
from arr.project_context import USER_AGENT_BLOCK, ContextIssue, context_issues
from arr.project_context import has_block as block_has
from arr.resolve import (
    _count_param,
    _short,
    check_group_spec,
    format_loc,
    line_of_path,
    parse_yaml_text,
    resolve_run,
    validate_model,
)
from arr.runs.topology import refuse_old_topology
from arr.service.api_models import (
    Action,
    ApiException,
    CreateSkillRequest,
    DuplicateSkillRequest,
    ErrorCode,
    ParamInfo,
    PhasePlan,
    ProfileInfo,
    ProjectCheck,
    ProjectFolder,
    ProjectInfo,
    ProjectRuns,
    SaveSkillFileRequest,
    SaveSkillFileResult,
    Severity,
    SkillChangeResult,
    SkillFile,
    SkillInfo,
    SkillIssue,
    SkillKind,
    SkillUsage,
    StartSkillsResult,
    StartSkillsUpdateResult,
)
from arr.service.real_api import skill_files
from arr.service.real_api.base import ServiceState, not_found
from arr.service.real_api.phase_plan import phase_plan
from arr.service.real_api.profiles import load_status, profile_info, unreadable_profiles
from arr.service.real_api.rundir import open_items
from arr.skills import (
    _FRONTMATTER_RE,
    GROUP_FILE,
    MAX_SKILL_FILE_BYTES,
    SKILL_FILE,
    SkillAudience,
    SkillCatalog,
    SkillFileError,
    SkillUpdate,
    check_research_skills,
    discover_skills,
    install_start_skills,
    internal_link_target,
    read_text_file,
    skills_for_user_agent,
    start_skills_message,
    updatable_start_skills,
    update_lines,
    update_start_skills,
)
from arr.skills import SkillInfo as CoreSkill
from arr.workfolder import (
    load_project_settings,
    load_workfolder_settings,
    os_reason,
)

MAX_FILES = 200
MAX_FILE_DEPTH = 12
"""Deepest folder below a skill that the file list shows (W4-02.1)."""
_LANGUAGES = {".md": "markdown", ".yaml": "yaml", ".yml": "yaml", ".py": "python"}
log = logging.getLogger("arr.service.catalog")

CHECK_PROFILE = "pruefung"
"""Stand-in profile while a skill is checked: profiles belong to the run, not to the skill."""
CHECK_MODELS = {Provider.CLAUDE: "claude-sonnet-5-5", Provider.CODEX: "gpt-5.5"}
"""Stand-in models while `arr.yaml` names none: the skill need not name one (docs/02 §3.3)."""
_PATTERN_HINT = " Passe das Muster an oder lege einen passenden Agenten unter „agents“ an."
_DEFAULT_HINT = " Passe „default“ an oder ändere „min“, „max“ bzw. „choices“."


def _count_files(folder: Path, limit: int = 5000) -> tuple[int, int]:
    """Number of files and their size below `folder` (capped), hidden folders left out."""
    count = size = 0
    stack = [folder]
    while stack and count < limit:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            count += 1
                            size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return count, size


def _param_type(spec: ParamSpec) -> str:
    if spec.choices:
        return "choice"
    default = spec.default
    if isinstance(default, bool):
        return "bool"
    if isinstance(default, int):
        return "int"
    if isinstance(default, float):
        return "float"
    return "str"


def _project_title(claude_text: str, fallback: str) -> str:
    """The title from the first line of the template's `CLAUDE.md`, „# Projekt: <title>“."""
    first = claude_text.split("\n", 1)[0]
    return first.removeprefix("# Projekt:").strip() if first.startswith("# Projekt:") else fallback


def _mcp_state(file: Path) -> tuple[bool, str]:
    """Whether the `.mcp.json` of a project starts `arr mcp` of this installation (G10).

    Green only for `command` = the `arr` of this installation and `args: ["mcp"]`; a server
    `arr` that starts something else is named, and „Reparieren“ never overwrites it.
    """
    from arr.workfolder import _arr_server_stale, arr_command

    if not file.is_file():
        return False, ".mcp.json fehlt"
    try:
        servers = json.loads(file.read_text("utf-8")).get("mcpServers")
    except (OSError, ValueError, AttributeError):
        return False, ".mcp.json ist kein gültiges JSON"
    if not isinstance(servers, dict) or "arr" not in servers:
        return False, ".mcp.json ohne Server „arr“"
    server = servers["arr"]
    if (
        isinstance(server, dict)
        and server.get("command") == arr_command()
        and server.get("args") == ["mcp"]
    ):
        extra = sorted(str(k) for k in server if k not in ("command", "args"))
        if not extra:
            return True, ".mcp.json vorhanden"
        # `env` or anything else changes what the bridge loads or reads (N4, W4-01.2)
        names = ", ".join(f"„{k}“" for k in extra)
        return False, (
            f".mcp.json: Der Server „arr“ trägt zusätzlich {names}. Das ändert, was die Bridge "
            "lädt oder liest; arr überschreibt es nicht. Entferne es in der .mcp.json."
        )
    if _arr_server_stale(server):
        return False, ".mcp.json: „arr“ zeigt nicht auf das arr dieser Installation"
    return False, (
        ".mcp.json: Der Server „arr“ startet nicht „arr mcp“ dieser Installation. arr "
        "überschreibt ihn nicht; benenne ihn um oder entferne ihn, dann „Reparieren“."
    )


def _agents_count(spec: GroupSpec) -> int | None:
    """Agents a group starts with its defaults; None if a `count` has no default."""
    total = 0
    for agent in spec.agents:
        count = agent.count
        name = _count_param(agent)
        if name is not None and name in spec.params:
            count = spec.params[name].default
        if count is None:
            count = 1
        if not isinstance(count, int) or isinstance(count, bool):
            return None
        total += count
    return total


# --------------------------------------------------------------------------------------------
# Checking a skill (W4-02, docs/08 §5.7 „Prüfung“)
# --------------------------------------------------------------------------------------------


def _frontmatter_line(text: str, key: str) -> int | None:
    """Line of `key:` in the frontmatter of a SKILL.md (1-based), None if it is not there."""
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return None
    first = text[: match.start(1)].count("\n") + 1
    for offset, line in enumerate(match.group(1).splitlines()):
        if line.startswith(f"{key}:"):
            return first + offset
    return None


def _skill_md_issues(folder: Path, error: ConfigError) -> list[SkillIssue]:
    """Issues of a SKILL.md that `load_skill` refused, with the line of the field."""
    try:
        text = read_text_file(folder / SKILL_FILE)
    except (OSError, SkillFileError):
        text = ""
    out = []
    for issue in error.issues:
        key = issue.path.split(".", 1)[0]
        line = issue.line or (_frontmatter_line(text, key) if key else None)
        out.append(
            SkillIssue(file=SKILL_FILE, line=line, message=issue.message, field=issue.path or None)
        )
    return out


def _check_settings(settings: WorkfolderSettings) -> WorkfolderSettings:
    """The workfolder's settings with stand-ins where a provider has no model or profile.

    A skill need not name model and profile (they come from `arr.yaml` or the form), so their
    absence is no problem of the skill.
    """
    defaults = dict(settings.defaults)
    for provider in Provider:
        own = defaults.get(provider, ProviderDefaults())
        defaults[provider] = own.model_copy(
            update={
                "model": own.model or CHECK_MODELS[provider],
                "auth": own.auth or CHECK_PROFILE,
            }
        )
    return settings.model_copy(update={"defaults": defaults})


class _Issues:
    """Issues of one skill file with lines from its YAML, without duplicates."""

    def __init__(self, file: str, lines: Mapping[tuple[str | int, ...], int] | None) -> None:
        self.file = file
        self.lines = lines
        self.items: list[SkillIssue] = []
        self._seen: set[tuple[str, str]] = set()

    def add(
        self,
        path: str,
        message: str,
        line: int | None = None,
        severity: Severity = Severity.ERROR,
    ) -> None:
        if (path, message) in self._seen:
            return
        self._seen.add((path, message))
        if line is None and path:
            line = line_of_path(path, self.lines)
        self.items.append(
            SkillIssue(
                file=self.file, line=line, message=message, field=path or None, severity=severity
            )
        )

    def extend(self, issues: Iterable[ConfigIssue], severity: Severity = Severity.ERROR) -> None:
        for issue in issues:
            message = issue.message
            if message.startswith("Das Muster") and "Passe" not in message:
                message += _PATTERN_HINT
            elif "Standardwert passt nicht" in message:
                message += _DEFAULT_HINT
            self.add(issue.path, message, issue.line, severity)


def _spec_index(spec: GroupSpec, base_id: str) -> int:
    return next((i for i, a in enumerate(spec.agents) if a.id == base_id), 0)


def _role_issue(folder: Path, role: str) -> str | None:
    """Why `role` is no regular file inside the skill folder, None if it is one."""
    if Path(role).is_absolute() or ".." in Path(role).parts:
        return "liegt außerhalb des Skills. Der Pfad muss relativ zum Skill sein, ohne „..“"
    root = folder.resolve()
    candidate = (folder / role).resolve()
    if not candidate.is_relative_to(root):
        return "ist ein Link aus dem Skill hinaus. Lege die Rolle als Datei in den Skill"
    if not candidate.exists():
        return "nicht gefunden"
    if not candidate.is_file():
        return "ist keine normale Datei. Ersetze sie durch eine Textdatei"
    return None


def _with_defaults(
    resolved: ResolvedRun | None, index: int, key: str | None, task: str
) -> str | None:
    """A task path with a placeholder in its text, as the defaults of the parameters make it
    (W4b-07 §6.3, NG1 of W4b-02a.1): the path of the resolved phase (`key` of an action, None
    for the gate action). None when the phase is dropped with the defaults."""
    if resolved is None:
        return None
    phase = next((p for p in resolved.phases if p.index == index), None)
    if phase is None:
        return None
    if key is None:
        return phase.gate.action.task if phase.gate.action is not None else None
    return next((a.task for a in phase.actions if a.key == key), None)


def _check_tasks(
    spec: GroupSpec, folder: Path, out: _Issues, resolved: ResolvedRun | None = None
) -> None:
    """Every assignment file (`task` of an action or gate action) of every phase in the
    `group.yaml`, also of phases the standard values drop, is a regular file in the skill, by
    the rules of the roles (W4b-02a B7, A11; W4b-02a.1 G6). A task given as one placeholder is
    known only at the start (W4b-02b). A task with a placeholder in its text is checked as the
    defaults make it, and skipped in a phase they drop (W4b-07, NG1). Paths and names in
    messages are cleaned and cut (G8)."""
    done: set[str] = set()
    for index, phase in enumerate(spec.phases):
        tasks: list[tuple[tuple[str | int, ...], str, str | None]] = [
            (("phases", index, "actions", key, "task"), action.task, key)
            for key, action in phase.actions.items()
        ]
        if phase.gate is not None and phase.gate.action is not None:
            tasks.append(
                (("phases", index, "gate", "action", "task"), phase.gate.action.task, None)
            )
        for loc, written, key in tasks:
            if is_placeholder(written):
                continue
            task = written
            if "{{" in written:
                found = _with_defaults(resolved, index, key, written)
                if found is None:
                    continue
                task = found
            if task in done:
                continue
            done.add(task)
            try:
                problem = _role_issue(folder, task)
            except (OSError, ValueError):
                problem = "ist kein gültiger Pfad. Nenne eine Datei im Skill"
            shown = _short(task, 60)
            path = format_loc(loc)
            if problem == "nicht gefunden":
                out.add(path, f"Auftrag {shown} nicht gefunden. Lege die Datei im Skill an.")
            elif problem is not None:
                out.add(path, f"Der Auftrag {shown} {problem.replace('die Rolle', 'ihn')}.")


def _check_resolved(
    spec: GroupSpec, resolved: ResolvedRun, folder: Path, catalog: SkillCatalog, out: _Issues
) -> None:
    """Roles in the skill, skills of the agents and the phases, for the resolved defaults:
    the messages of `arr.plan.check.check` (hints as warnings) and the check of the assignment
    files (W4b-02a). An old topology never gets here (`_check_group`, W4b-06b)."""
    roles_done: set[str] = set()
    skills_done: set[str] = set()
    for agent in resolved.agents:
        index = _spec_index(spec, agent.base_id)
        own = spec.agents[index]
        if agent.role and agent.role not in roles_done:
            roles_done.add(agent.role)
            problem = _role_issue(folder, agent.role)
            if problem is not None:
                where = f"agents[{index}].role" if own.role else "defaults.role"
                if problem == "nicht gefunden":
                    text = (
                        f"Rolle {agent.role} nicht gefunden. Lege sie an oder entferne den "
                        f"Agenten {agent.base_id}."
                    )
                else:
                    text = f"Die Rolle {agent.role} {problem}."
                out.add(where, text)
        if agent.base_id in skills_done:
            continue
        skills_done.add(agent.base_id)
        base = f"agents[{index}].skills" if own.skills is not None else "defaults.skills"
        _found, issues = check_research_skills(catalog, agent.skills, base)
        out.extend(issues)
    result = check_plan(resolved)
    out.extend(result.errors)
    out.extend(result.warnings, Severity.WARNING)
    _check_tasks(spec, folder, out, resolved)


def blocking(issues: Iterable[SkillIssue]) -> list[SkillIssue]:
    """The issues that block a start: errors; a hint (`Severity.WARNING`) never does."""
    return [i for i in issues if i.severity is not Severity.WARNING]


def group_plan(folder: Path, spec: GroupSpec, settings: WorkfolderSettings) -> PhasePlan | None:
    """The phase plan of a group with phases, resolved with the defaults of its parameters
    (W4b-07 §6.2); rows know their line in the `group.yaml`. None for the old topologies or
    when the group does not resolve (its check says why)."""
    if spec.topology is not TopologyKind.PHASES:
        return None
    try:
        _data, lines = parse_yaml_text(read_text_file(folder / GROUP_FILE), GROUP_FILE)
        run_input = RunInput(project="pruefung", skill=folder.name, task="Prüfung")
        resolved = resolve_run(run_input, spec, _check_settings(settings))
        return phase_plan(resolved, names=[p.name for p in spec.phases], lines=lines)
    except Exception:  # noqa: BLE001 - the check reports why; the page shows no plan then
        log.info("Phasenplan von %s nicht möglich", folder.name, exc_info=True)
        return None


def check_group(
    folder: Path, catalog: SkillCatalog, settings: WorkfolderSettings
) -> tuple[GroupSpec | None, list[SkillIssue]]:
    """`_check_group`; an unexpected failure becomes an issue of this skill (W4-02.1)."""
    try:
        return _check_group(folder, catalog, settings)
    except Exception as exc:  # noqa: BLE001 - a hostile group.yaml never breaks the caller
        log.warning("Prüfung der group.yaml von %s fehlgeschlagen", folder.name, exc_info=True)
        return None, [
            SkillIssue(
                file=GROUP_FILE,
                message=f"Die Prüfung ist fehlgeschlagen ({type(exc).__name__}). Vereinfache "
                "die group.yaml.",
            )
        ]


def _check_group(
    folder: Path, catalog: SkillCatalog, settings: WorkfolderSettings
) -> tuple[GroupSpec | None, list[SkillIssue]]:
    """Check the `group.yaml` of a skill folder; the spec (if it loads) and its issues.

    Order: read (regular file, at most 256 KB, UTF-8) → YAML → fields → an old topology gets
    its message and nothing more (W4b-06b) → placeholders and `when` → resolution with the
    parameters' defaults → roles, skills of the agents, phases. Stops at the first stage that
    fails, because later stages need its result.
    """
    file = folder / GROUP_FILE
    try:
        text = read_text_file(file)
    except FileNotFoundError:
        return None, [SkillIssue(file=GROUP_FILE, message="Die group.yaml fehlt. Lege sie an.")]
    except SkillFileError as exc:
        return None, [SkillIssue(file=GROUP_FILE, message=exc.message)]
    try:
        data, lines = parse_yaml_text(text, GROUP_FILE)
    except ConfigError as exc:
        out = _Issues(GROUP_FILE, None)
        out.extend(exc.issues)
        return None, out.items
    out = _Issues(GROUP_FILE, lines)
    try:
        spec = validate_model(GroupSpec, data, source=GROUP_FILE, lines=lines)
    except ConfigError as exc:
        out.extend(exc.issues)
        return None, out.items
    try:
        refuse_old_topology(spec.topology, path="topology", source=GROUP_FILE)
    except ConfigError as exc:  # one message, no further checks of an old group (W4b-06b)
        out.extend(exc.issues)
        return spec, out.items
    try:
        check_group_spec(spec, source=GROUP_FILE)
    except ConfigError as exc:
        out.extend(exc.issues)
        return None, out.items
    run_input = RunInput(project="pruefung", skill=folder.name, task="Prüfung")
    try:
        resolved = resolve_run(run_input, spec, _check_settings(settings))
    except ConfigError as exc:
        out.extend(exc.issues)
        return spec, out.items
    _check_resolved(spec, resolved, folder, catalog, out)
    return spec, out.items


class CatalogArea:
    """Read-only lists for „Neuer Run“, projects and skills pages."""

    def __init__(self, state: ServiceState) -> None:
        self.state = state

    # -- projects ---------------------------------------------------------------------------

    def _project_runs(self, name: str) -> ProjectRuns:
        total = active = waiting = 0
        for record in self.state.store.scan(refresh=False):
            if record.meta is None or record.meta.project != name:
                continue
            total += 1
            if record.status.is_active:
                active += 1
                if open_items(record):
                    waiting += 1
        return ProjectRuns(total=total, active=active, waiting=waiting)

    def _skill_links(
        self, folder: Path, settings: ProjectSettings, catalog: SkillCatalog
    ) -> tuple[bool, str]:
        """Links in `.claude/skills/` against the skills offered to the user agent."""
        try:
            wanted = skills_for_user_agent(catalog, settings)
        except ArrError as exc:
            return False, exc.message
        links = folder / ".claude" / "skills"
        found = sum(
            1 for s in wanted if (links / s.name).is_symlink() and (links / s.name).exists()
        )
        if not wanted:
            return True, "Skill-Links: keine Skills für Claude Code im Workfolder"
        return found == len(wanted), f"Skill-Links: {found} von {len(wanted)}"

    def _project(self, folder: Path, catalog: SkillCatalog) -> ProjectInfo:
        repair = Action(label="Reparieren", url=f"/projekte/{folder.name}")

        def check(
            key: str, ok: bool, message: str, *, detail: str | None = None, repairable: bool = True
        ) -> ProjectCheck:
            return ProjectCheck(
                key=key,
                ok=ok,
                severity=Severity.INFO
                if ok
                else (Severity.WARNING if repairable else Severity.ERROR),
                message=message,
                detail=detail,
                action=repair if repairable and not ok else None,
            )

        try:
            settings = load_project_settings(folder)
        except ArrError:
            settings = ProjectSettings()
        claude = folder / "CLAUDE.md"
        claude_text = ""
        has_block = False
        claude_problem = None
        lone: ContextIssue | None = None
        link_out = claude.is_symlink() and (
            internal_link_target(claude, os.path.realpath(folder)) is None
        )
        too_large = (
            not link_out and claude.is_file() and claude.stat().st_size > MAX_SKILL_FILE_BYTES
        )
        if link_out:  # arr neither reads nor writes there („Reparieren“ skips it)
            claude_problem = (
                "Sie ist ein Verweis aus dem Projektordner hinaus oder ins Leere; arr prüft und "
                "ändert sie nicht. Ersetze den Verweis durch eine Datei im Projekt."
            )
        elif too_large:  # the same limit as the tab: no reading, no scan
            claude_problem = (
                f"Sie ist größer als {MAX_SKILL_FILE_BYTES // 1024} KB; arr prüft sie nicht. "
                "Kürze sie im Editor deiner Wahl."
            )
        elif claude.is_file():
            try:
                claude_text = claude.read_text("utf-8")
                # every kind: a lone mark makes the project knowledge unusable for runs
                lone = next(iter(context_issues(claude_text)), None)
                has_block = block_has(claude_text, USER_AGENT_BLOCK)
            except UnicodeDecodeError:
                claude_problem = "Sie ist nicht in UTF-8 gespeichert. Speichere sie im Editor so."
            except OSError as exc:
                reason = os_reason(exc)
                claude_problem = f"{reason[0].upper()}{reason[1:]}. Prüfe die Rechte der Datei."
        off = USER_AGENT_BLOCK in settings.context_blocks_off
        mcp, mcp_text = _mcp_state(folder / ".mcp.json")
        links, links_text = self._skill_links(folder, settings, catalog)
        agents = (folder / "AGENTS.md").is_file()
        checks = [
            check(
                "claude_md",
                False,
                "CLAUDE.md lässt sich nicht lesen",
                detail=claude_problem,
                repairable=False,
            )
            if claude_problem
            else ProjectCheck(  # a lone mark is fixed in the editor, not by „Reparieren“
                key="claude_md",
                ok=False,
                severity=Severity.WARNING,
                message=f"CLAUDE.md: Marke ohne Partner in Zeile {lone.line}",
                detail=lone.message,
                action=Action(
                    label="CLAUDE.md bearbeiten",
                    url=f"/projekte/{folder.name}?ansicht=claude-md&bearbeiten=1",
                ),
            )
            if lone is not None
            else check("claude_md", True, "CLAUDE.md ohne arr-Block (bewusst aus)")
            if off and not has_block and claude.is_file()
            else check(
                "claude_md",
                has_block,
                "CLAUDE.md mit arr-Block vorhanden"
                if has_block
                else "CLAUDE.md ohne arr-Block: Claude Code kennt arr in diesem Projekt nicht",
            ),
            check("mcp_json", mcp, mcp_text),
            check("skill_links", links, links_text),
            check(
                "agents_md",
                agents,
                "AGENTS.md vorhanden" if agents else "AGENTS.md fehlt (für Codex)",
            ),
        ]
        copy_exclude = list(settings.copy_exclude)
        read_dirs = [str(d) for d in settings.read_dirs]
        folders = []
        try:
            for entry in sorted(folder.iterdir()):
                if entry.is_dir() and not entry.name.startswith("."):
                    folders.append(ProjectFolder(name=entry.name, count=_count_files(entry)[0]))
        except OSError:
            pass
        _files, size = _count_files(folder)
        try:
            modified = folder.stat().st_mtime
        except OSError:
            modified = time.time()
        return ProjectInfo(
            name=folder.name,
            title=_project_title(claude_text, folder.name),
            path=str(folder),
            setup_ok=checks[0].ok and mcp and links,  # checks[0]: claude_md (also „bewusst aus“)
            size_bytes=size,
            modified_at=modified,
            runs=self._project_runs(folder.name),
            checks=checks,
            folders=folders,
            copy_exclude=copy_exclude,
            read_dirs=read_dirs,
        )

    async def list_projects(self) -> list[ProjectInfo]:
        projects = self.state.workfolder / "projects"
        try:
            folders = sorted(
                p for p in projects.iterdir() if p.is_dir() and not p.name.startswith(".")
            )
        except OSError:
            return []
        catalog = self._catalog()
        return [self._project(folder, catalog) for folder in folders]

    async def get_project(self, name: str) -> ProjectInfo:
        folder = self.state.workfolder / "projects" / name
        if "/" in name or name in (".", "..") or not folder.is_dir():
            raise not_found("Projekt", name)
        return self._project(folder, self._catalog())

    # -- skills -----------------------------------------------------------------------------

    def _catalog(self) -> SkillCatalog:
        return discover_skills(self.state.workfolder / "skills")

    def _skill_files(self, root: Path) -> list[str]:
        """Files of a skill (at most `MAX_FILES`, `MAX_FILE_DEPTH` folders deep, hidden ones
        left out); a folder that cannot be read (e.g. a path too long) is skipped."""
        files: list[str] = []
        stack: list[tuple[str, str, int]] = [(str(root), "", 0)]
        while stack:
            folder, prefix, depth = stack.pop()
            try:
                with os.scandir(folder) as it:
                    entries = sorted(it, key=lambda e: e.name, reverse=True)
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                rel = f"{prefix}{entry.name}"
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if depth + 1 < MAX_FILE_DEPTH:
                        stack.append((entry.path, f"{rel}/", depth + 1))
                    continue
                files.append(rel)
        files.sort()
        return files[:MAX_FILES]

    def _usage(self, name: str) -> SkillUsage:
        projects: set[str] = set()
        count = 0
        last = None
        for record in self.state.store.scan(refresh=False):
            meta = record.meta
            if meta is None or meta.skill != name:
                continue
            count += 1
            projects.add(meta.project)
            last = max(last or 0.0, meta.created)
        return SkillUsage(projects=sorted(projects), runs_count=count, last_run_at=last)

    def _settings(self) -> WorkfolderSettings:
        try:
            return load_workfolder_settings(self.state.workfolder)
        except (ArrError, OSError, UnicodeDecodeError):
            return WorkfolderSettings()

    def _skill(
        self, name: str, catalog: SkillCatalog, settings: WorkfolderSettings | None = None
    ) -> SkillInfo:
        """A skill with the result of its check (W4-02): `valid` only without an error; hints
        of `arr.plan.check` (warnings) never block a start (Entscheidungen 43, 44; W4b-07)."""
        settings = settings if settings is not None else self._settings()
        folder = catalog.root / name
        info: CoreSkill | None = catalog.skills.get(name)
        issues: list[SkillIssue] = []
        problem = catalog.problems.get(name)
        if problem is not None:
            issues = _skill_md_issues(folder, problem)
        is_group = info.is_group if info is not None else (folder / GROUP_FILE).is_file()
        spec: GroupSpec | None = None
        if is_group:
            spec, group_issues = check_group(folder, catalog, settings)
            issues += group_issues
        if info is None:
            kind = SkillKind.GROUP if is_group else SkillKind.TOOL
        elif info.is_group:
            kind = SkillKind.GROUP
        else:
            kind = SkillKind.USER_AGENT if info.audience is SkillAudience.USER else SkillKind.TOOL
        params = []
        if spec is not None:
            for pname, pspec in spec.params.items():
                params.append(
                    ParamInfo(
                        name=pname,
                        type=_param_type(pspec),  # type: ignore[arg-type]
                        default=pspec.default,
                        min=pspec.min,
                        max=pspec.max,
                        choices=pspec.choices,
                        doc=pspec.doc,
                    )
                )
        return SkillInfo(
            name=name,
            description=info.description if info is not None else "",
            kind=kind,
            audience=info.audience.value if info is not None else None,
            files=self._skill_files(folder),
            valid=not blocking(issues),
            issues=issues,
            used_by=self._usage(name),
            topology=spec.topology if spec is not None else None,
            params=params,
            agents_spec=[a.model_dump(mode="json", exclude_none=True) for a in spec.agents]
            if spec is not None
            else [],
            channels_spec=[c.model_dump(mode="json", exclude_none=True) for c in spec.groupchats]
            if spec is not None
            else [],
            rubric=spec.rubric.model_dump(mode="json")
            if spec is not None and spec.rubric
            else None,
            agents_count=_agents_count(spec) if spec is not None else None,
            phase_plan=group_plan(folder, spec, settings) if spec is not None else None,
        )

    def _list(self, kind: SkillKind | None) -> list[SkillInfo]:
        catalog = self._catalog()
        settings = self._settings()
        names = sorted({*catalog.skills, *catalog.problems})
        skills = [self._checked(name, catalog, settings) for name in names]
        return [s for s in skills if kind is None or s.kind is kind]

    def _checked(
        self, name: str, catalog: SkillCatalog, settings: WorkfolderSettings | None = None
    ) -> SkillInfo:
        """`_skill`, but an unexpected failure only marks this one skill as invalid."""
        try:
            return self._skill(name, catalog, settings)
        except Exception as exc:  # noqa: BLE001 - one broken skill never blocks the others
            log.warning("Prüfung von Skill %s fehlgeschlagen", name, exc_info=True)
            return SkillInfo(
                name=name,
                description="",
                kind=SkillKind.TOOL,
                valid=False,
                issues=[
                    SkillIssue(
                        file=SKILL_FILE,
                        message=f"Die Prüfung ist fehlgeschlagen ({type(exc).__name__}). "
                        "Vereinfache die Dateien des Skills oder lege ihn neu an.",
                    )
                ],
            )

    async def list_skills(self, kind: SkillKind | None = None) -> list[SkillInfo]:
        return await asyncio.to_thread(self._list, kind)

    def _one(self, name: str) -> SkillInfo:
        catalog = self._catalog()
        if name not in catalog.skills and name not in catalog.problems:
            raise not_found("Skill", name)
        return self._checked(name, catalog)

    async def get_skill(self, name: str) -> SkillInfo:
        return await asyncio.to_thread(self._one, name)

    def _exact(self, name: str) -> SkillCatalog:
        """The catalog, if `name` is exactly the folder name of a skill in it, else `not_found`.

        On APFS `RUNDE` opens the folder `runde`; only the name as listed counts (W4-02.1).
        """
        catalog = self._catalog()
        if name not in catalog.skills and name not in catalog.problems:
            raise not_found("Skill", name)
        return catalog

    def _file(self, name: str, path: str) -> SkillFile:
        self._exact(name)
        content = skill_files.read_file(self.state.workfolder, name, path)
        return SkillFile(
            skill=name,
            path=path,
            content=content.text,
            language=_LANGUAGES.get(Path(path).suffix, "text"),  # type: ignore[arg-type]
            size=content.size,
            version=content.version,
        )

    async def get_skill_file(self, name: str, path: str) -> SkillFile:
        """A text file of a skill for the editor: no link followed, only regular UTF-8 files
        of at most 256 KB (`skill_files.read_file`)."""
        return await asyncio.to_thread(self._file, name, path)

    # -- skill editor (W4-02) ---------------------------------------------------------------

    def _save(self, name: str, path: str, request: SaveSkillFileRequest) -> SaveSkillFileResult:
        self._exact(name)
        written = skill_files.write_file(
            self.state.workfolder, name, path, request.content, version=request.version
        )
        file = SkillFile(
            skill=name,
            path=path,
            content=written.text,
            language=_LANGUAGES.get(Path(path).suffix, "text"),  # type: ignore[arg-type]
            size=written.size,
            version=written.version,
        )
        catalog = self._catalog()
        if name not in catalog.skills and name not in catalog.problems:
            raise not_found("Skill", name)
        return SaveSkillFileResult(file=file, skill=self._checked(name, catalog))

    async def save_skill_file(
        self, name: str, path: str, request: SaveSkillFileRequest
    ) -> SaveSkillFileResult:
        """Save a text file of a skill (also when the skill is invalid afterwards) and check
        the skill right after; `conflict` if the file changed outside since it was opened."""
        return await asyncio.to_thread(self._save, name, path, request)

    def _created(self, name: str, message: str, left_out: list[str]) -> SkillChangeResult:
        return SkillChangeResult(skill=self._one(name), left_out=left_out, message=message)

    def _create(self, request: CreateSkillRequest) -> SkillChangeResult:
        skill_files.create_skill(
            self.state.workfolder, request.name, request.kind, request.description
        )
        what = "Group-Skill" if request.kind == "group" else "Werkzeug-Skill"
        return self._created(request.name, f"{what} „{request.name}“ angelegt.", [])

    async def create_skill(self, request: CreateSkillRequest) -> SkillChangeResult:
        """A new skill from the built-in template (tool: SKILL.md; group: the smallest phases
        group with one phase `diskussion`, W4b-06b)."""
        return await asyncio.to_thread(self._create, request)

    def _duplicate(self, name: str, request: DuplicateSkillRequest) -> SkillChangeResult:
        catalog = self._catalog()
        if name not in catalog.skills and name not in catalog.problems:
            raise not_found("Skill", name)
        left = skill_files.duplicate_skill(self.state.workfolder, name, request.name)
        message = f"„{name}“ als „{request.name}“ dupliziert."
        if left:
            shown = ", ".join(left[:5]) + (" …" if len(left) > 5 else "")
            message += f" Nicht kopiert (Links, Pipes oder zu groß): {shown}."
        return self._created(request.name, message, left)

    async def duplicate_skill(self, name: str, request: DuplicateSkillRequest) -> SkillChangeResult:
        """Copy a skill under a new, free name (regular files only, `name:` adjusted)."""
        return await asyncio.to_thread(self._duplicate, name, request)

    # -- profiles ---------------------------------------------------------------------------

    async def list_profiles(self) -> list[ProfileInfo]:
        """Profiles from `profiles.yaml` with the remembered test: no call, no keychain."""
        status = load_status()
        try:
            profiles = self.state.profiles_or_empty().profiles
        except (UnicodeDecodeError, OSError):
            raise unreadable_profiles() from None
        return [profile_info(self.state, profile, status.get(profile.name)) for profile in profiles]

    # -- start skills (W4-05) ------------------------------------------------------------------

    def _start_skills(self) -> StartSkillsResult:
        try:
            done = install_start_skills(self.state.workfolder)
        except SkillFileError as exc:
            raise ApiException.of(ErrorCode.NOT_ALLOWED, exc.message) from None
        return StartSkillsResult(
            created=done.created,
            existing=done.existing,
            message=start_skills_message(done.created, done.existing),
        )

    async def create_start_skills(self) -> StartSkillsResult:
        """Create the missing start skills (W4-05); a skill with the same name is never
        overwritten, also when it is broken (`arr.skills.install_start_skills`)."""
        return await asyncio.to_thread(self._start_skills)

    def _update_start_skills(self, dry_run: bool) -> StartSkillsUpdateResult:
        workfolder = self.state.workfolder
        try:
            updatable = updatable_start_skills(workfolder)
            if dry_run:
                return StartSkillsUpdateResult(updatable=updatable)
            update = update_start_skills(workfolder)
        except SkillFileError as exc:
            raise ApiException.of(ErrorCode.NOT_ALLOWED, exc.message) from None
        updated = [n for n, r in update.skills.items() if r.result is SkillUpdate.UPDATED]
        failed = [n for n, r in update.skills.items() if r.result is SkillUpdate.FAILED]
        if updated:
            message = f"Start-Skills aktualisiert: {', '.join(updated)}."
        else:
            message = "Kein Start-Skill war zu aktualisieren."
        if failed:
            message += f" Nicht aktualisiert: {', '.join(failed)} (Details in der Liste)."
        return StartSkillsUpdateResult(
            updatable=updatable, updated=updated, lines=update_lines(update), message=message
        )

    async def update_start_skills(self, dry_run: bool = False) -> StartSkillsUpdateResult:
        """Bring unchanged start skills to the current version, like `arr skills update`
        (W4b-06b, F2): only on a click of the user; a changed start skill, an own group and a
        missing one stay as they are. `dry_run`: only which ones would be updated."""
        return await asyncio.to_thread(self._update_start_skills, dry_run)
