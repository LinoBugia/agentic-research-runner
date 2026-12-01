"""arr's sections in a project's `CLAUDE.md`: marked blocks and the text functions on them.

arr writes its sections as blocks `<!-- arr:KIND -->…<!-- /arr:KIND -->` (docs/11 §3.4). They are
for Claude Code in the project and never go to research agents; the rest of the file is the
user's project knowledge. `BLOCK_KINDS` lists the kinds arr inserts (today one: `user-agent`),
with title and text from the project template, so more can follow.

Contract (also for preparing runs):

- `strip_arr_blocks(text)` takes out every block arr inserted, of every kind (also kinds this
  module does not know). A mark without its partner raises `ArrError` with a German sentence
  naming the line; it never guesses.
- `insert_block`, `remove_block`, `has_block`, `block_changed`, `context_issues` work on one
  kind. `remove_block` takes out every block of that kind; both raise `ArrError` for a lone mark
  of that kind, `remove_block` also for a block that crosses a block of another kind.
- Where the user sees it first: every lone mark (any kind) is a failing check row of the
  project with a link into the editor, and an issue in the CLAUDE.md tab.
- Text outside the blocks stays character for character, up to blank lines at the seams. A text
  with Windows line ends (`\\r\\n` only) keeps them.

Pure functions on strings; no import from `arr.service`, nothing touches the disk except reading
the package template once.
"""

import re
from dataclasses import dataclass
from importlib import resources

from arr.errors import ArrError

USER_AGENT_BLOCK = "user-agent"
_MARK = re.compile(r"<!-- (/?)arr:([^\s<>]+) -->")


def marks(kind: str) -> tuple[str, str]:
    """Opening and closing mark of a block."""
    return f"<!-- arr:{kind} -->", f"<!-- /arr:{kind} -->"


@dataclass(frozen=True)
class BlockKind:
    """One kind of section arr inserts into a project's CLAUDE.md."""

    kind: str
    title: str
    description: str
    off_hint: str
    text: str  # the block as arr inserts it, marks included, with `\n` line ends


@dataclass(frozen=True)
class ContextIssue:
    """A mark without its partner: kind, line (from 1) and a German sentence."""

    kind: str
    line: int
    message: str


@dataclass(frozen=True)
class _Span:
    kind: str
    start: int
    end: int  # after the closing mark


def _template_block(kind: str) -> str:
    template = resources.files("arr").joinpath("templates", "project", "CLAUDE.md")
    text = template.read_text(encoding="utf-8")
    opening, closing = marks(kind)
    start = text.index(opening)
    return text[start : text.index(closing, start) + len(closing)]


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


# --- scanning -------------------------------------------------------------------------------


def _line(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _scan(text: str) -> tuple[list[_Span], list[ContextIssue]]:
    """All complete blocks and all lone marks, of every kind, in order of the text.

    One pass; lines are counted on the way (linear also for many lone marks)."""
    spans: list[_Span] = []
    issues: list[ContextIssue] = []
    open_at: dict[str, tuple[int, int]] = {}  # kind -> (index, line) of the opening mark
    line, pos = 1, 0

    def missing_close(kind: str, at_line: int) -> ContextIssue:
        opening_mark, closing_mark = marks(kind)
        return ContextIssue(
            kind,
            at_line,
            f"In der CLAUDE.md fehlt „{closing_mark}“ zu „{opening_mark}“. Ergänze die "
            "schließende Marke.",
        )

    for match in _MARK.finditer(text):
        line += text.count("\n", pos, match.start())
        pos = match.start()
        closing, kind = match.group(1) == "/", match.group(2)
        if not closing:
            if kind in open_at:  # a second opening before the closing one
                issues.append(missing_close(kind, open_at[kind][1]))
            open_at[kind] = (match.start(), line)
        elif kind in open_at:
            spans.append(_Span(kind, open_at.pop(kind)[0], match.end()))
        else:
            opening_mark, closing_mark = marks(kind)
            issues.append(
                ContextIssue(
                    kind,
                    line,
                    f"In der CLAUDE.md steht „{closing_mark}“ ohne öffnendes „{opening_mark}“. "
                    "Ergänze die fehlende Marke oder entferne die andere.",
                )
            )
    for kind, (_at, at_line) in open_at.items():
        issues.append(missing_close(kind, at_line))
    issues.sort(key=lambda i: i.line)
    return spans, issues


def context_issues(text: str) -> list[ContextIssue]:
    """Marks without their partner (every kind), sorted by line."""
    return _scan(text)[1]


def _refuse(issues: list[ContextIssue]) -> None:
    if issues:
        first = issues[0]
        raise ArrError(f"Zeile {first.line}: {first.message}")


def has_block(text: str, kind: str) -> bool:
    """Whether the text holds a complete block of this kind."""
    return any(s.kind == kind for s in _scan(text)[0])


# --- line ends ------------------------------------------------------------------------------


def _to_lf(text: str) -> tuple[str, bool]:
    """The text with `\\n` line ends, and whether it used `\\r\\n` throughout."""
    crlf = "\r\n" in text and text.count("\r\n") == text.count("\n")
    return (text.replace("\r\n", "\n"), True) if crlf else (text, False)


def _back(text: str, crlf: bool) -> str:
    return text.replace("\n", "\r\n") if crlf else text


# --- changing the text ----------------------------------------------------------------------


def _cut(text: str, start: int, end: int) -> str:
    head, tail = text[:start], text[end:]
    cut = head.rstrip(" \t")
    if not cut or cut.endswith("\n"):
        head = cut  # spaces in front of the mark on its own line
    head, tail = head.rstrip("\n"), tail.lstrip("\n")
    if head and tail:
        return f"{head}\n\n{tail}"
    if head:
        return head + "\n"
    return tail


def _remove(text: str, spans: list[_Span]) -> str:
    # merge overlapping blocks of different kinds, then cut from the back
    merged: list[tuple[int, int]] = []
    for span in sorted(spans, key=lambda s: s.start):
        if merged and span.start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], span.end))
        else:
            merged.append((span.start, span.end))
    for start, end in reversed(merged):
        text = _cut(text, start, end)
    return text


def remove_block(text: str, kind: str) -> str:
    """Take every block of this kind out; `ArrError` for a lone mark of this kind."""
    lf, crlf = _to_lf(text)
    spans, issues = _scan(lf)
    _refuse([i for i in issues if i.kind == kind])
    mine = [s for s in spans if s.kind == kind]
    if not mine:
        return text
    for block in mine:  # crossing blocks would leave a lone mark of the other kind
        for other in spans:
            if other.kind != kind and (
                block.start < other.start < block.end < other.end
                or other.start < block.start < other.end < block.end
            ):
                raise ArrError(
                    f"Zeile {_line(lf, block.start)}: Der Abschnitt „{marks(kind)[0]}“ "
                    f"überschneidet sich mit „{marks(other.kind)[0]}“. Trenne die beiden Blöcke "
                    "in der CLAUDE.md, dann lässt er sich schalten."
                )
    return _back(_remove(lf, mine), crlf)


def insert_block(text: str, kind: str) -> str:
    """Append arr's block of this kind at the end; a text that has it stays the same.

    `ArrError` for a lone mark of this kind (inserting would make it worse)."""
    lf, crlf = _to_lf(text)
    spans, issues = _scan(lf)
    _refuse([i for i in issues if i.kind == kind])
    if any(s.kind == kind for s in spans):
        return text
    block = BLOCKS[kind].text
    out = block + "\n" if not lf.strip() else lf.rstrip("\n") + "\n\n" + block + "\n"
    return _back(out, crlf)


def block_changed(text: str, kind: str) -> bool:
    """Whether a block of this kind differs from arr's text (switching it off loses that)."""
    lf, _crlf = _to_lf(text)
    template = BLOCKS[kind].text if kind in BLOCKS else None
    return any(s.kind == kind and lf[s.start : s.end] != template for s in _scan(lf)[0])


def strip_arr_blocks(text: str) -> str:
    """The project knowledge of a CLAUDE.md: the text without any of arr's blocks.

    Takes out blocks of every kind, also unknown ones. A mark without its partner raises
    `ArrError` („Zeile N: …“); the text is never guessed.
    """
    lf, crlf = _to_lf(text)
    spans, issues = _scan(lf)
    _refuse(issues)
    if not spans:
        return text
    return _back(_remove(lf, spans), crlf)
