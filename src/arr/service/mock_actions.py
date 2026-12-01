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

import difflib
import hashlib
import json
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from arr.models import Decider, Effort, Provider
from arr.resolve import too_nested
from arr.service.api_models import (
    Action,
    ActionChangeResult,
    ActionFile,
    ActionInfo,
    ActionInput,
    ActionIssue,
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
    ProjectInfo,
    SaveActionFileRequest,
    SaveActionFileResult,
    SkillKind,
    StartFolder,
)
from arr.submissions.formats import BUILTIN

if TYPE_CHECKING:
    from arr.service.mock_api import MockApi, _Run

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
HEAD_KEYS = ("name", "description", "submission", "inputs", "skills", "turns")
SUBMISSION_KEYS = ("format", "name", "choices")
FORMATS = tuple(BUILTIN)
"""text, artifact, review, rating, list, decision"""
DEFAULT_TURNS = 3
TURNS_MAX = 20
DESCRIPTION_MAX = 300
MAX_HEAD_BYTES = 8 * 1024
MAX_FILE_BYTES = 256 * 1024
_OPEN = re.compile(r"\A---[ \t]*\r?\n")
_FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$\n?", re.S | re.M)
_GERMAN_KINDS = {
    "datei": "file",
    "dateien": "file",
    "ordner": "folder",
    "abgabe": "submission",
    "abgaben": "submission",
    "kanal": "channel",
    "protokoll": "transcript",
}

KIND_WORD = {
    InputKind.FILE: "Datei",
    InputKind.FOLDER: "Ordner",
    InputKind.RUN: "Run",
    InputKind.PHASE: "Phase",
    InputKind.SUBMISSION: "Abgabe",
    InputKind.CHANNEL: "Kanal",
    InputKind.TRANSCRIPT: "Protokoll",
}
"""German word of each input kind (also used by the pages)."""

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


# --------------------------------------------------------------------------------------------
# Check of an action file (research-docs/11 §4.1, Auftrag W4c-01 §6.3)
# --------------------------------------------------------------------------------------------


def _suggest(word: str, choices: tuple[str, ...] | list[str]) -> str | None:
    found = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return found[0] if found else None


def _listing(words: tuple[str, ...] | list[str]) -> str:
    return ", ".join(words[:-1]) + " und " + words[-1] if len(words) > 1 else "".join(words)


def _key_line(mapping: Any, key: Any, fallback: int) -> int:
    """Line of `key` in the whole file (the head starts in line 2)."""
    try:
        return int(mapping.lc.key(key)[0]) + 2
    except (AttributeError, KeyError, TypeError, IndexError):
        return fallback


class _Check:
    """Collects the issues of one file."""

    def __init__(self) -> None:
        self.issues: list[ActionIssue] = []

    def add(self, line: int | None, message: str, field: str | None = None) -> None:
        self.issues.append(ActionIssue(line=line, message=message, field=field))


def check_action(
    file_name: str, text: str, tool_skills: set[str], other_skills: set[str]
) -> ActionInfo:
    """Read and check the file of action `file_name`; every problem with line and a German
    sentence that says what to do. `tool_skills` may be named, `other_skills` exist but are no
    tool skills (flows, the skill `arr`)."""
    check = _Check()
    size = len(text.encode("utf-8"))
    text = text.removeprefix("\ufeff")  # a byte order mark of an editor is no content
    match = _FRONT.match(text)
    if match is None and _OPEN.match(text):
        check.add(
            1,
            "Der Kopf ist nicht geschlossen: Nach seinen Einträgen fehlt eine Zeile „---“. Setze "
            "sie zwischen Kopf und Auftrag.",
        )
        return ActionInfo(
            name=file_name, task=text.strip(), issues=check.issues, valid=False, size=size
        )
    if match is None:
        check.add(
            1,
            "Am Anfang der Datei fehlt der Kopf zwischen zwei Zeilen „---“. Setze ihn vor den "
            "Auftrag, mit name, description und submission.",
        )
        return ActionInfo(
            name=file_name, task=text.strip(), issues=check.issues, valid=False, size=size
        )
    head = match.group(1)
    head_end = 1 + head.count("\n") + 1  # line of the closing `---`
    task = text[match.end() :].strip()
    data = _load_head(head, check)
    info: dict[str, Any] = {"name": file_name, "task": task, "size": size}
    if data is not None:
        _check_head(data, file_name, check, info, tool_skills, other_skills)
    if not task:
        check.add(
            head_end + 1,
            "Unter dem Kopf fehlt der Auftrag. Schreib dort, was der Agent tun soll.",
            "task",
        )
    errors = [i for i in check.issues if i.severity.value == "error"]
    return ActionInfo(**info, issues=check.issues, valid=not errors)


def _load_head(head: str, check: _Check) -> Any:
    if len(head.encode("utf-8")) > MAX_HEAD_BYTES:
        check.add(
            2,
            f"Der Kopf ist zu groß (höchstens {MAX_HEAD_BYTES // 1024} KB). Kürze ihn; lange "
            "Texte gehören in den Auftrag darunter.",
        )
        return None
    try:
        data = YAML(typ="rt").load(head)
    except RecursionError:
        data = None
        nested = True
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 2 if mark is not None else 2
        check.add(
            line,
            "Der Kopf ist kein gültiges YAML. Prüfe Einrückung, Doppelpunkte und "
            "Anführungszeichen (Texte mit „: “ in Anführungszeichen setzen).",
        )
        return None
    else:
        nested = too_nested(data)
    if nested:
        check.add(
            2,
            "Der Kopf ist zu tief verschachtelt oder zu groß. Er braucht nur flache Einträge "
            "wie name: pruefen.",
        )
        return None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        check.add(2, "Der Kopf muss Einträge der Form „name: wert“ enthalten.")
        return None
    return data


def _check_head(
    data: dict[Any, Any],
    file_name: str,
    check: _Check,
    info: dict[str, Any],
    tool_skills: set[str],
    other_skills: set[str],
) -> None:
    def line(key: str) -> int:
        return _key_line(data, key, 1)

    for key in data:
        if key in HEAD_KEYS:
            continue
        word = str(key)
        guess = _suggest(word, HEAD_KEYS)
        hint = f"Meintest du „{guess}“?" if guess else f"Erlaubt sind {_listing(HEAD_KEYS)}."
        check.add(_key_line(data, key, 1), f"Unbekannter Schlüssel „{word}“. {hint}", word)

    # name
    name = data.get("name")
    if name is None:
        check.add(1, f"Im Kopf fehlt „name“. Trag den Namen der Action ein: name: {file_name}.")
    elif not isinstance(name, str) or not NAME_RE.fullmatch(name):
        check.add(
            line("name"),
            f"Ungültiger Name „{name}“. Erlaubt sind Kleinbuchstaben, Ziffern und „-“, z. B. "
            "beweis-pruefen.",
            "name",
        )
    elif name != file_name:
        check.add(
            line("name"),
            f"Der Name „{name}“ passt nicht zur Datei {file_name}.md. Schreib name: "
            f"{file_name} oder lege eine neue Action an.",
            "name",
        )

    # description
    description = data.get("description")
    if description is None or (isinstance(description, str) and not description.strip()):
        check.add(
            line("description") if "description" in data else 1,
            "Im Kopf fehlt „description“. Beschreib in einem Satz, was die Action tut; die "
            "Beschreibung ist für dich, nicht für den Agenten.",
            "description",
        )
    elif not isinstance(description, str):
        check.add(line("description"), "„description“ muss ein Text sein.", "description")
    elif len(description) > DESCRIPTION_MAX:
        check.add(
            line("description"),
            f"Die Beschreibung ist zu lang (höchstens {DESCRIPTION_MAX} Zeichen). Kürze sie "
            "auf einen Satz.",
            "description",
        )
    else:
        info["description"] = " ".join(description.split())

    info["submission"] = _check_submission(data, check, line)
    info["inputs"] = _check_inputs(data, check, line)
    info["skills"] = _check_skills(data, check, line, tool_skills, other_skills)

    # turns
    turns = data.get("turns", DEFAULT_TURNS)
    if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= TURNS_MAX:
        check.add(
            line("turns"),
            f"„turns“ muss eine ganze Zahl von 1 bis {TURNS_MAX} sein (Standard "
            f"{DEFAULT_TURNS}): so oft setzt arr ohne Abgabe fort.",
            "turns",
        )
    else:
        info["turns"] = turns


def _check_submission(data: dict[Any, Any], check: _Check, line: Any) -> ActionSubmission | None:
    allowed = f"Erlaubt sind {_listing(FORMATS)}."
    sub = data.get("submission")
    if sub is None:
        check.add(
            1,
            "Im Kopf fehlt „submission“. Gib das Format der Abgabe an, z. B. submission: "
            "{ format: text }.",
            "submission",
        )
        return None
    if isinstance(sub, str):
        check.add(
            line("submission"),
            f"„submission“ braucht die Form {{ format: … }}. Schreib submission: "
            f"{{ format: {sub} }}.",
            "submission",
        )
        return None
    if not isinstance(sub, dict):
        check.add(
            line("submission"),
            "„submission“ braucht die Form { format: text }.",
            "submission",
        )
        return None
    here = line("submission")
    ok = True
    for key in sub:
        if key not in SUBMISSION_KEYS:
            guess = _suggest(str(key), SUBMISSION_KEYS)
            hint = f"Meintest du „{guess}“?" if guess else "Erlaubt sind format, name und choices."
            check.add(
                _key_line(sub, key, here),
                f"Unbekannter Schlüssel „{key}“ in „submission“. {hint}",
                f"submission.{key}",
            )
            ok = False
    fmt = sub.get("format")
    if fmt is None:
        check.add(here, f"In „submission“ fehlt „format“. {allowed}", "submission.format")
        return None
    if not isinstance(fmt, str) or fmt not in FORMATS:
        guess = _suggest(str(fmt), FORMATS)
        hint = f"Meintest du „{guess}“?" if guess else allowed
        check.add(
            _key_line(sub, "format", here),
            f"Unbekanntes Format „{fmt}“. {hint}",
            "submission.format",
        )
        return None
    name = sub.get("name")
    if name is not None and (not isinstance(name, str) or not NAME_RE.fullmatch(name)):
        check.add(
            _key_line(sub, "name", here),
            f"Ungültiger Name der Abgabe „{name}“. Erlaubt sind Kleinbuchstaben, Ziffern und "
            "„-“, z. B. beweis.",
            "submission.name",
        )
        ok = False
    choices = sub.get("choices")
    if choices is not None and fmt != "decision":
        check.add(
            _key_line(sub, "choices", here),
            "„choices“ gibt es nur beim Format decision. Entferne „choices“ oder nimm "
            "format: decision.",
            "submission.choices",
        )
        ok = False
    elif fmt == "decision" and (
        not isinstance(choices, list)
        or len(choices) < 2
        or not all(isinstance(c, str) and c.strip() for c in choices)
    ):
        check.add(
            _key_line(sub, "choices", here),
            "Das Format decision braucht „choices“ mit mindestens zwei Möglichkeiten als Text, "
            "z. B. choices: [weiter, stopp].",
            "submission.choices",
        )
        ok = False
    if not ok:
        return None
    return ActionSubmission(
        format=fmt,
        name=name,
        choices=[str(c) for c in choices] if isinstance(choices, list) else [],
    )


def _check_inputs(data: dict[Any, Any], check: _Check, line: Any) -> list[InputKind]:
    raw = data.get("inputs", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        check.add(
            line("inputs"),
            "„inputs“ muss eine Liste sein, z. B. inputs: [file, submission]; ohne Eingaben: "
            "inputs: [].",
            "inputs",
        )
        return []
    kinds: list[InputKind] = []
    names = [k.value for k in InputKind]
    for value in raw:
        word = str(value)
        if word not in names:
            guess = _GERMAN_KINDS.get(word.lower()) or _suggest(word, names)
            hint = f"Meintest du „{guess}“?" if guess else f"Erlaubt sind {_listing(names)}."
            check.add(line("inputs"), f"Unbekannte Eingabe-Art „{word}“. {hint}", "inputs")
            continue
        kind = InputKind(word)
        if kind in kinds:
            check.add(
                line("inputs"),
                f"„{word}“ steht zweimal in „inputs“. Lass einen Eintrag weg.",
                "inputs",
            )
            continue
        kinds.append(kind)
    return kinds


def _check_skills(
    data: dict[Any, Any],
    check: _Check,
    line: Any,
    tool_skills: set[str],
    other_skills: set[str],
) -> list[str]:
    raw = data.get("skills", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        check.add(
            line("skills"),
            "„skills“ muss eine Liste von Namen sein, z. B. skills: [sympy-check]; ohne Skills: "
            "skills: [].",
            "skills",
        )
        return []
    out: list[str] = []
    for value in raw:
        word = str(value)
        if word in tool_skills:
            if word not in out:
                out.append(word)
            continue
        if word in other_skills:
            check.add(
                line("skills"),
                f"„{word}“ ist kein Werkzeug-Skill. Eine Action nennt nur Werkzeug-Skills; "
                "Flows und der Skill arr gehen hier nicht.",
                "skills",
            )
            continue
        guess = _suggest(word, sorted(tool_skills))
        hint = f"Meintest du „{guess}“?" if guess else "Leg ihn unter Skills an oder entferne ihn."
        check.add(
            line("skills"), f"Den Skill „{word}“ gibt es im Workfolder nicht. {hint}", "skills"
        )
    return out


# --------------------------------------------------------------------------------------------
# Library operations of MockApi
# --------------------------------------------------------------------------------------------


def _skill_sets(api: "MockApi") -> tuple[set[str], set[str]]:
    tools = {s.name for s in api.state.skills if s.kind is SkillKind.TOOL}
    others = {s.name for s in api.state.skills} - tools
    return tools, others


def _info(api: "MockApi", name: str, text: str) -> ActionInfo:
    tools, others = _skill_sets(api)
    return check_action(name, text, tools, others)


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
    if len(request.content.encode("utf-8")) > MAX_FILE_BYTES or "\x00" in request.content:
        raise ApiException.of(
            ErrorCode.INVALID,
            f"{name}.md wäre zu groß oder ist kein Text (höchstens {MAX_FILE_BYTES // 1024} KB).",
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


NEW_TASK = (
    "Beschreib hier den Auftrag für den Agenten: was er tun soll, womit er arbeitet und was er "
    "abgibt. Eingaben nennt arr ihm selbst."
)
NEW_DESCRIPTION = "Beschreib in einem Satz, was diese Action tut."


def new_action_text(name: str, description: str = "") -> str:
    """The file of a new action: a filled, valid head and a placeholder task."""
    text = " ".join(description.split()) or NEW_DESCRIPTION
    quoted = json.dumps(text, ensure_ascii=False)  # a JSON string is a valid YAML string
    return (
        f"---\nname: {name}\ndescription: {quoted}\nsubmission: {{ format: text }}\n"
        f"inputs: []\nskills: []\nturns: {DEFAULT_TURNS}\n---\n{NEW_TASK}\n"
    )


def create_action(api: "MockApi", request: CreateActionRequest) -> ActionChangeResult:
    """A new action in memory; the name must be free and valid."""
    name = request.name.strip()
    if not NAME_RE.fullmatch(name):
        raise ApiException.of(
            ErrorCode.INVALID,
            f"Ungültiger Name „{name}“. Erlaubt sind Kleinbuchstaben, Ziffern und „-“, z. B. "
            "beweis-pruefen.",
            field="name",
        )
    if name in api.state.action_texts:
        raise ApiException.of(
            ErrorCode.CONFLICT,
            f"Die Action „{name}“ gibt es schon. Wähle einen anderen Namen.",
            field="name",
        )
    if len(request.description) > DESCRIPTION_MAX:
        raise ApiException.of(
            ErrorCode.INVALID,
            f"Die Beschreibung ist zu lang (höchstens {DESCRIPTION_MAX} Zeichen).",
            field="description",
        )
    text = new_action_text(name, request.description)
    api.state.action_texts[name] = text
    return ActionChangeResult(
        action=_info(api, name, text),
        message=f"Action „{name}“ angelegt. Schreib jetzt den Auftrag.",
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

DECIDER_WORD = {
    Decider.USER: "du",
    Decider.GATEKEEPER: "Aufsichts-Agent",
    Decider.GATEKEEPER_THEN_USER: "Aufsichts-Agent, bei Zweifel du",
}
PROVIDER_WORD = {Provider.CLAUDE: "Claude", Provider.CODEX: "ChatGPT (Codex)"}
CLAUDE_EFFORTS = (Effort.LOW, Effort.MEDIUM, Effort.HIGH, Effort.XHIGH, Effort.MAX)
NAME_MAX = 80
ADDITION_MAX = 20_000


def count_text(n: int, one: str, many: str) -> str:
    """„1 Datei“, „3 Dateien“."""
    return f"{n} {one if n == 1 else many}"


def provider_of_model(model: str) -> Provider:
    """The provider a model belongs to (the mock knows Claude and gpt models)."""
    return Provider.CODEX if model.startswith("gpt") else Provider.CLAUDE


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
