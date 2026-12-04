"""Actions of a workfolder: one Markdown file with a YAML head per action, `actions/<name>.md`
(research-docs/11 §3.1, §4.1).

An action is its task (the text under the head), the expected submission (`format`, optional
`name`, `choices` only for `decision`), the kinds of inputs it takes, the tool skills it names,
the turns without a submission and a description for you. This module reads and checks the
files with one hardened reader, lists and loads them, and creates the start actions of a new
workfolder. It imports nothing from `arr.service`: the service and the mock build their API
models from `Action` and `ActionProblem`.

The folder belongs to the user but lies on the disk: files are read without following links,
without blocking on FIFOs, limited in size and as UTF-8 only. The head is limited in size and
depth before `ruamel` sees it, and anchors and aliases are refused (an alias bomb never gets
built). Only `<name>.md` with a valid name counts; everything else in the folder is passed over.

A problem makes the action unusable (`Action` is None), except a *hint*: a tool skill the
action names that is missing or broken. The file is fine then; the skill is not. The start
mask shows such a skill unchecked and locked, with the way out (Entscheidung 14 of the user).

Parameters (Auftrag W4c-07, Sammlung N35, research-docs/11 O10): every `{{name}}` in the task
is a parameter (lower case letters, digits, `_`, a letter first, at most 32 characters);
`params:` in the head may give it `default`, `min`, `max` and `doc` (the form of a flow's
`params`). Other double braces stay text (`e^{{a+b}}`); the flow spelling `{{ params.n }}` and
a word that is almost a name get a hint. `fill_params` puts the values in, in one pass, and
`check_param_value` checks a value as the start mask sends it.
"""

import contextlib
import difflib
import errno
import json
import math
import os
import re
import secrets
import stat
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from arr.errors import ArrError
from arr.resolve import too_nested
from arr.skills import ARR_SKILL, SkillCatalog
from arr.submissions.formats import BUILTIN

ACTIONS_DIR = "actions"
"""Folder of the actions in the workfolder; an action is `actions/<name>.md`."""
SUFFIX = ".md"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
INPUT_KINDS = ("file", "folder", "run", "phase", "submission", "channel", "transcript")
HEAD_KEYS = ("name", "description", "submission", "inputs", "skills", "turns", "params")
PARAM_KEYS = ("default", "min", "max", "doc")
MAX_PARAMS = 20
PARAM_DOC_MAX = 300
PARAM_VALUE_MAX = 2000
PARAM_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
"""A parameter name (always with `fullmatch`)."""
# one quantifier only: `\s*` around a lazy group ran cubic on blanks after an open `{{`
_SLOT = re.compile(r"\{\{([^{}]*)\}\}")
"""Double braces with what is between them (no braces inside)."""
_ALMOST = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,40}")
# [0-9], not \d: `\d` also takes Arabic-Indic and full-width digits
_NUMBER = re.compile(r"[+-]?([0-9]{1,15}(\.[0-9]{0,15})?|\.[0-9]{1,15})([eE][+-]?[0-9]{1,3})?")
_WHOLE = re.compile(r"[+-]?[0-9]{1,15}")
NUMBER_MAX = 10**15  # a number of a parameter is at most this large (amount)
_LONG_DIGITS = re.compile(r"[0-9]{4000,}")
SUBMISSION_KEYS = ("format", "name", "choices")
FORMATS = tuple(BUILTIN)
"""text, artifact, review, rating, list, decision"""
DEFAULT_TURNS = 3
TURNS_MAX = 20
DESCRIPTION_MAX = 300
MAX_HEAD_BYTES = 8 * 1024
MAX_HEAD_DEPTH = 4
"""Collections inside each other (block and flow); a flat head needs two."""
MAX_RAW_DEPTH = 32
"""Brackets `[` `{` inside each other in the raw head, counted regardless of quotes."""
MAX_ACTION_BYTES = 256 * 1024
MAX_ACTIONS = 500
"""The list reads at most this many files; beyond it a hint, no long wait."""
START_ACTIONS = (
    "beweis-schreiben",
    "bewerten",
    "gegenlesen",
    "ideen",
    "pruefen",
    "weiter-oder-stopp",
    "zusammenfassen",
)
"""Actions arr ships: package data `templates/actions/<name>.md`."""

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
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_BIDI = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
"""Direction marks and overrides: they reorder what you see (e.g. U+202E)."""
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_LINK_ERRNOS = {errno.ELOOP, errno.EMLINK}

ACTIONS_LINK = (
    f"Der Ordner {ACTIONS_DIR} im Workfolder ist ein Link oder kein Ordner. arr folgt dort "
    "keinen Links. Ersetze ihn durch einen echten Ordner."
)


# --------------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Submission:
    """The expected submission: built-in format, optional name (versions), choices only for
    `decision`."""

    format: str
    name: str | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ActionParam:
    """A parameter of an action: a number when `default` is a number or `min`/`max` is set,
    else a text. Without `default` the start needs a value."""

    name: str
    number: bool = False
    default: str | int | float | None = None
    min: int | float | None = None
    max: int | float | None = None
    doc: str = ""

    @property
    def required(self) -> bool:
        return self.default is None

    @property
    def whole(self) -> bool:
        """A number that must be a whole number: every given bound and default is one."""
        given = [v for v in (self.default, self.min, self.max) if v is not None]
        return self.number and all(isinstance(v, int) for v in given)


@dataclass(frozen=True, slots=True)
class Action:
    """A checked action. `inputs` are kinds as text (`INPUT_KINDS`), `skills` the tool skills
    named in the file (also a missing or broken one, see `ActionProblem.hint`), `task` the
    text under the head."""

    name: str
    description: str
    submission: Submission
    inputs: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    turns: int = DEFAULT_TURNS
    task: str = ""
    skills_unusable: tuple[str, ...] = ()
    """Skills of `skills` the workfolder does not have or that are broken (each with a hint):
    a start leaves them out."""
    params: tuple[ActionParam, ...] = ()
    """The parameters, in the order of their first place in the task."""


@dataclass(frozen=True, slots=True)
class ActionProblem:
    """A problem of an action file: line in the whole file (None: the file as such), a German
    sentence with what to do, the key it is about. A `hint` does not make the action unusable:
    a tool skill the file names is missing or broken (the start leaves it out)."""

    line: int | None
    message: str
    field: str | None = None
    hint: bool = False


@dataclass(frozen=True, slots=True)
class ActionDraft:
    """What a file gives, also when it has errors: the readable parts and all problems.
    `action` is the checked action, None as soon as one problem is no hint."""

    name: str
    description: str = ""
    submission: Submission | None = None
    inputs: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    turns: int = DEFAULT_TURNS
    task: str = ""
    skills_unusable: tuple[str, ...] = ()
    params: tuple[ActionParam, ...] = ()
    problems: tuple[ActionProblem, ...] = ()
    size: int = 0

    @property
    def action(self) -> Action | None:
        if self.submission is None or any(not p.hint for p in self.problems):
            return None
        return Action(
            name=self.name,
            description=self.description,
            submission=self.submission,
            inputs=self.inputs,
            skills=self.skills,
            turns=self.turns,
            task=self.task,
            skills_unusable=self.skills_unusable,
            params=self.params,
        )


class ActionList(list[ActionDraft]):
    """The actions of a folder, by name; `more` counts the files left unread (over
    `MAX_ACTIONS`)."""

    more: int = 0


@dataclass(frozen=True, slots=True)
class SkillSets:
    """Skill names of a workfolder for the check: tool skills, other skills (flows and `arr`,
    never named by an action) and broken ones."""

    tools: frozenset[str] = frozenset()
    others: frozenset[str] = frozenset()
    broken: frozenset[str] = frozenset()


def skill_sets(catalog: SkillCatalog) -> SkillSets:
    """The skill names of `catalog` as the check needs them."""
    tools = {
        name for name, info in catalog.skills.items() if not info.is_group and name != ARR_SKILL
    }
    return SkillSets(
        tools=frozenset(tools),
        others=frozenset(set(catalog.skills) - tools),
        broken=frozenset(catalog.problems),
    )


# --------------------------------------------------------------------------------------------
# Check of one file (research-docs/11 §4.1)
# --------------------------------------------------------------------------------------------


def _suggest(word: str, choices: Iterable[str]) -> str | None:
    found = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return found[0] if found else None


def _listing(words: Sequence[str]) -> str:
    return ", ".join(words[:-1]) + " und " + words[-1] if len(words) > 1 else "".join(words)


def _key_line(mapping: Any, key: Any, fallback: int) -> int:
    """Line of `key` in the whole file (the head starts in line 2)."""
    try:
        return int(mapping.lc.key(key)[0]) + 2
    except (AttributeError, KeyError, TypeError, IndexError):
        return fallback


class _Problems(list[ActionProblem]):
    def add(self, line: int | None, message: str, field: str | None = None) -> None:
        self.append(ActionProblem(line=line, message=message, field=field))

    def hint(self, line: int | None, message: str, field: str | None = None) -> None:
        self.append(ActionProblem(line=line, message=message, field=field, hint=True))


def check_action_text(
    name: str,
    text: str,
    *,
    tool_skills: Iterable[str],
    other_skills: Iterable[str] = (),
    broken_skills: Iterable[str] = (),
) -> tuple[Action | None, list[ActionProblem]]:
    """Check the file of action `name`; every problem with line and a German sentence that says
    what to do. `Action` is None as soon as a problem is no hint."""
    draft = read_action_text(
        name,
        text,
        SkillSets(frozenset(tool_skills), frozenset(other_skills), frozenset(broken_skills)),
    )
    return draft.action, list(draft.problems)


def read_action_text(name: str, text: str, skills: SkillSets) -> ActionDraft:
    """The draft of a file: its readable parts and all problems (`check_action_text`)."""
    problems = _Problems()
    size = len(text.encode("utf-8", errors="surrogatepass"))
    text = text.removeprefix("﻿")  # a byte order mark of an editor is no content
    match = _FRONT.match(text)
    if match is None:
        if _OPEN.match(text):
            problems.add(
                1,
                "Der Kopf ist nicht geschlossen: Nach seinen Einträgen fehlt eine Zeile „---“. "
                "Setze sie zwischen Kopf und Auftrag.",
            )
        else:
            problems.add(
                1,
                "Am Anfang der Datei fehlt der Kopf zwischen zwei Zeilen „---“. Setze ihn vor "
                "den Auftrag, mit name, description und submission.",
            )
        return ActionDraft(name=name, task=text.strip(), problems=tuple(problems), size=size)
    head = match.group(1)
    head_end = 1 + head.count("\n") + 1  # line of the closing `---`
    rest = text[match.end() :]
    task = rest.strip()
    task_line = text.count("\n", 0, match.end() + len(rest) - len(rest.lstrip())) + 1
    values: dict[str, Any] = {"name": name, "task": task, "size": size}
    data = _load_head(head, problems)
    slots = _slots(task, task_line, problems)
    if data is not None:
        _check_head(data, name, problems, values, skills)
        values["params"] = _check_params(data, problems, slots)
    else:
        values["params"] = tuple(ActionParam(n) for n in slots)
    if not task:
        problems.add(
            head_end + 1,
            "Unter dem Kopf fehlt der Auftrag. Schreib dort, was der Agent tun soll.",
            "task",
        )
    return ActionDraft(**values, problems=tuple(problems))


_TOO_DEEP = "Der Kopf ist zu tief verschachtelt. Er braucht nur flache Einträge wie name: pruefen."
_ANCHOR = (
    "Der Kopf enthält einen YAML-Anker oder Verweis („&“ oder „*“ am Anfang eines Werts). "
    "Schreib den Wert aus oder setze ihn in Anführungszeichen."
)
_OPENING = frozenset(
    {
        "BlockMappingStartToken",
        "BlockSequenceStartToken",
        "FlowMappingStartToken",
        "FlowSequenceStartToken",
    }
)
_CLOSING = frozenset({"BlockEndToken", "FlowMappingEndToken", "FlowSequenceEndToken"})


def _scan_head(head: str) -> str | None:
    """Why the head is refused before it is built, or None.

    Two walls, neither of them fooled by quotes, block texts or continuation lines: first the
    brackets are counted in the raw text, regardless of quotes (`MAX_RAW_DEPTH`, generous, so
    no flat head with brackets in its text is refused); then the tokens of ruamel's scanner,
    which builds nothing and does not recurse: nesting deeper than `MAX_HEAD_DEPTH`, an anchor
    or an alias stops it at once. A head the scanner cannot read is left to the parser, which
    reports it with its line.
    """
    depth = 0
    for ch in head:
        if ch in "[{":
            depth += 1
            if depth > MAX_RAW_DEPTH:
                return _TOO_DEEP
        elif ch in "]}":
            depth = max(0, depth - 1)
    depth = 0
    try:
        for token in YAML(typ="rt").scan(head):
            kind = type(token).__name__
            if kind in ("AnchorToken", "AliasToken"):
                return _ANCHOR
            if kind in _OPENING:
                depth += 1
                if depth > MAX_HEAD_DEPTH:
                    return _TOO_DEEP
            elif kind in _CLOSING:
                depth -= 1
    except YAMLError:
        return None
    except RecursionError:
        return _TOO_DEEP
    return None


def _load_head(head: str, problems: _Problems) -> Any:
    if len(head.encode("utf-8", errors="surrogatepass")) > MAX_HEAD_BYTES:
        problems.add(
            2,
            f"Der Kopf ist zu groß (höchstens {MAX_HEAD_BYTES // 1024} KB). Kürze ihn; lange "
            "Texte gehören in den Auftrag darunter.",
        )
        return None
    refused = _scan_head(head)
    if refused is not None:
        problems.add(2, refused)
        return None
    try:
        data = YAML(typ="rt").load(head)
    except RecursionError:
        data, nested = None, True
    except ValueError:  # an integer past Python's limit of digits (about 4300)
        found = _LONG_DIGITS.search(head)
        problems.add(
            head.count("\n", 0, found.start()) + 2 if found else 2,
            "Der Kopf ist kein gültiges YAML: Eine Zahl hat zu viele Ziffern. Kürze sie.",
        )
        return None
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 2 if mark is not None else 2
        problems.add(
            line,
            "Der Kopf ist kein gültiges YAML. Prüfe Einrückung, Doppelpunkte und "
            "Anführungszeichen (Texte mit „: “ in Anführungszeichen setzen).",
        )
        return None
    else:
        nested = too_nested(data)
    if nested:
        problems.add(
            2,
            "Der Kopf ist zu tief verschachtelt oder zu groß. Er braucht nur flache Einträge "
            "wie name: pruefen.",
        )
        return None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        problems.add(2, "Der Kopf muss Einträge der Form „name: wert“ enthalten.")
        return None
    return data


def _check_head(
    data: dict[Any, Any],
    file_name: str,
    problems: _Problems,
    values: dict[str, Any],
    skills: SkillSets,
) -> None:
    def line(key: str) -> int:
        return _key_line(data, key, 1)

    for key in data:
        if key in HEAD_KEYS:
            continue
        word = str(key)
        guess = _suggest(word, HEAD_KEYS)
        hint = f"Meintest du „{guess}“?" if guess else f"Erlaubt sind {_listing(HEAD_KEYS)}."
        problems.add(_key_line(data, key, 1), f"Unbekannter Schlüssel „{word}“. {hint}", word)

    name = data.get("name")
    if name is None:
        problems.add(1, f"Im Kopf fehlt „name“. Trag den Namen der Action ein: name: {file_name}.")
    elif not isinstance(name, str) or not NAME_RE.fullmatch(name):
        problems.add(
            line("name"),
            f"Ungültiger Name „{name}“. Erlaubt sind Kleinbuchstaben, Ziffern und „-“, z. B. "
            "beweis-pruefen.",
            "name",
        )
    elif name != file_name:
        problems.add(
            line("name"),
            f"Der Name „{name}“ passt nicht zur Datei {file_name}.md. Schreib name: "
            f"{file_name} oder lege eine neue Action an.",
            "name",
        )

    description = data.get("description")
    if description is None or (isinstance(description, str) and not description.strip()):
        problems.add(
            line("description") if "description" in data else 1,
            "Im Kopf fehlt „description“. Beschreib in einem Satz, was die Action tut; die "
            "Beschreibung ist für dich, nicht für den Agenten.",
            "description",
        )
    elif not isinstance(description, str):
        problems.add(line("description"), "„description“ muss ein Text sein.", "description")
    elif len(description) > DESCRIPTION_MAX:
        problems.add(
            line("description"),
            f"Die Beschreibung ist zu lang (höchstens {DESCRIPTION_MAX} Zeichen). Kürze sie "
            "auf einen Satz.",
            "description",
        )
    else:
        values["description"] = " ".join(description.split())

    values["submission"] = _check_submission(data, problems, line)
    values["inputs"] = _check_inputs(data, problems, line)
    values["skills"], values["skills_unusable"] = _check_skills(data, problems, line, skills)

    turns = data.get("turns", DEFAULT_TURNS)
    if isinstance(turns, bool) or not isinstance(turns, int) or not 1 <= turns <= TURNS_MAX:
        problems.add(
            line("turns"),
            f"„turns“ muss eine ganze Zahl von 1 bis {TURNS_MAX} sein (Standard "
            f"{DEFAULT_TURNS}): so oft setzt arr ohne Abgabe fort.",
            "turns",
        )
    else:
        values["turns"] = turns


# --------------------------------------------------------------------------------------------
# Parameters (Auftrag W4c-07 §6.1)
# --------------------------------------------------------------------------------------------


def _slots(task: str, first_line: int, problems: _Problems) -> dict[str, int]:
    """The parameter names of the task with the line of their first place (in that order);
    hints for the flow spelling and for a word that is almost a name; a problem past
    `MAX_PARAMS`."""
    names: dict[str, int] = {}
    where, seen = first_line, 0
    for found in _SLOT.finditer(task):
        inner = found.group(1).strip()
        where += task.count("\n", seen, found.start())  # counted once over the task, not per slot
        seen = found.start()
        if PARAM_NAME_RE.fullmatch(inner):
            if inner in names:
                continue
            if len(names) == MAX_PARAMS:
                problems.add(
                    where,
                    f"Eine Action hat höchstens {MAX_PARAMS} Parameter; „{{{{{inner}}}}}“ ist "
                    "einer zu viel. Fasse Werte zusammen oder schreib sie in den Text.",
                    "params",
                )
                continue
            names[inner] = where
        elif inner.startswith("params.") and PARAM_NAME_RE.fullmatch(inner[7:]):
            name = inner[7:]
            problems.hint(
                where,
                f"„{found.group(0)}“ ist die Schreibweise der Flows. In einer Action schreibst du "
                f"{{{{{name}}}}}; so bleibt es Text.",
                "params",
            )
        elif _ALMOST.fullmatch(inner):
            guess = re.sub(r"[^a-z0-9_]", "_", inner.lower())
            problems.hint(
                where,
                f"„{found.group(0)}“ ist kein Parameter: Ein Name hat nur Kleinbuchstaben, "
                f"Ziffern und _, z. B. {{{{{guess}}}}}. So bleibt es Text.",
                "params",
            )
    return names


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_params(
    data: dict[Any, Any], problems: _Problems, slots: dict[str, int]
) -> tuple[ActionParam, ...]:
    """`params:` of the head against the names of the task; the parameters in task order."""
    raw = data.get("params")
    specs: dict[str, ActionParam] = {}
    if raw is not None and not isinstance(raw, dict):
        problems.add(
            _key_line(data, "params", 1),
            "„params“ muss eine Zuordnung sein, z. B. params: { n: { default: 5, min: 1 } }.",
            "params",
        )
        raw = None
    for key, spec in (raw or {}).items():
        line = _key_line(raw, key, _key_line(data, "params", 1))
        word = str(key)
        if not isinstance(key, str) or not PARAM_NAME_RE.fullmatch(key):
            problems.add(
                line,
                f"Ungültiger Parametername „{_CONTROL.sub('�', word)[:40]}“. Erlaubt sind "
                "Kleinbuchstaben, Ziffern und _, am Anfang ein Buchstabe, z. B. anzahl_ideen.",
                "params",
            )
            continue
        param = _check_param(key, spec, line, problems)
        if param is None:
            continue
        if key not in slots:
            problems.hint(
                line,
                f"Der Parameter „{key}“ kommt im Auftrag nicht vor. Schreib {{{{{key}}}}} an die "
                "Stelle, an der der Wert stehen soll, oder nimm den Eintrag heraus.",
                "params",
            )
            continue
        specs[key] = param
    return tuple(specs.get(name) or ActionParam(name) for name in slots)


def _check_param(name: str, spec: Any, line: int, problems: _Problems) -> ActionParam | None:
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        problems.add(
            line,
            f"Die Angaben zu „{name}“ müssen eine Zuordnung sein, z. B. {name}: {{ default: 5 }}.",
            "params",
        )
        return None
    ok = True
    for key in spec:
        if key not in PARAM_KEYS:
            word = _CONTROL.sub("�", str(key))[:40]
            guess = _suggest(word, PARAM_KEYS)
            hint = f"Meintest du „{guess}“?" if guess else f"Erlaubt sind {_listing(PARAM_KEYS)}."
            problems.add(
                _key_line(spec, key, line),
                f"Unbekannte Angabe „{word}“ bei „{name}“. {hint}",
                "params",
            )
            ok = False
    default, low, high, doc = (spec.get(k) for k in PARAM_KEYS)
    if default is not None and not (_number(default) or isinstance(default, str)):
        problems.add(
            _key_line(spec, "default", line),
            f"„default“ von „{name}“ muss ein Text oder eine Zahl sein, kein Wahrheitswert und "
            "keine Liste.",
            "params",
        )
        ok = False
    for key, bound in (("min", low), ("max", high)):
        if bound is not None and not _number(bound):
            problems.add(
                _key_line(spec, key, line),
                f"„{key}“ von „{name}“ muss eine Zahl sein, z. B. {key}: 1.",
                "params",
            )
            ok = False
    if doc is not None and (not isinstance(doc, str) or len(doc) > PARAM_DOC_MAX):
        problems.add(
            _key_line(spec, "doc", line),
            f"„doc“ von „{name}“ muss ein Satz sein, höchstens {PARAM_DOC_MAX} Zeichen.",
            "params",
        )
        ok = False
    for key, value in (("default", default), ("min", low), ("max", high)):
        if ok and _number(value) and _huge(value):
            problems.add(
                _key_line(spec, key, line),
                f"„{key}“ von „{name}“ muss eine Zahl bis {_MAX_WORD} sein (ohne .nan und "
                ".inf). Wähle eine kleinere Zahl.",
                "params",
            )
            ok = False
    if not ok:
        return None
    number = _number(default) or low is not None or high is not None
    if number and isinstance(default, str):
        problems.add(
            _key_line(spec, "default", line),
            f"„{name}“ hat Grenzen, also ist der Standard eine Zahl. Schreib default: 5 statt "
            "eines Textes.",
            "params",
        )
        return None
    if isinstance(default, str) and _text_problem(default) is not None:
        problems.add(
            _key_line(spec, "default", line),
            f"Der Standard von „{name}“: {_text_problem(default)}",
            "params",
        )
        return None
    if low is not None and high is not None and low > high:
        problems.add(
            _key_line(spec, "min", line),
            f"Bei „{name}“ ist min ({low}) größer als max ({high}). Tausche die Werte.",
            "params",
        )
        return None
    if _number(default) and (
        (low is not None and default < low) or (high is not None and default > high)
    ):
        problems.add(
            _key_line(spec, "default", line),
            f"Der Standard {default} von „{name}“ liegt nicht zwischen min und max. Wähle einen "
            "Standard innerhalb der Grenzen.",
            "params",
        )
        return None
    return ActionParam(
        name=name,
        number=number,
        default=default,
        min=low,
        max=high,
        doc=" ".join(doc.split()) if isinstance(doc, str) else "",
    )


def _text_problem(value: str) -> str | None:
    """Why a text value is no parameter value (German, with what to do), None if it is one."""
    if "".join(value.splitlines()) != value:  # also U+2028, U+2029, U+0085 (task.md breaks there)
        return "Ein Wert hat nur eine Zeile. Nimm die Zeilenumbrüche heraus."
    if len(value) > PARAM_VALUE_MAX:
        return f"Ein Wert hat höchstens {PARAM_VALUE_MAX} Zeichen. Kürze ihn."
    if _CONTROL.search(value) or "\t" in value or _BIDI.search(value):
        return "Der Wert enthält Steuer- oder Richtungszeichen. Nimm sie heraus."
    return None


_MAX_WORD = "10^15"


def _huge(value: int | float) -> bool:
    """Not finite, or larger in amount than `NUMBER_MAX` (no float for a huge int)."""
    if isinstance(value, int):
        return abs(value) > NUMBER_MAX
    return not math.isfinite(value) or abs(value) > NUMBER_MAX


def number_text(value: int | float) -> str:
    """A number in the usual spelling: `3`, not `3.0`; `2.5`."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def check_param_value(param: ActionParam, raw: str) -> tuple[str | None, str | None]:
    """(the text put into the task, None) or (None, a German sentence for the field). An
    empty value takes the default; a parameter without one needs a value."""
    text = raw.strip()
    if not text:
        if param.default is None:
            return None, f"Trag einen Wert für „{param.name}“ ein."
        return (number_text(param.default) if _number(param.default) else str(param.default)), None
    if not param.number:
        problem = _text_problem(raw)
        return (None, problem) if problem else (text, None)
    spelled = text.replace(",", ".") if text.count(",") == 1 and "." not in text else text
    if not _NUMBER.fullmatch(spelled):
        return None, f"„{param.name}“ ist eine Zahl. Gib eine Zahl ein, z. B. {_example(param)}."
    value: int | float = int(spelled) if _WHOLE.fullmatch(spelled) else float(spelled)
    if not math.isfinite(value):
        return None, f"„{param.name}“ ist eine Zahl. Gib eine Zahl ein, z. B. {_example(param)}."
    if _huge(value):
        return None, f"„{param.name}“ ist höchstens {_MAX_WORD} groß. Gib eine kleinere Zahl ein."
    if param.whole and not float(value).is_integer():
        return None, f"„{param.name}“ ist eine ganze Zahl. Gib z. B. {_example(param)} ein."
    if (param.min is not None and value < param.min) or (
        param.max is not None and value > param.max
    ):
        return None, f"„{param.name}“ muss {_bounds(param)} liegen."
    if param.whole:
        value = int(value)
    return number_text(value), None


def _example(param: ActionParam) -> str:
    for value in (param.default, param.min, param.max):
        if _number(value):
            return number_text(value)  # type: ignore[arg-type]
    return "3"


def _bounds(param: ActionParam) -> str:
    low = number_text(param.min) if param.min is not None else None
    high = number_text(param.max) if param.max is not None else None
    if low is not None and high is not None:
        return f"zwischen {low} und {high}"
    return f"bei mindestens {low}" if low is not None else f"bei höchstens {high}"


def fill_params(task: str, values: dict[str, str]) -> str:
    """The task with the values in, in one pass: a `{{x}}` inside a value stays text, and only
    the task changes (never the addition or the list of inputs, which callers add after)."""

    def put(found: re.Match[str]) -> str:
        inner = found.group(1).strip()
        if PARAM_NAME_RE.fullmatch(inner) and inner in values:
            return values[inner]
        return found.group(0)

    return _SLOT.sub(put, task)


def _check_submission(data: dict[Any, Any], problems: _Problems, line: Any) -> Submission | None:
    allowed = f"Erlaubt sind {_listing(FORMATS)}."
    sub = data.get("submission")
    if sub is None:
        problems.add(
            1,
            "Im Kopf fehlt „submission“. Gib das Format der Abgabe an, z. B. submission: "
            "{ format: text }.",
            "submission",
        )
        return None
    if isinstance(sub, str):
        problems.add(
            line("submission"),
            f"„submission“ braucht die Form {{ format: … }}. Schreib submission: "
            f"{{ format: {sub} }}.",
            "submission",
        )
        return None
    if not isinstance(sub, dict):
        problems.add(
            line("submission"), "„submission“ braucht die Form { format: text }.", "submission"
        )
        return None
    here = line("submission")
    ok = True
    for key in sub:
        if key not in SUBMISSION_KEYS:
            guess = _suggest(str(key), SUBMISSION_KEYS)
            hint = f"Meintest du „{guess}“?" if guess else "Erlaubt sind format, name und choices."
            problems.add(
                _key_line(sub, key, here),
                f"Unbekannter Schlüssel „{key}“ in „submission“. {hint}",
                f"submission.{key}",
            )
            ok = False
    fmt = sub.get("format")
    if fmt is None:
        problems.add(here, f"In „submission“ fehlt „format“. {allowed}", "submission.format")
        return None
    if not isinstance(fmt, str) or fmt not in FORMATS:
        guess = _suggest(str(fmt), FORMATS)
        hint = f"Meintest du „{guess}“?" if guess else allowed
        problems.add(
            _key_line(sub, "format", here),
            f"Unbekanntes Format „{fmt}“. {hint}",
            "submission.format",
        )
        return None
    name = sub.get("name")
    if name is not None and (not isinstance(name, str) or not NAME_RE.fullmatch(name)):
        problems.add(
            _key_line(sub, "name", here),
            f"Ungültiger Name der Abgabe „{name}“. Erlaubt sind Kleinbuchstaben, Ziffern und "
            "„-“, z. B. beweis.",
            "submission.name",
        )
        ok = False
    choices = sub.get("choices")
    if choices is not None and fmt != "decision":
        problems.add(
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
        problems.add(
            _key_line(sub, "choices", here),
            "Das Format decision braucht „choices“ mit mindestens zwei Möglichkeiten als Text, "
            "z. B. choices: [weiter, stopp].",
            "submission.choices",
        )
        ok = False
    if not ok:
        return None
    return Submission(
        format=fmt,
        name=name,
        choices=tuple(str(c) for c in choices) if isinstance(choices, list) else (),
    )


def _check_inputs(data: dict[Any, Any], problems: _Problems, line: Any) -> tuple[str, ...]:
    raw = data.get("inputs", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        problems.add(
            line("inputs"),
            "„inputs“ muss eine Liste sein, z. B. inputs: [file, submission]; ohne Eingaben: "
            "inputs: [].",
            "inputs",
        )
        return ()
    kinds: list[str] = []
    for value in raw:
        word = str(value)
        if word not in INPUT_KINDS:
            guess = _GERMAN_KINDS.get(word.lower()) or _suggest(word, INPUT_KINDS)
            hint = f"Meintest du „{guess}“?" if guess else f"Erlaubt sind {_listing(INPUT_KINDS)}."
            problems.add(line("inputs"), f"Unbekannte Eingabe-Art „{word}“. {hint}", "inputs")
            continue
        if word in kinds:
            problems.add(
                line("inputs"),
                f"„{word}“ steht zweimal in „inputs“. Lass einen Eintrag weg.",
                "inputs",
            )
            continue
        kinds.append(word)
    return tuple(kinds)


def _check_skills(
    data: dict[Any, Any], problems: _Problems, line: Any, skills: SkillSets
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The skills of the file and those of them the workfolder cannot give."""
    raw = data.get("skills", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        problems.add(
            line("skills"),
            "„skills“ muss eine Liste von Namen sein, z. B. skills: [sympy-check]; ohne Skills: "
            "skills: [].",
            "skills",
        )
        return (), ()
    out: list[str] = []
    unusable: list[str] = []
    for value in raw:
        word = str(value)
        if word in out:
            continue
        if word in skills.tools:
            out.append(word)
        elif word in skills.others:
            problems.add(
                line("skills"),
                f"„{word}“ ist kein Werkzeug-Skill. Eine Action nennt nur Werkzeug-Skills; "
                "Flows und der Skill arr gehen hier nicht.",
                "skills",
            )
        elif word in skills.broken:
            out.append(word)
            unusable.append(word)
            problems.hint(
                line("skills"),
                f"Der Skill „{word}“ ist ungültig. Repariere ihn unter Skills oder nimm ihn aus "
                "der Action; ein Start lässt ihn bis dahin weg.",
                "skills",
            )
        elif not NAME_RE.fullmatch(word):
            problems.add(
                line("skills"),
                f"„{word}“ ist kein gültiger Skill-Name. Erlaubt sind Kleinbuchstaben, Ziffern "
                "und „-“.",
                "skills",
            )
        else:
            out.append(word)
            unusable.append(word)
            guess = _suggest(word, sorted(skills.tools))
            way = f"Meintest du „{guess}“? " if guess else ""
            problems.hint(
                line("skills"),
                f"Den Skill „{word}“ gibt es im Workfolder nicht. {way}Leg ihn unter Skills an "
                "oder nimm ihn aus der Action; ein Start lässt ihn bis dahin weg.",
                "skills",
            )
    return tuple(out), tuple(unusable)


# --------------------------------------------------------------------------------------------
# Reading the folder without following links or blocking
# --------------------------------------------------------------------------------------------


def _reason(exc: OSError) -> str:
    """The cause of an `OSError` in German (`strerror` is English)."""
    from arr.workfolder import os_reason  # here: arr.workfolder imports this module

    return os_reason(exc)


class ActionFileError(ArrError):
    """An action file arr does not read: a link, no regular file, too large or no UTF-8."""


def check_name(name: str) -> str | None:
    """Why `name` is no valid action name, or None (no path, no `..`, no control character)."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return (
            f"Ungültiger Name „{_CONTROL.sub('�', str(name))[:80]}“. Erlaubt sind "
            "Kleinbuchstaben, Ziffern und „-“ (höchstens 64 Zeichen), z. B. beweis-pruefen."
        )
    return None


def open_actions_dir(workfolder: str | Path, *, create: bool = False) -> int | None:
    """Descriptor of `<workfolder>/actions`, following no link; None if it is missing (and
    `create` is false). Raises `ActionFileError` for a link or something that is no folder."""
    try:
        base = os.open(Path(workfolder), os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        raise ActionFileError(f"Der Workfolder ist nicht lesbar ({_reason(exc)}).") from None
    try:
        if create:
            with contextlib.suppress(FileExistsError):
                os.mkdir(ACTIONS_DIR, 0o755, dir_fd=base)
        return os.open(ACTIONS_DIR, _DIR_FLAGS, dir_fd=base)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (*_LINK_ERRNOS, errno.ENOTDIR):
            raise ActionFileError(ACTIONS_LINK) from None
        raise ActionFileError(
            f"Der Ordner {ACTIONS_DIR} ist nicht lesbar ({_reason(exc)})."
        ) from None
    finally:
        os.close(base)


def entry_named(folder: int, name: str) -> str | None:
    """The entry of the open folder that is `<name>.md` on this file system: the name itself,
    another spelling on a file system without case (e.g. `Upper.md` for `upper`), or None."""
    file = name + SUFFIX
    try:
        os.stat(file, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    entries = os.listdir(folder)
    if file in entries:
        return file
    folded = file.casefold()
    return next((e for e in entries if e.casefold() == folded), file)


def read_action_bytes(folder: int, name: str, *, listed: bool = False) -> bytes:
    """The bytes of `<name>.md` in the open folder: a regular file of at most
    `MAX_ACTION_BYTES`, no link, no FIFO. Only the entry with exactly this name counts (a file
    the list does not show is not read either). `listed`: the caller took the name from the
    folder's list. Raises `FileNotFoundError` or `ActionFileError`."""
    file = name + SUFFIX
    if not listed and entry_named(folder, name) != file:
        raise FileNotFoundError(file)
    info = os.stat(file, dir_fd=folder, follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode):
        raise ActionFileError(
            f"{file} ist ein Link. arr folgt im Ordner {ACTIONS_DIR} keinen Links. Ersetze ihn "
            "durch die Datei selbst."
        )
    if stat.S_ISDIR(info.st_mode):
        raise ActionFileError(f"{file} ist ein Ordner, keine Datei. Benenne den Ordner um.")
    if not stat.S_ISREG(info.st_mode):
        raise ActionFileError(
            f"{file} ist keine normale Datei (z. B. eine Pipe). Ersetze sie durch eine Textdatei."
        )
    try:
        fd = os.open(file, _READ_FLAGS, dir_fd=folder)
    except OSError as exc:
        if exc.errno in _LINK_ERRNOS:
            raise ActionFileError(f"{file} ist ein Link. arr folgt dort keinen Links.") from None
        if isinstance(exc, FileNotFoundError):
            raise
        raise ActionFileError(f"{file} ist nicht lesbar ({_reason(exc)}).") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ActionFileError(f"{file} ist keine normale Datei. Ersetze sie durch eine Datei.")
        if info.st_size > MAX_ACTION_BYTES:
            raise _too_large(file)
        data = b""
        while len(data) <= MAX_ACTION_BYTES:
            chunk = os.read(fd, MAX_ACTION_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError as exc:
        raise ActionFileError(f"{file} ist nicht lesbar ({_reason(exc)}).") from None
    finally:
        os.close(fd)
    if len(data) > MAX_ACTION_BYTES:
        raise _too_large(file)
    return data


def _too_large(file: str) -> ActionFileError:
    return ActionFileError(
        f"{file} ist zu groß (höchstens {MAX_ACTION_BYTES // 1024} KB). Kürze den Auftrag."
    )


def decode_action(name: str, data: bytes) -> str:
    """UTF-8 text of an action file, or `ActionFileError`."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ActionFileError(
            f"{name}{SUFFIX} ist keine UTF-8-Textdatei. Speichere sie im Editor als UTF-8."
        ) from None


def action_names(folder: int) -> list[str]:
    """Names of the action files in the open folder, sorted; hidden files, other endings and
    invalid names are passed over."""
    names = []
    for entry in os.listdir(folder):
        if entry.endswith(SUFFIX) and NAME_RE.fullmatch(entry[: -len(SUFFIX)]):
            names.append(entry[: -len(SUFFIX)])
    return sorted(names)


def _draft(folder: int, name: str, skills: SkillSets, *, listed: bool = False) -> ActionDraft:
    try:
        data = read_action_bytes(folder, name, listed=listed)
        text = decode_action(name, data)
    except ActionFileError as exc:
        return ActionDraft(name=name, problems=(ActionProblem(line=None, message=exc.message),))
    except OSError as exc:
        message = f"{name}{SUFFIX} ist nicht lesbar ({_reason(exc)})."
        return ActionDraft(name=name, problems=(ActionProblem(line=None, message=message),))
    return read_action_text(name, text, skills)


def discover_actions(
    workfolder: str | Path, catalog: SkillCatalog, *, limit: int = MAX_ACTIONS
) -> ActionList:
    """The actions in `<workfolder>/actions`, checked, by name; at most `limit` files are read
    (`ActionList.more` counts the rest). A missing folder gives an empty list; a link or no
    folder raises `ActionFileError`. A file arr does not read appears as an invalid action."""
    skills = skill_sets(catalog)
    folder = open_actions_dir(workfolder)
    out = ActionList()
    if folder is None:
        return out
    try:
        names = action_names(folder)
        out.extend(_draft(folder, name, skills, listed=True) for name in names[:limit])
        out.more = max(0, len(names) - limit)
    finally:
        os.close(folder)
    return out


def read_action(workfolder: str | Path, name: str, catalog: SkillCatalog) -> ActionDraft:
    """The draft of one action; `FileNotFoundError` if there is no such file."""
    problem = check_name(name)
    if problem is not None:
        raise ActionFileError(problem)
    folder = open_actions_dir(workfolder)
    if folder is None:
        raise FileNotFoundError(name)
    try:
        if entry_named(folder, name) != name + SUFFIX:
            raise FileNotFoundError(name)
        return _draft(folder, name, skill_sets(catalog), listed=True)
    finally:
        os.close(folder)


def load_action(workfolder: str | Path, name: str, catalog: SkillCatalog) -> Action:
    """The checked action `name`; `ArrError` with a German sentence if it is missing or
    invalid (hints, i.e. a missing or broken skill, do not stop it)."""
    try:
        draft = read_action(workfolder, name, catalog)
    except FileNotFoundError:
        raise ArrError(
            f"Die Action „{name}“ gibt es im Workfolder nicht. Leg sie unter Actions an."
        ) from None
    action = draft.action
    if action is None:
        first = next(p for p in draft.problems if not p.hint) if draft.problems else None
        where = f"Zeile {first.line}: " if first and first.line else ""
        reason = f" {where}{first.message}" if first else ""
        raise ArrError(
            f"Die Action „{name}“ ist ungültig.{reason} Behebe es unter Actions im Reiter Datei."
        )
    return action


# --------------------------------------------------------------------------------------------
# New actions and the start actions
# --------------------------------------------------------------------------------------------

NEW_TASK = (
    "Beschreib hier den Auftrag für den Agenten: was er tun soll, womit er arbeitet und was er "
    "abgibt. Eingaben nennt arr ihm selbst."
)
NEW_DESCRIPTION = "Beschreib in einem Satz, was diese Action tut."


def check_description(description: str) -> str | None:
    """Why a description for a new action is refused, or None (length, control characters,
    surrogates)."""
    if len(description) > DESCRIPTION_MAX:
        return f"Die Beschreibung ist zu lang (höchstens {DESCRIPTION_MAX} Zeichen)."
    if (
        _CONTROL.search(description)
        or _BIDI.search(description)
        or any(0xD800 <= ord(ch) <= 0xDFFF for ch in description)
    ):
        return (
            "Die Beschreibung enthält Steuerzeichen, Richtungszeichen oder unvollständige "
            "Zeichen. Schreib sie als einfachen Text; Zeilenumbrüche werden zu Leerzeichen."
        )
    return None


def new_action_text(name: str, description: str = "") -> str:
    """The file of a new action: a filled, valid head and a placeholder task."""
    text = " ".join(description.split()) or NEW_DESCRIPTION
    quoted = json.dumps(text, ensure_ascii=False)  # a JSON string is a valid YAML string
    return (
        f"---\nname: {name}\ndescription: {quoted}\nsubmission: {{ format: text }}\n"
        f"inputs: []\nskills: []\nturns: {DEFAULT_TURNS}\n---\n{NEW_TASK}\n"
    )


def start_action_text(name: str) -> str:
    """The text of start action `name` from the package."""
    node = resources.files("arr").joinpath("templates", ACTIONS_DIR, name + SUFFIX)
    return node.read_text(encoding="utf-8")


@dataclass(frozen=True, slots=True)
class StartActions:
    """Result of `install_start_actions`: names created and names left alone."""

    created: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)


def create_new_file(folder: int, name: str, data: bytes) -> bool:
    """Create `<name>.md` with `data` in the open folder unless something is there (no link
    followed, written to a hidden file first); True if created."""
    file = name + SUFFIX
    try:
        os.stat(file, dir_fd=folder, follow_symlinks=False)
        return False
    except FileNotFoundError:
        pass
    temp = f".{file}.arr-{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(temp, flags, 0o644, dir_fd=folder)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(temp, file, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
    except FileExistsError:
        return False  # appeared meanwhile: never replaced
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=folder)
    return True


def install_start_actions(
    workfolder: str | Path, names: Sequence[str] = START_ACTIONS
) -> StartActions:
    """Create the missing start actions in `<workfolder>/actions/`: never overwrites (also a
    broken file or a link with the same name stays), follows no link; `actions/` is created if
    missing and must not be a link. Raises `ActionFileError` with a German sentence."""
    created: list[str] = []
    existing: list[str] = []
    folder = open_actions_dir(workfolder, create=True)
    assert folder is not None
    try:
        for name in names:
            try:
                made = create_new_file(folder, name, start_action_text(name).encode("utf-8"))
            except OSError as exc:
                raise ActionFileError(
                    f"Die Start-Action „{name}“ ließ sich nicht anlegen ({_reason(exc)}). "
                    f"Prüfe die Rechte im Ordner {ACTIONS_DIR}."
                ) from None
            (created if made else existing).append(name)
    finally:
        os.close(folder)
    return StartActions(created=created, existing=existing)


def start_actions_message(done: StartActions) -> str:
    """German sentence about `install_start_actions` for the GUI and the API."""
    if done.created and done.existing:
        return (
            f"Start-Actions angelegt: {', '.join(done.created)}. Schon vorhanden und nicht "
            f"verändert: {', '.join(done.existing)}."
        )
    if done.created:
        return f"Start-Actions angelegt: {', '.join(done.created)}."
    return (
        f"Alle Start-Actions sind schon da ({', '.join(done.existing)}). arr hat nichts verändert."
    )
