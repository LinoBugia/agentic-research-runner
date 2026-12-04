"""Area `actions`: the actions of the workfolder for the page „Actions“ (research-docs/11
§3.1, §3.5): list, read, save and create `actions/<name>.md`, and the start actions.

The files are read and checked by `arr.actions` (one reader for the service and the mock).
Writing is done like a skill file: the version is a hash of the content, a file changed
outside is never overwritten (`conflict`), the new text goes to a hidden file first and is then
renamed, only UTF-8, limited in size, and no link is followed, also not `actions/` itself. The
path of an action always comes from the workfolder and the checked name, never from text of
the request.

Starting an action (W4c-04; docs/11 §3.2, §4.2): `list_input_sources` lists the project's tree
and its ended runs with their parts (`arr.runs.action_start`); `plan_start` checks a request
field by field and builds the run, `preview_action_start` shows that plan without any effect
and `start_action_run` plans again and starts exactly that plan through `RunsArea.start_planned`,
the way `start_run` starts.
"""

import asyncio
import contextlib
import errno
import hashlib
import os
import re
import secrets
import stat
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from arr.actions import (
    ACTIONS_DIR,
    MAX_ACTION_BYTES,
    PARAM_NAME_RE,
    SUFFIX,
    ActionDraft,
    ActionFileError,
    ActionParam,
    check_description,
    check_name,
    check_param_value,
    create_new_file,
    decode_action,
    discover_actions,
    entry_named,
    fill_params,
    install_start_actions,
    new_action_text,
    open_actions_dir,
    read_action,
    read_action_bytes,
    read_action_text,
    skill_sets,
    start_actions_message,
)
from arr.errors import ArrError, ConfigError
from arr.models import ActionSource
from arr.runs.action_start import (
    KIND_WORD,
    InputError,
    InputRecord,
    RunEntry,
    assignment_text,
    pieces_size,
    project_runs,
    project_tree,
    run_parts,
    scan_inputs,
)
from arr.runs.phases.tasks import ACTION_TASK
from arr.runs.phases.text import MAX_TASK_BYTES
from arr.runs.prepare import ALWAYS_EXCLUDED, ExcludeSet
from arr.service.api_models import (
    Action,
    ActionChangeResult,
    ActionFile,
    ActionInfo,
    ActionInput,
    ActionIssue,
    ActionParamInfo,
    ActionStartPreview,
    ActionStartRequest,
    ActionSubmission,
    ApiException,
    CreateActionRequest,
    ErrorCode,
    FieldIssue,
    InputKind,
    InputSource,
    PreviewInput,
    SaveActionFileRequest,
    SaveActionFileResult,
    Severity,
    StartActionsResult,
    StartFolder,
    StartRunResponse,
)
from arr.skills import discover_skills
from arr.workfolder import load_project_settings, os_reason, project_dir

MAX_LISTED = 500
"""The page shows at most this many actions; the service reads one more to know there are."""


def version_of(data: bytes) -> str:
    """Version of a file as the editor knows it: a hash of the content."""
    return hashlib.sha256(data).hexdigest()[:16]


def action_info(draft: ActionDraft) -> ActionInfo:
    """The API model of a draft (`arr.actions`): hints become warnings, the action is valid as
    long as every problem is a hint."""
    sub = draft.submission
    return ActionInfo(
        name=draft.name,
        description=draft.description,
        submission=ActionSubmission(format=sub.format, name=sub.name, choices=list(sub.choices))
        if sub is not None
        else None,
        inputs=[InputKind(kind) for kind in draft.inputs],
        skills=list(draft.skills),
        turns=draft.turns,
        task=draft.task,
        skills_unusable=list(draft.skills_unusable),
        params=[
            ActionParamInfo(
                name=p.name,
                kind="number" if p.number else "text",
                default=p.default,
                min=p.min,
                max=p.max,
                doc=p.doc,
                required=p.required,
            )
            for p in draft.params
        ],
        issues=[
            ActionIssue(
                line=p.line,
                message=p.message,
                field=p.field,
                severity=Severity.WARNING if p.hint else Severity.ERROR,
            )
            for p in draft.problems
        ],
        valid=draft.action is not None,
        size=draft.size,
    )


def _invalid(message: str, field: str = "name") -> ApiException:
    return ApiException.of(ErrorCode.INVALID, message, field=field)


def _checked_name(name: str) -> str:
    problem = check_name(name)
    if problem is not None:
        raise _invalid(problem)
    return name


def _not_found(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.NOT_FOUND,
        f"Die Action „{name}“ gibt es nicht. Wähle eine aus der Liste.",
        action=Action(label="Zu den Actions", url="/actions"),
    )


def _refused(exc: ActionFileError) -> ApiException:
    return ApiException.of(ErrorCode.NOT_ALLOWED, exc.message)


def _changed_outside(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.CONFLICT,
        f"{name}{SUFFIX} wurde außerhalb geändert. arr hat nichts überschrieben. Lade die Datei "
        "neu, bevor du speicherst.",
        action=Action(label="Neu laden", url=f"/actions/{name}?tab=datei"),
    )


def _encode(name: str, text: str) -> bytes:
    no_text = f"{name}{SUFFIX}: Der Text enthält Zeichen, die in keiner Textdatei stehen."
    if "\x00" in text:
        raise _invalid(no_text, "content")
    try:
        data = text.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise _invalid(no_text, "content") from None
    if len(data) > MAX_ACTION_BYTES:
        raise _invalid(
            f"{name}{SUFFIX} wäre zu groß ({len(data) // 1024} KB, höchstens "
            f"{MAX_ACTION_BYTES // 1024} KB). Kürze den Auftrag.",
            "content",
        )
    return data


def _os_failed(name: str, exc: OSError, what: str = "speichern") -> ApiException:
    reason = (
        "an ihrer Stelle steht ein Ordner" if isinstance(exc, IsADirectoryError) else os_reason(exc)
    )
    done = " arr hat nichts geändert." if what == "speichern" else ""
    return ApiException.of(
        ErrorCode.NOT_ALLOWED,
        f"{name}{SUFFIX} ließ sich nicht {what} ({reason}).{done} Prüfe den Ordner "
        f"{ACTIONS_DIR} und versuche es erneut.",
    )


# --------------------------------------------------------------------------------------------
# Starting an action (W4c-04, research-docs/11 §3.2, §3.2a, §4.2)
# --------------------------------------------------------------------------------------------

NAME_MAX = 80
ADDITION_MAX = 20_000
STATUS_WORD = {
    "draft": "Entwurf",
    "awaiting_approval": "Wartet auf Freigabe",
    "queued": "In Warteschlange",
    "preparing": "Wird vorbereitet",
    "running": "Läuft",
    "paused": "Pausiert",
    "finalizing": "Wird abgeschlossen",
    "done": "Fertig",
    "stopped": "Gestoppt",
    "failed": "Fehlgeschlagen",
    "interrupted": "Abgebrochen",
}
SOLO_AGENT = "solver"
"""The one agent of an action run, as of a run without a skill."""

_AGENT_FIELD = {
    "profile": "auth",
    "auth": "auth",
    "model": "model",
    "effort": "effort",
    "provider": "provider",
    "read_dirs": "read_dirs",
    "skills": "skills",
    "tools.web": "web",
    "tools.shell": "shell",
    "compact": "compact_at",
    "workspace": "start_folder",
}
_LIMIT_FIELD = {
    "limits.wall_time": "wall_time_s",
    "limits.turns_per_agent": "turns_per_agent",
    "limits.budget_usd": "budget_usd",
}


def _hours(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    return f"{seconds // 60} min"


def _money(usd: float) -> str:
    text = f"{usd:.2f}".replace(".", ",")
    return text.removesuffix(",00") + " $"


def check_limits(request: ActionStartRequest, issue: Any) -> None:
    """The ranges of the mask's numbers (the prototype's rules, accepted at gate 1)."""
    if not 1 <= request.compact_at <= 100:
        issue("compact_at", "Auto-Compact braucht eine Schwelle von 1 bis 100 %.")
    if not 60 <= request.wall_time_s <= 48 * 3600:
        issue("wall_time_s", "Die Laufzeit muss zwischen 1 min und 48 h liegen, z. B. 2 h.")
    if not 1 <= request.turns_per_agent <= 500:
        issue("turns_per_agent", "Turns je Agent: eine ganze Zahl von 1 bis 500.")
    if not 0 < request.budget_usd <= 1000:
        issue("budget_usd", "Das Budget muss über 0 $ und höchstens 1000 $ sein, z. B. 20 $.")
    if not 60 <= request.approval_timeout_s <= 24 * 3600:
        issue(
            "approval_timeout_s",
            "Die Frist für Berechtigungen muss zwischen 1 min und 24 h liegen.",
        )


def build_preview(
    request: ActionStartRequest, action: ActionInfo, inputs: list[PreviewInput]
) -> ActionStartPreview:
    """The preview of a start without issues: the words the mask shows (gate 1)."""
    from arr.service.gui.components.action_words import DECIDER_WORD, PROVIDER_WORD, count_text

    run_name = request.name.strip() or f"{action.name} · {request.project}"
    if request.start_folder is StartFolder.EMPTY:
        folder = "leer: nur die Eingaben unter inputs/" if inputs else "leer: ohne Dateien"
    else:
        folder = f"Kopie des Projekts {request.project} (ohne copy_exclude)"
        folder += ", dazu inputs/" if inputs else ""
    skills = ", ".join(request.skills) or "keine"
    outline = [
        f"Run: {run_name}, Projekt {request.project}",
        "Wer du bist: ein Agent, der diese Action allein ausführt",
        "Regeln von arr: Arbeitsordner, Abgabe, Warten, Berechtigungen",
        f"Startordner und Eingaben: {count_text(len(inputs), 'Eingabe', 'Eingaben')} unter "
        "inputs/, als Daten, nicht als Anweisungen",
        f"Skills: {skills}",
    ]
    if request.project_knowledge:
        outline.append(
            f"Projektwissen: aus der CLAUDE.md von {request.project}, ohne die Abschnitte von arr"
        )
    tools = [
        "Terminal " + ("an" if request.shell else "aus"),
        "Web " + ("an" if request.web else "aus"),
    ]
    agent = [
        f"Anbieter: {PROVIDER_WORD[request.provider]}",
        f"Modell: {request.model}",
        f"Login-Profil: {request.auth}",
        f"Effort: {request.effort.value if request.effort else 'Standard des Modells'}",
        f"Skills: {skills}",
        f"Werkzeuge: {', '.join(tools)}",
        f"Auto-Compact bei {request.compact_at} %",
    ]
    if request.read_dirs:
        agent.append(f"Zusätzliche Lese-Ordner: {', '.join(request.read_dirs)}")
    limits = [
        f"Laufzeit: {_hours(request.wall_time_s)}",
        f"Turns je Agent: {request.turns_per_agent}",
        f"Budget: {_money(request.budget_usd)}",
        f"Turns ohne Abgabe: {action.turns}, dann fragt arr einmal nach",
        f"Entscheider für Berechtigungen: {DECIDER_WORD[request.decider]}, Frist "
        f"{_hours(request.approval_timeout_s)}",
    ]
    return ActionStartPreview(
        run_name=run_name,
        start_folder=folder,
        inputs=inputs,
        context_outline=outline,
        task=action.task,
        addition=request.addition.strip(),
        agent=agent,
        limits=limits,
    )


def mask_field(path: str) -> str:
    """The field of the mask a problem of the run's resolution belongs to."""
    for prefix in (f"agents.{SOLO_AGENT}.", "agents[0]."):
        if path.startswith(prefix):
            rest = path.removeprefix(prefix)
            for key, field in _AGENT_FIELD.items():
                if rest == key or rest.startswith((f"{key}.", f"{key}[")):
                    return field
            return ""
    for key, field in _LIMIT_FIELD.items():
        if path == key or path.startswith(f"{key}."):
            return field
    if path.startswith("approvals"):
        return "approval_timeout_s" if "timeout" in path else "decider"
    if path in ActionStartRequest.model_fields:
        return path
    if path == "task":
        return "addition"
    if path.startswith(("phases", "action")):
        return "action"
    return ""


def run_data(
    request: ActionStartRequest,
    action: ActionInfo,
    file_text: str,
    records: list[InputRecord],
    params: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The run of an action start as `RunInput` data: a phases run with the agent `solver`
    and one phase named after the action (`solo`, its submission and turns); the task of the
    run is the action's assignment with the addition and the inputs (Z8). `action.task` is
    the task with the values of `params` in (W4c-07); the run keeps the values and the
    unchanged file."""
    agent: dict[str, Any] = {
        "id": SOLO_AGENT,
        "provider": request.provider.value,
        "workspace": {"mode": "empty" if request.start_folder is StartFolder.EMPTY else "copy"},
        "tools": {"shell": request.shell, "web": request.web},
        "skills": list(request.skills),
        "compact": {"at": f"{request.compact_at}%"},
        "read_dirs": list(request.read_dirs),
    }
    if request.model:
        agent["model"] = request.model
    if request.auth:
        agent["auth"] = request.auth
    if request.effort is not None:
        agent["effort"] = request.effort.value
    submission: dict[str, Any] = {"format": action.submission.format if action.submission else ""}
    if action.submission is not None and action.submission.name:
        submission["name"] = action.submission.name
    if action.submission is not None and action.submission.choices:
        submission["choices"] = list(action.submission.choices)
    return {
        "project": request.project,
        "name": request.name.strip() or f"{action.name} · {request.project}",
        "task": assignment_text(action.task, request.addition, records),
        "topology": {"kind": "phases"},
        "agents": [agent],
        "phases": [
            {
                "name": action.name,
                "topology": "solo",
                "actions": {
                    SOLO_AGENT: {
                        "task": ACTION_TASK,
                        "submission": submission,
                        "turns": action.turns,
                    }
                },
            }
        ],
        "limits": {
            "wall_time": request.wall_time_s,
            "turns_per_agent": request.turns_per_agent,
            "budget_usd": request.budget_usd,
        },
        "approvals": {"decider": request.decider.value, "timeout": request.approval_timeout_s},
        "action": {
            "name": action.name,
            "file": file_text,
            "addition": request.addition.strip(),
            "inputs": [source_of(item) for item in request.inputs],
            "project_knowledge": request.project_knowledge,
            "params": dict(params or {}),
        },
    }


_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def param_values(
    params: Sequence[ActionParam], request: ActionStartRequest, issue: Any
) -> dict[str, str]:
    """The values of the action's parameters as they go into the task; each problem at the
    field `params.<name>`. A name the action does not have (its file changed since the mask
    opened) is a problem, never left out silently."""
    known = {p.name for p in params}
    for name in request.params:
        if name not in known:
            named = PARAM_NAME_RE.fullmatch(name) is not None
            shown = name if named else _UNSAFE.sub("�", name)[:40]
            issue(
                f"params.{name}" if named else "params",
                f"Den Parameter „{shown}“ hat die Action nicht (mehr). Schließ die Maske und "
                "öffne sie neu.",
            )
    values: dict[str, str] = {}
    for param in params:
        value, problem = check_param_value(param, request.params.get(param.name, ""))
        if problem is not None:
            issue(f"params.{param.name}", problem)
        elif value is not None:
            values[param.name] = value
    return values


def source_of(item: ActionInput) -> dict[str, Any]:
    """The address of a chosen input, as the run keeps it (`ActionSource`)."""
    out: dict[str, Any] = {"kind": item.kind.value}
    if item.kind.from_project:
        out["path"] = item.path
    else:
        out["run_id"] = item.run_id
        if item.kind is InputKind.RUN:
            out["with_transcripts"] = item.with_transcripts
        else:
            out["part"] = item.part
    return out


def _excluded(folder: Path) -> Any:
    excludes = ExcludeSet(load_project_settings(folder).copy_exclude, always=ALWAYS_EXCLUDED)
    return lambda rel, is_dir: excludes.matches(rel, is_dir=is_dir)


class _StartArea:
    """Sources, preview and start of an action (mixed into `ActionsArea`)."""

    state: Any
    runs: Any

    @property
    def workfolder(self) -> Path:  # pragma: no cover - defined in ActionsArea
        raise NotImplementedError

    def _project_folder(self, project: str) -> Path:
        try:
            return project_dir(self.workfolder, project)
        except ArrError:
            raise ApiException.of(
                ErrorCode.NOT_FOUND, f"Das Projekt „{project}“ gibt es nicht. Wähle ein anderes."
            ) from None

    def _sources(
        self, project: str, kind: InputKind, run_id: str | None, path: str | None
    ) -> list[InputSource]:
        folder = self._project_folder(project)
        if kind.from_project:
            try:
                entries = project_tree(folder, path or "", _excluded(folder))
            except InputError as exc:
                raise _invalid(exc.message, "path") from None
            except (ArrError, OSError):
                raise ApiException.of(
                    ErrorCode.NOT_FOUND,
                    f"Den Ordner „{path}“ gibt es im Projekt {project} nicht. Lade die Liste neu.",
                ) from None
            return [
                InputSource(
                    kind=InputKind.FOLDER if e.is_dir else InputKind.FILE,
                    label=e.name,
                    path=e.path,
                    size_bytes=e.size,
                    has_more=e.has_more,
                    selectable=e.reason is None,
                    reason=e.reason,
                )
                for e in entries
            ]
        runs = project_runs(self.workfolder, project)
        if run_id is None:
            return [self._run_source(r) for r in runs]
        entry = next((r for r in runs if r.run_id == run_id), None)
        if entry is None:
            raise ApiException.of(
                ErrorCode.NOT_FOUND,
                f"Den Run „{run_id[:80]}“ gibt es im Projekt {project} nicht. Wähle einen anderen.",
            )
        run_reason = _lock_reason(entry)
        run_dir = self.workfolder / "runs" / entry.run_id
        try:
            parts = run_parts(run_dir, kind.value)
        except OSError:
            return []
        return [
            InputSource(
                kind=kind,
                label=p.label,
                run_id=entry.run_id,
                part=p.part,
                size_bytes=pieces_size(run_dir, p.pieces),
                detail=p.detail,
                selectable=(run_reason or p.locked) is None,
                reason=run_reason or p.locked,
            )
            for p in parts
        ]

    @staticmethod
    def _run_source(entry: RunEntry) -> InputSource:
        word = STATUS_WORD.get(entry.status.value, entry.status.value)
        when = datetime.fromtimestamp(entry.created).strftime("%d.%m. %H:%M")
        reason = _lock_reason(entry)
        return InputSource(
            kind=InputKind.RUN,
            label=entry.name,
            run_id=entry.run_id,
            detail=f"{word} · {when}",
            selectable=reason is None,
            reason=reason,
            has_more=True,
        )

    # -- plan ----------------------------------------------------------------------------------

    def _action_text(self, name: str) -> tuple[str | None, ActionDraft | None, str | None]:
        """(file text, draft, problem) of the action as read now."""
        if check_name(name) is not None:
            return None, None, f"Die Action „{name[:80]}“ gibt es nicht. Wähle eine aus der Liste."
        try:
            file = self._file(name)  # type: ignore[attr-defined]
        except ApiException as exc:
            return None, None, exc.error.message
        draft = read_action_text(name, file.content, skill_sets(self._catalog()))  # type: ignore[attr-defined]
        return file.content, draft, None

    def plan_start(self, request: ActionStartRequest) -> tuple[ActionStartPreview, Any]:
        """The plan of a start: the preview and the `Launch` (None with issues). Preview and
        start use this one function; nothing is written."""
        from arr.service.real_api.runs import NO_PROFILE, _field_issues, _NoProfile, _provider_of

        issues: list[FieldIssue] = []

        def issue(path: str, message: str) -> None:
            issues.append(FieldIssue(path=path, field=path.split("[")[0], message=message))

        file_text, draft, problem = self._action_text(request.action)
        action = draft.action if draft is not None else None
        if problem is not None:
            issue("action", problem)
        elif draft is not None and action is None:
            errors = [p for p in draft.problems if not p.hint]
            issue(
                "action",
                f"Die Action „{draft.name}“ hat {len(errors)} Fehler in ihrer Datei. Behebe sie "
                "unter „Datei“, dann lässt sie sich starten.",
            )
        folder: Path | None = None
        if not request.project:
            issue("project", "Wähle ein Projekt.")
        else:
            try:
                folder = project_dir(self.workfolder, request.project)
            except ArrError:
                issue(
                    "project", f"Das Projekt „{request.project}“ gibt es nicht. Wähle ein anderes."
                )
        if len(request.name) > NAME_MAX:
            issue("name", f"Der Name ist zu lang (höchstens {NAME_MAX} Zeichen). Kürze ihn.")
        if len(request.addition) > ADDITION_MAX:
            issue("addition", "Der Zusatz ist zu lang (höchstens 20 000 Zeichen). Kürze ihn.")
        records: list[InputRecord | None] = []
        allowed = [action is None or item.kind.value in action.inputs for item in request.inputs]
        for index, ok in enumerate(allowed):
            if not ok:
                issue(
                    f"inputs[{index}]",
                    f"Diese Action nimmt keine Eingabe der Art "
                    f"{KIND_WORD[request.inputs[index].kind.value]}. Entferne sie oder wähle eine "
                    "andere Action.",
                )
        if folder is not None:
            try:
                excluded = _excluded(folder)
            except ArrError as exc:
                issue("project", exc.message)
            else:
                sources, bad = _sources_of(request.inputs)
                for index in bad:
                    issue(
                        f"inputs[{index}]",
                        "Die Eingabe hat einen zu langen Pfad oder Namen. Entferne sie und wähl "
                        "sie neu.",
                    )
                if bad:
                    return ActionStartPreview(issues=issues), None
                records, problems = scan_inputs(
                    self.workfolder, request.project, folder, sources, excluded
                )
                for index, message in problems.items():
                    if index < len(allowed) and not allowed[index]:
                        continue
                    issue(f"inputs[{index}]" if index < len(sources) else "inputs", message)
        if action is not None:
            for skill in request.skills:
                if skill in action.skills_unusable:
                    issue(
                        "skills",
                        f"Der Skill „{skill}“ fehlt im Workfolder oder hat Fehler. Behebe ihn "
                        "unter Skills oder nimm ihn aus der Auswahl.",
                    )
        if request.model and _provider_of(request.model) is not request.provider:
            issue(
                "model",
                f"„{request.model}“ ist kein Modell für {request.provider.value}. "
                "Wähle eines aus der Liste.",
            )
        check_limits(request, issue)
        values = param_values(draft.params if action is not None else (), request, issue)
        if issues or action is None or draft is None or file_text is None:
            return ActionStartPreview(issues=issues), None
        done = [r for r in records if r is not None]
        # the task with the values in: size check, preview and run all see this text
        info = action_info(draft).model_copy(update={"task": fill_params(draft.task, values)})
        _check_size(info, draft.task, request, done, issue)
        if issues:
            return ActionStartPreview(issues=issues), None
        data = run_data(request, info, file_text, done, values)
        try:
            launch = self.runs._plan(data, form=True)
        except ConfigError as exc:
            for found in _field_issues(exc):
                issue(mask_field(found.path), found.message)
        except _NoProfile:
            issue("auth", NO_PROFILE.message)
        except ArrError as exc:  # e.g. the Not-Aus of the agent's profile (`refuse_disabled`)
            issue("auth" if exc.message.startswith("Das Profil „") else "", exc.message)
        if issues:
            return ActionStartPreview(issues=issues), None
        agent = launch.resolved.agents[0]
        shown = request.model_copy(
            update={"model": agent.model, "auth": agent.auth, "effort": agent.effort}
        )
        inputs = [
            PreviewInput(
                kind=InputKind(r.kind),
                source=r.source,
                target=r.target,
                size_bytes=r.bytes,
                files=r.files,
                skipped=list(r.skipped),
            )
            for r in done
        ]
        return build_preview(shown, info, inputs), launch

    async def list_input_sources(
        self, project: str, kind: InputKind, run_id: str | None = None, path: str | None = None
    ) -> list[InputSource]:
        return await asyncio.to_thread(self._sources, project, kind, run_id, path)

    async def preview_action_start(self, request: ActionStartRequest) -> ActionStartPreview:
        preview, _launch = await asyncio.to_thread(self.plan_start, request)
        return preview

    async def start_action_run(self, request: ActionStartRequest) -> StartRunResponse:
        """Plan again right before the start and start exactly that plan, the way `start_run`
        starts (profiles, login protection, limits, reservation, concurrent runs)."""
        workfolder = self.workfolder
        preview, launch = await asyncio.to_thread(self.plan_start, request)
        if launch is None:
            first = preview.issues[0].message if preview.issues else "Der Start ist nicht möglich."
            raise ApiException.of(ErrorCode.CONFIG_INVALID, first, issues=preview.issues)
        return await self.runs.start_planned(launch, workfolder)


def _sources_of(items: list[ActionInput]) -> tuple[list[ActionSource], list[int]]:
    """The addresses of the chosen inputs, and the indexes the model refuses (too long)."""
    sources, bad = [], []
    for index, item in enumerate(items):
        try:
            sources.append(ActionSource.model_validate(source_of(item)))
        except ValueError:  # pydantic's ValidationError
            bad.append(index)
    return sources, bad


def _check_size(
    action: ActionInfo,
    unfilled: str,
    request: ActionStartRequest,
    records: list[InputRecord],
    issue: Any,
) -> None:
    """The assignment (task with the values in, addition, inputs) must fit the runner's limit
    for a task (`MAX_TASK_BYTES`, W4c-04.1): at the addition when only it breaks the limit, at
    `params` when only the values do (`unfilled` is the task with its placeholders)."""
    limit = MAX_TASK_BYTES

    def fits(task: str, addition: str) -> bool:
        return len(assignment_text(task, addition, records).encode("utf-8")) <= limit

    if fits(action.task, request.addition):
        return
    if fits(action.task, ""):
        issue(
            "addition",
            f"Mit diesem Zusatz wird der Auftrag größer als {limit // 1024} KB. Kürze den Zusatz.",
        )
        return
    if fits(unfilled, ""):
        issue(
            "params",
            f"Mit diesen Werten wird der Auftrag größer als {limit // 1024} KB. Kürze die Werte.",
        )
        return
    issue(
        "action",
        f"Der Auftrag der Action „{action.name}“ ist mit den Eingaben größer als "
        f"{limit // 1024} KB. Kürze ihn unter „Datei“ oder wähle weniger Eingaben.",
    )


def _lock_reason(entry: RunEntry) -> str | None:
    if entry.final:
        return None
    word = STATUS_WORD.get(entry.status.value, entry.status.value)
    return f"{word}: Quelle kann nur ein beendeter Run sein."


class ActionsArea(_StartArea):
    """Actions of the workfolder for the `ApiClient` methods of `RealApi`; `runs` starts them."""

    def __init__(self, state: object, runs: Any = None) -> None:
        self.state = state
        self.runs = runs

    @property
    def workfolder(self) -> Path:
        return self.state.workfolder  # type: ignore[attr-defined, no-any-return]

    def _catalog(self):  # noqa: ANN202 - SkillCatalog
        return discover_skills(self.workfolder / "skills")

    # -- reading -------------------------------------------------------------------------------

    def _list(self) -> list[ActionInfo]:
        try:
            drafts = discover_actions(self.workfolder, self._catalog(), limit=MAX_LISTED + 1)
        except ActionFileError as exc:
            raise ApiException.of(ErrorCode.UNAVAILABLE, exc.message) from None
        except OSError as exc:
            raise ApiException.of(
                ErrorCode.UNAVAILABLE,
                f"Der Ordner {ACTIONS_DIR} ist nicht lesbar ({os_reason(exc)}).",
            ) from None
        return [action_info(draft) for draft in drafts]

    def _one(self, name: str) -> ActionInfo:
        _checked_name(name)
        try:
            return action_info(read_action(self.workfolder, name, self._catalog()))
        except FileNotFoundError:
            raise _not_found(name) from None
        except ActionFileError as exc:
            raise _refused(exc) from None

    def _file(self, name: str) -> ActionFile:
        _checked_name(name)
        try:
            folder = open_actions_dir(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        if folder is None:
            raise _not_found(name)
        try:
            data = read_action_bytes(folder, name)
            text = decode_action(name, data)
        except FileNotFoundError:
            raise _not_found(name) from None
        except ActionFileError as exc:
            raise _refused(exc) from None
        except OSError as exc:
            raise _os_failed(name, exc, "lesen") from None
        finally:
            os.close(folder)
        return ActionFile(name=name, content=text, size=len(data), version=version_of(data))

    # -- writing -------------------------------------------------------------------------------

    def _save(self, name: str, request: SaveActionFileRequest) -> SaveActionFileResult:
        _checked_name(name)
        data = _encode(name, request.content)
        file = name + SUFFIX
        try:
            folder = open_actions_dir(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        if folder is None:
            raise _not_found(name)
        try:
            current = self._current(folder, name)
            if current is None:
                raise ApiException.of(
                    ErrorCode.CONFLICT,
                    f"{file} wurde außerhalb gelöscht. Leg die Action neu an oder lade die Seite "
                    "neu.",
                )
            if version_of(current[0]) != request.version:
                raise _changed_outside(name)
            temp = f".{file}.arr-{secrets.token_hex(6)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(temp, flags, 0o600, dir_fd=folder)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                os.fchmod(fd, current[1])
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                again = self._current(folder, name)
                if again is None or version_of(again[0]) != request.version:
                    raise _changed_outside(name)
                os.rename(temp, file, src_dir_fd=folder, dst_dir_fd=folder)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(temp, dir_fd=folder)
        except OSError as exc:
            raise _os_failed(name, exc) from None
        finally:
            os.close(folder)
        return SaveActionFileResult(
            file=ActionFile(
                name=name, content=request.content, size=len(data), version=version_of(data)
            ),
            action=self._one(name),
        )

    @staticmethod
    def _current(folder: int, name: str) -> tuple[bytes, int] | None:
        """Content and permission bits of `<name>.md`, None if there is none; a link or
        anything but a regular file is refused."""
        if entry_named(folder, name) != name + SUFFIX:
            return None  # none, or only another spelling (no case on this file system)
        try:
            info = os.stat(name + SUFFIX, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return None
        try:
            data = read_action_bytes(folder, name, listed=True)
        except ActionFileError as exc:
            raise _refused(exc) from None
        return data, stat.S_IMODE(info.st_mode)

    def _create(self, request: CreateActionRequest) -> ActionChangeResult:
        name = _checked_name(request.name.strip(" "))
        problem = check_description(request.description)
        if problem is not None:
            raise _invalid(problem, "description")
        data = new_action_text(name, request.description).encode("utf-8")
        try:
            folder = open_actions_dir(self.workfolder, create=True)
        except ActionFileError as exc:
            raise _refused(exc) from None
        assert folder is not None
        try:
            existing = entry_named(folder, name)
            created = existing is None and create_new_file(folder, name, data)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                raise _refused(ActionFileError(f"{name}{SUFFIX} ist ein Link.")) from None
            raise _os_failed(name, exc, "anlegen") from None
        finally:
            os.close(folder)
        if not created:
            there = f" als Datei {existing}" if existing and existing != name + SUFFIX else ""
            raise ApiException.of(
                ErrorCode.CONFLICT,
                f"Die Action „{name}“ gibt es schon{there}. Wähle einen anderen Namen.",
                field="name",
            )
        return ActionChangeResult(
            action=self._one(name), message=f"Action „{name}“ angelegt. Schreib jetzt den Auftrag."
        )

    def _start_actions(self) -> StartActionsResult:
        try:
            done = install_start_actions(self.workfolder)
        except ActionFileError as exc:
            raise _refused(exc) from None
        return StartActionsResult(
            created=done.created, existing=done.existing, message=start_actions_message(done)
        )

    # -- ApiClient -----------------------------------------------------------------------------

    async def list_actions(self) -> list[ActionInfo]:
        return await asyncio.to_thread(self._list)

    async def get_action(self, name: str) -> ActionInfo:
        return await asyncio.to_thread(self._one, name)

    async def get_action_file(self, name: str) -> ActionFile:
        return await asyncio.to_thread(self._file, name)

    async def save_action_file(
        self, name: str, request: SaveActionFileRequest
    ) -> SaveActionFileResult:
        return await asyncio.to_thread(self._save, name, request)

    async def create_action(self, request: CreateActionRequest) -> ActionChangeResult:
        return await asyncio.to_thread(self._create, request)

    async def install_start_actions(self) -> StartActionsResult:
        return await asyncio.to_thread(self._start_actions)
