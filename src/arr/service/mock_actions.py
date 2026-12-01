"""Actions of `MockApi` (prototype, research-docs/11 §3, §4): sample files, their check, the
input sources of the sample projects and runs, and the start preview.

An action is one Markdown file with a YAML head (`<name>.md`, 11 §4.1). The head is read with
ruamel's safe loader, limited in size and depth (`too_nested`); the hardened reader of the
service comes after the prototype. Nothing here touches a folder or starts a run: the files
live in `MockApi.state.action_texts`, the preview only says what a start would do.

Projects and runs come from the state of `MockApi`, so every data set works. The file tree of
a project and the phases and submissions of runs without their own are sample values of this
module (`ProjectInfo.folders` only counts files). Some names carry hostile text on purpose
(markup, control characters, line breaks): pages must show them escaped.
"""

import hashlib
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from arr.actions import (
    MAX_ACTION_BYTES,
    START_ACTIONS,
    SkillSets,
    StartActions,
    check_description,
    check_name,
    new_action_text,
    read_action_text,
    start_action_text,
    start_actions_message,
)
from arr.models import Effort, Provider
from arr.service.api_models import (
    Action,
    ActionChangeResult,
    ActionFile,
    ActionInfo,
    ActionInput,
    ActionStartPreview,
    ActionStartRequest,
    ApiException,
    CreateActionRequest,
    ErrorCode,
    FieldIssue,
    InputKind,
    InputSource,
    PreviewInput,
    ProjectInfo,
    SaveActionFileRequest,
    SaveActionFileResult,
    SkillKind,
    StartActionsResult,
    StartFolder,
)
from arr.service.gui.components.action_words import (
    DECIDER_WORD,
    KIND_WORD,
    PROVIDER_WORD,
    count_text,
    provider_of_model,
)
from arr.service.real_api.actions import action_info

if TYPE_CHECKING:
    from arr.service.mock_api import MockApi, _Run

# --------------------------------------------------------------------------------------------
# Sample actions (after the assignments of the start skills, src/arr/templates/skills/*/tasks)
# --------------------------------------------------------------------------------------------

SAMPLE_ACTIONS = {
    "pruefen": """---
name: pruefen
description: Einen Beweis unabhängig prüfen und ein Gutachten abgeben
submission: { format: review }
inputs: [file, submission]
skills: [sympy-check]
turns: 1
---
Prüfe die Fassung des Beweises in den Eingaben unabhängig. Prüfe jeden Schritt: Stimmt er,
folgt er aus dem Vorigen, sind alle Fälle abgedeckt, werden die Voraussetzungen benutzt?

Rechnungen prüfst du mit dem Skill `sympy-check`, nicht im Kopf. Gib dein Gutachten ab.
""",
    "zusammenfassen": """---
name: zusammenfassen
description: Einen Run oder Teile davon für dich zusammenfassen
submission: { format: text }
inputs: [run, phase, channel, transcript]
skills: []
turns: 1
---
Fasse zusammen, was in den Eingaben steht. Lies alle Abgaben und Kanäle ganz.

Gib die Zusammenfassung ab: `## Gesichert`, `## Vermutet`, `## Nächster Schritt`, `## Offen`.
""",
    "ideen": """---
name: ideen
description: Fünf verschiedene Ansätze zu einer Frage vorschlagen
submission: { format: list }
inputs: []
skills: []
turns: 1
---
Schlage fünf verschiedene Ansätze zur Frage im Zusatz vor. Je Ansatz ein Eintrag der Liste:
ein Titel und drei bis fünf Sätze (Idee, erster konkreter Schritt, woran man nach kurzer
Arbeit sieht, ob er trägt).
""",
    "beweis-schreiben": """---
name: beweis-schreiben
description: Aus Notizen einen vollständigen Beweis in LaTeX schreiben
submission: { format: artifact, name: beweis }
inputs: [file, folder]
skills: [sympy-check]
turns: 3
---
Schreibe aus den Notizen in den Eingaben einen vollständigen Beweis der Aussage, als
LaTeX-Datei `beweis.tex`. Jeder Schritt ist begründet; Rechnungen prüfst du mit
`sympy-check`.

Die Aussage für $n \\equiv 3 \\pmod{16}$ steht in den Notizen. Gib die Datei als Fassung von
`beweis` ab.
""",
    "bewerten": """---
name: bewerten
description: Abgaben nach der Rubrik bewerten
submission: { format: rating }
inputs: [submission, phase]
skills: []
turns: 1
---
Bewerte jede Abgabe in den Eingaben nach der Rubrik: Korrektheit, Vollständigkeit,
Klarheit. Begründe jede Note in einem Satz.
""",
    "weiter-oder-stopp": """---
name: weiter-oder-stopp
description: Entscheiden, ob ein Ansatz weiterverfolgt wird
submission: { format: decision, choices: [weiter, ueberarbeiten, stopp] }
inputs: [submission]
skills: []
turns: 1
---
Lies die Abgabe in den Eingaben und entscheide: weiter, überarbeiten oder stopp. Begründe die
Entscheidung in drei Sätzen.
""",
    "gegenlesen": """---
name: gegenlesen
description: Einen Text auf Fehler und Lücken lesen
submission: { format: text }
inptus: [file]
turns: 2
---
Lies die Dateien in den Eingaben gegen und liste Fehler und Lücken auf.
""",
}


def sample_action_texts() -> dict[str, str]:
    """Fresh sample files for the state of `MockApi` (a new data set starts from these)."""
    return dict(SAMPLE_ACTIONS)


def version_of(content: str) -> str:
    """Content hash of a file, as `ActionFile.version`."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def check_action(
    file_name: str,
    text: str,
    tool_skills: set[str],
    other_skills: set[str],
    broken_skills: set[str] | None = None,
) -> ActionInfo:
    """Check a file with the reader of the core (`arr.actions`) and give the API model."""
    sets = SkillSets(
        frozenset(tool_skills), frozenset(other_skills), frozenset(broken_skills or ())
    )
    return action_info(read_action_text(file_name, text, sets))


# --------------------------------------------------------------------------------------------
# Library operations of MockApi
# --------------------------------------------------------------------------------------------


def _skill_sets(api: "MockApi") -> SkillSets:
    """Valid tool skills, other skills (flows, `arr`) and broken tool skills of the mock."""
    tools = {s.name for s in api.state.skills if s.kind is SkillKind.TOOL and s.valid}
    broken = {s.name for s in api.state.skills if s.kind is SkillKind.TOOL and not s.valid}
    others = {s.name for s in api.state.skills if s.kind is not SkillKind.TOOL}
    return SkillSets(frozenset(tools), frozenset(others), frozenset(broken))


def _info(api: "MockApi", name: str, text: str) -> ActionInfo:
    return action_info(read_action_text(name, text, _skill_sets(api)))


def _not_found(name: str) -> ApiException:
    return ApiException.of(
        ErrorCode.NOT_FOUND,
        f"Die Action „{name}“ gibt es nicht. Wähle eine aus der Liste.",
        action=Action(label="Zu den Actions", url="/actions"),
    )


def _text(api: "MockApi", name: str) -> str:
    text = api.state.action_texts.get(name)
    if text is None:
        raise _not_found(name)
    return text


def list_actions(api: "MockApi") -> list[ActionInfo]:
    """All actions, sorted by name, checked."""
    return [_info(api, n, t) for n, t in sorted(api.state.action_texts.items())]


def get_action(api: "MockApi", name: str) -> ActionInfo:
    """One action, checked."""
    return _info(api, name, _text(api, name))


def _file(name: str, content: str) -> ActionFile:
    return ActionFile(
        name=name,
        content=content,
        size=len(content.encode("utf-8")),
        version=version_of(content),
    )


def get_action_file(api: "MockApi", name: str) -> ActionFile:
    """The whole file of an action."""
    return _file(name, _text(api, name))


def save_action_file(
    api: "MockApi", name: str, request: SaveActionFileRequest
) -> SaveActionFileResult:
    """Save in memory and check; a changed file is never overwritten (`conflict`)."""
    current = _text(api, name)
    if len(request.content.encode("utf-8", "surrogatepass")) > MAX_ACTION_BYTES or (
        "\x00" in request.content
    ):
        raise ApiException.of(
            ErrorCode.INVALID,
            f"{name}.md wäre zu groß oder ist kein Text (höchstens {MAX_ACTION_BYTES // 1024} KB).",
            field="content",
        )
    if request.version != version_of(current):
        raise ApiException.of(
            ErrorCode.CONFLICT,
            f"{name}.md wurde außerhalb geändert. arr hat nichts überschrieben. Lade die Datei "
            "neu, bevor du speicherst.",
            action=Action(label="Neu laden", url=f"/actions/{name}?tab=datei"),
        )
    api.state.action_texts[name] = request.content
    return SaveActionFileResult(
        file=_file(name, request.content), action=_info(api, name, request.content)
    )


def create_action(api: "MockApi", request: CreateActionRequest) -> ActionChangeResult:
    """A new action in memory; the name must be free and valid."""
    name = request.name.strip(" ")
    problem = check_name(name)
    if problem is not None:
        raise ApiException.of(ErrorCode.INVALID, problem, field="name")
    if name in api.state.action_texts:
        raise ApiException.of(
            ErrorCode.CONFLICT,
            f"Die Action „{name}“ gibt es schon. Wähle einen anderen Namen.",
            field="name",
        )
    problem = check_description(request.description)
    if problem is not None:
        raise ApiException.of(ErrorCode.INVALID, problem, field="description")
    text = new_action_text(name, request.description)
    api.state.action_texts[name] = text
    return ActionChangeResult(
        action=_info(api, name, text),
        message=f"Action „{name}“ angelegt. Schreib jetzt den Auftrag.",
    )


def install_start_actions(api: "MockApi") -> StartActionsResult:
    """The start actions of the package in memory; an action with the same name stays."""
    done = StartActions()
    for name in START_ACTIONS:
        if name in api.state.action_texts:
            done.existing.append(name)
        else:
            api.state.action_texts[name] = start_action_text(name)
            done.created.append(name)
    return StartActionsResult(
        created=done.created, existing=done.existing, message=start_actions_message(done)
    )


# --------------------------------------------------------------------------------------------
# Input sources: file tree of a project, ended runs and their parts (11 §4.2)
# --------------------------------------------------------------------------------------------

KB = 1000
MB = 1000 * KB
HOSTILE_FILE = "<img src=x onerror=alert(1)>\x1b[31m\nalt.md"
"""A file name with markup, a control character and a line break (sample of hostile text)."""
HOSTILE_SUBMISSION = "<script>alert('abgabe')</script>\x07\nKurzfassung"
"""Summary of a sample submission with markup, a control character and a line break."""

_FILE_POOLS: dict[str, list[tuple[str, int]]] = {
    "notes": [
        ("stand.md", 3 * KB),
        ("lemma-3.md", 5 * KB),
        ("offene-fragen.md", 2 * KB),
        ("idee-stoppzeiten.md", 6 * KB),
        ("literatur.md", 4 * KB),
    ],
    "tex": [
        ("beweis.tex", 18 * KB),
        ("main.tex", 6 * KB),
        ("literatur.bib", 9 * KB),
        ("abbildungen.tex", 3 * KB),
    ],
}
_DEFAULT_POOL = [("notiz-1.md", 2 * KB), ("notiz-2.md", 3 * KB), ("daten.csv", 40 * KB)]

_SAMPLE_PHASES = {
    "proof-review": ["pruefung", "besprechung", "ueberarbeitung"],
    "proof": ["skizze", "beweis", "bewertung"],
    "exploration": ["ideen", "erkundung", "ranking", "zusammenfassung"],
    "roundtable": ["diskussion", "zusammenfassung"],
}
_SAMPLE_FORMAT = {
    "pruefung": "review",
    "bewertung": "rating",
    "ranking": "rating",
    "ideen": "list",
    "beweis": "artifact",
}
_STATUS_WORD = {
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


def _project(api: "MockApi", name: str) -> ProjectInfo:
    for project in api.state.projects:
        if project.name == name:
            return project
    raise ApiException.of(
        ErrorCode.NOT_FOUND, f"Das Projekt „{name}“ gibt es nicht. Wähle ein anderes."
    )


def project_tree(project: ProjectInfo) -> list[InputSource]:
    """Folders of the project with sample files; the first folder holds a hostile name."""
    out = []
    for index, folder in enumerate(project.folders):
        pool = _FILE_POOLS.get(folder.name, _DEFAULT_POOL)[: max(1, min(folder.count, 5))]
        files = list(pool)
        if index == 0:
            files.append((HOSTILE_FILE, 1 * KB))
        children = [
            InputSource(
                kind=InputKind.FILE,
                label=name,
                path=f"{folder.name}/{name}",
                size_bytes=size,
            )
            for name, size in files
        ]
        out.append(
            InputSource(
                kind=InputKind.FOLDER,
                label=folder.name,
                path=folder.name,
                size_bytes=sum(size for _n, size in files),
                detail=count_text(len(children), "Datei", "Dateien"),
                children=children,
            )
        )
    return out


def _walk(sources: list[InputSource]) -> list[InputSource]:
    out = []
    for source in sources:
        out.append(source)
        out += _walk(source.children)
    return out


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m. %H:%M")


def _final_reason(run: "_Run") -> str | None:
    if run.status.is_final:
        return None
    word = _STATUS_WORD.get(run.status.value, run.status.value)
    return f"{word}: Quelle kann nur ein beendeter Run sein."


def _run_source(run: "_Run") -> InputSource:
    reason = _final_reason(run)
    word = _STATUS_WORD.get(run.status.value, run.status.value)
    skill = run.skill or "ohne Skill"
    return InputSource(
        kind=InputKind.RUN,
        label=run.name,
        run_id=run.id,
        detail=f"{word} · {_when(run.created_at)} · {skill}",
        selectable=reason is None,
        reason=reason,
        has_more=True,
    )


def _phases(run: "_Run") -> list[str]:
    if run.phase_plan is not None and run.phase_plan.rows:
        return [row.name for row in run.phase_plan.rows]
    return _SAMPLE_PHASES.get(run.skill or "", ["arbeit"])


def _parts(api: "MockApi", run: "_Run", kind: InputKind) -> list[InputSource]:
    detail = api._detail(run.id)
    agents = list(detail.agents) or ["solver"]
    reason = _final_reason(run)

    def part(label: str, part_id: str, size: int, info: str | None = None) -> InputSource:
        return InputSource(
            kind=kind,
            label=label,
            run_id=run.id,
            part=part_id,
            size_bytes=size,
            detail=info,
            selectable=reason is None,
            reason=reason,
        )

    if kind is InputKind.RUN:
        return [
            part(
                "Ganzer Run",
                "",
                int(0.4 * MB) + 7 * KB * len(detail.channels),
                "Aufgabe, Übersicht, alle Abgaben, alle Kanäle als Text",
            )
        ]
    if kind is InputKind.PHASE:
        return [
            part(f"Phase {name}", name, 60 * KB, "Abgaben dieser Phase und ihr Auftrag")
            for name in _phases(run)
        ]
    if kind is InputKind.SUBMISSION:
        if run.submissions:
            return [
                part(
                    f"Abgabe {s.id} · {s.agent}" + (f" · {s.name} v{s.version}" if s.name else ""),
                    str(s.id),
                    20 * KB,
                    f"{s.stage or '–'} · {s.format} · {s.summary}",
                )
                for s in run.submissions
            ]
        phases = _phases(run)
        out = []
        for index, name in enumerate(phases):
            agent = agents[index % len(agents)]
            fmt = _SAMPLE_FORMAT.get(name, "text")
            summary = HOSTILE_SUBMISSION if index == len(phases) - 1 else f"Ergebnis der {name}"
            out.append(
                part(
                    f"Abgabe {index + 1} · {agent}",
                    str(index + 1),
                    20 * KB,
                    f"{name} · {fmt} · {summary}",
                )
            )
        return out
    if kind is InputKind.CHANNEL:
        return [
            part(
                f"#{ch.info.name}",
                ch.info.name,
                7 * KB,
                count_text(ch.count, "Nachricht", "Nachrichten"),
            )
            for ch in detail.channels.values()
        ]
    if kind is InputKind.TRANSCRIPT:
        return [
            part(f"Protokoll von {aid}", aid, 150 * KB, "lesbare Fassung des Protokolls")
            for aid in agents
        ]
    return []


def list_input_sources(
    api: "MockApi", project: str, kind: InputKind, run_id: str | None = None
) -> list[InputSource]:
    """The project tree (file, folder), the runs of the project, or the parts of one run."""
    info = _project(api, project)
    if kind.from_project:
        return project_tree(info)
    runs = [r for r in api.state.runs.values() if r.project == project]
    if run_id is None:
        return [_run_source(r) for r in sorted(runs, key=lambda r: r.created_at, reverse=True)]
    run = next((r for r in runs if r.id == run_id), None)
    if run is None:
        raise ApiException.of(
            ErrorCode.NOT_FOUND,
            f"Den Run „{run_id}“ gibt es im Projekt {project} nicht. Wähle einen anderen.",
        )
    return _parts(api, run, kind)


# --------------------------------------------------------------------------------------------
# Start preview (nothing starts, research-docs/11 §3.2a, §3.4)
# --------------------------------------------------------------------------------------------

CLAUDE_EFFORTS = (Effort.LOW, Effort.MEDIUM, Effort.HIGH, Effort.XHIGH, Effort.MAX)
NAME_MAX = 80
ADDITION_MAX = 20_000


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-.")
    return slug[:40].strip("-") or "eingabe"


def _hours(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} h"
    return f"{seconds // 60} min"


def _money(usd: float) -> str:
    text = f"{usd:.2f}".replace(".", ",")
    return text.removesuffix(",00") + " $"


def _source_of(api: "MockApi", project: str, item: ActionInput) -> tuple[str | None, str]:
    """(problem, readable source) of a chosen input."""
    if item.kind.from_project:
        if not item.path:
            return "Die Eingabe nennt keinen Pfad im Projekt. Entferne sie und wähl sie neu.", ""
        nodes = {s.path: s for s in _walk(project_tree(_project(api, project)))}
        node = nodes.get(item.path)
        if node is None or node.kind is not item.kind:
            return (
                f"„{item.path}“ gibt es im Projekt {project} nicht mehr. Entferne die Eingabe.",
                "",
            )
        return None, f"{project}/{item.path}"
    if not item.run_id:
        return "Die Eingabe nennt keinen Run. Entferne sie und wähl sie neu.", ""
    run = api.state.runs.get(item.run_id)
    if run is None or run.project != project:
        return (
            f"Den Run „{item.run_id}“ gibt es im Projekt {project} nicht. Entferne die Eingabe.",
            "",
        )
    if not run.status.is_final:
        return (
            f"Der Run „{run.name}“ ist noch nicht beendet. Quelle kann nur ein beendeter Run sein.",
            "",
        )
    if item.kind is InputKind.RUN:
        extra = " mit Protokollen" if item.with_transcripts else ""
        return None, f"Run „{run.name}“{extra}"
    parts = {p.part: p for p in _parts(api, run, item.kind)}
    found = parts.get(item.part) if item.part else None
    if found is None and not item.part:
        return (
            f"Die Eingabe nennt keinen Teil des Runs „{run.name}“. Entferne sie und wähl sie neu.",
            "",
        )
    if found is None:
        return (
            f"{KIND_WORD[item.kind]} „{item.part}“ gibt es im Run „{run.name}“ nicht. Entferne "
            "die Eingabe.",
            "",
        )
    return None, f"{found.label} aus Run „{run.name}“"


def preview_action_start(api: "MockApi", request: ActionStartRequest) -> ActionStartPreview:
    """Check the request field by field and say what a start would do; starts nothing."""
    issues: list[FieldIssue] = []

    def issue(path: str, message: str) -> None:
        issues.append(FieldIssue(path=path, field=path.split("[")[0], message=message))

    action: ActionInfo | None = None
    if request.action not in api.state.action_texts:
        issue("action", f"Die Action „{request.action}“ gibt es nicht. Wähle eine aus der Liste.")
    else:
        action = get_action(api, request.action)
        if not action.valid:
            issue(
                "action",
                f"Die Action „{action.name}“ hat {len(action.issues)} Fehler in ihrer Datei. "
                "Behebe sie unter „Datei“, dann lässt sie sich starten.",
            )
    projects = {p.name for p in api.state.projects}
    if not request.project:
        issue("project", "Wähle ein Projekt.")
    elif request.project not in projects:
        issue("project", f"Das Projekt „{request.project}“ gibt es nicht. Wähle ein anderes.")
    if len(request.name) > NAME_MAX:
        issue("name", f"Der Name ist zu lang (höchstens {NAME_MAX} Zeichen). Kürze ihn.")
    if len(request.addition) > ADDITION_MAX:
        issue("addition", "Der Zusatz ist zu lang (höchstens 20 000 Zeichen). Kürze ihn.")
    sources: list[str] = []
    for index, item in enumerate(request.inputs):
        if action is not None and action.valid and item.kind not in action.inputs:
            issue(
                f"inputs[{index}]",
                f"Diese Action nimmt keine Eingabe der Art {KIND_WORD[item.kind]}. Entferne sie "
                "oder wähle eine andere Action.",
            )
            sources.append("")
            continue
        if request.project not in projects:
            sources.append("")
            continue
        problem, source = _source_of(api, request.project, item)
        if problem:
            issue(f"inputs[{index}]", problem)
        sources.append(source)
    for folder in request.read_dirs:
        if not folder.startswith(("/", "~")):
            issue(
                "read_dirs",
                f"„{folder}“ ist kein Ordner-Pfad. Gib einen ganzen Pfad an, z. B. "
                "~/Documents/Daten.",
            )
    _check_agent(api, request, issue)
    _check_limits(request, issue)
    if issues or action is None:
        return ActionStartPreview(issues=issues)
    return _build_preview(request, action, sources)


def _check_agent(api: "MockApi", request: ActionStartRequest, issue: Any) -> None:
    word = PROVIDER_WORD[request.provider]
    if not request.model:
        issue("model", "Wähle ein Modell.")
    elif provider_of_model(request.model) is not request.provider:
        issue("model", f"„{request.model}“ ist kein Modell für {word}. Wähle eines aus der Liste.")
    profile = next((p for p in api.state.profiles if p.name == request.auth), None)
    if not request.auth:
        issue("auth", "Wähle ein Login-Profil.")
    elif profile is None:
        issue(
            "auth",
            f"Das Profil „{request.auth}“ gibt es nicht. Wähle eines oder leg es unter "
            "Auth-Profile an.",
        )
    elif profile.provider is not request.provider:
        issue("auth", f"„{profile.name}“ ist kein Profil für {word}. Wähle ein Profil für {word}.")
    elif profile.disabled:
        issue(
            "auth",
            f"„{profile.name}“ ist gesperrt (Not-Aus). Entsperre es unter Auth-Profile oder "
            "wähle ein anderes.",
        )
    if (
        request.effort is not None
        and request.provider is Provider.CLAUDE
        and request.effort not in CLAUDE_EFFORTS
    ):
        issue(
            "effort",
            f"Effort „{request.effort.value}“ gibt es für Claude-Modelle nicht. Erlaubt sind "
            "low bis max.",
        )
    tools = {s.name: s for s in api.state.skills if s.kind is SkillKind.TOOL}
    for skill in request.skills:
        if skill in tools and not tools[skill].valid:
            issue(
                "skills",
                f"Der Skill „{skill}“ ist ungültig. Behebe ihn unter Skills oder nimm ihn aus "
                "der Auswahl.",
            )
        elif skill not in tools:
            issue(
                "skills",
                f"„{skill}“ ist kein Werkzeug-Skill des Workfolders. Entferne ihn aus der Auswahl.",
            )


def _check_limits(request: ActionStartRequest, issue: Any) -> None:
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


def _build_preview(
    request: ActionStartRequest, action: ActionInfo, sources: list[str]
) -> ActionStartPreview:
    inputs = [
        PreviewInput(
            kind=item.kind,
            source=source,
            target=f"inputs/{index + 1:02d}-{item.kind.value}-"
            f"{_slug(item.label or item.part or item.path or item.run_id or '')}/",
            size_bytes=item.size_bytes,
        )
        for index, (item, source) in enumerate(zip(request.inputs, sources, strict=True))
    ]
    run_name = request.name.strip() or f"{action.name} · {request.project}"
    folder = (
        "leer: nur die Eingaben unter inputs/"
        if request.start_folder is StartFolder.EMPTY
        else f"Kopie des Projekts {request.project} (ohne copy_exclude), dazu inputs/"
    )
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
