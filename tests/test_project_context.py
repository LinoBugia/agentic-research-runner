"""The core module of arr's blocks in a CLAUDE.md (`arr.project_context`): pure text functions,
`strip_arr_blocks` (project knowledge for research agents), line ends, lone marks."""

import ast
from pathlib import Path

import pytest

import arr.project_context as core
from arr.errors import ArrError
from arr.project_context import (
    BLOCKS,
    USER_AGENT_BLOCK,
    block_changed,
    context_issues,
    has_block,
    insert_block,
    remove_block,
    strip_arr_blocks,
)
from arr.service import mock_projects

KIND = USER_AGENT_BLOCK
OPEN, CLOSE = f"<!-- arr:{KIND} -->", f"<!-- /arr:{KIND} -->"
BLOCK = BLOCKS[KIND].text
OTHER = "<!-- arr:mcp -->\n## Werkzeuge\n- start_run\n<!-- /arr:mcp -->"


# --- A1: in the core, used by the mock ---------------------------------------------------------


def test_the_core_imports_nothing_from_the_service_and_the_mock_uses_it() -> None:
    tree = ast.parse(Path(core.__file__).read_text("utf-8"))
    imported = [
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in getattr(node, "names", [])
    ]
    assert not [m for m in imported if m and m.startswith("arr.service")], imported
    for name in ("insert_block", "remove_block", "has_block", "context_issues", "BLOCKS"):
        assert getattr(mock_projects, name) is getattr(core, name), name


# --- A2: strip_arr_blocks -----------------------------------------------------------------------


def test_strip_without_a_block_returns_the_text_unchanged() -> None:
    text = "# P\n\nWissen mit <!-- normalem Kommentar -->.\n"
    assert strip_arr_blocks(text) is text or strip_arr_blocks(text) == text


def test_strip_one_block_keeps_the_rest_char_by_char() -> None:
    head = "# P\n\nLemma 2  \n"
    tail = "## Notizen\n- $n \\ge 3$\nEnde ohne Zeilenende"
    assert strip_arr_blocks(f"{head}\n{BLOCK}\n\n{tail}") == head.rstrip("\n") + "\n\n" + tail


def test_strip_two_blocks_and_an_unknown_kind() -> None:
    text = f"# P\n{BLOCK}\nMitte\n\n{OTHER}\nEnde\n{BLOCK}\n"
    assert strip_arr_blocks(text) == "# P\n\nMitte\n\nEnde\n"
    assert strip_arr_blocks(OTHER) == ""


@pytest.mark.parametrize(
    ("text", "line", "words"),
    [
        (f"# P\n\n{OPEN}\nohne Ende\n", 3, "fehlt"),
        (f"# P\n{CLOSE}\n", 2, "ohne öffnendes"),
        (f"# P\n{BLOCK}\n\nText\n{OPEN}\n", 15, "fehlt"),  # lone mark after a full block (B8)
        ("# P\n<!-- arr:mcp -->\n", 2, "fehlt"),  # unknown kind
    ],
)
def test_strip_refuses_a_lone_mark_with_a_sentence(text: str, line: int, words: str) -> None:
    with pytest.raises(ArrError) as caught:
        strip_arr_blocks(text)
    assert caught.value.message.startswith(f"Zeile {line}: In der CLAUDE.md")
    assert words in caught.value.message


def test_crlf_stays_crlf_after_strip_insert_and_remove() -> None:
    text = "# P\r\n\r\nWissen\r\n"
    inserted = insert_block(text, KIND)
    assert inserted.startswith(text) and inserted.endswith(CLOSE + "\r\n")
    assert "\n" not in inserted.replace("\r\n", "")
    assert remove_block(inserted, KIND) == text
    assert strip_arr_blocks(inserted) == text
    middle = "# P\r\n\r\n" + BLOCK.replace("\n", "\r\n") + "\r\n\r\nNach dem Block\r\n"
    assert remove_block(middle, KIND) == "# P\r\n\r\nNach dem Block\r\n"
    assert has_block(middle, KIND) and not block_changed(middle, KIND)


def test_mixed_line_ends_are_left_as_they_are() -> None:
    text = f"# P\r\nWissen\n\n{BLOCK}\n"
    assert remove_block(text, KIND) == "# P\r\nWissen\n"


# --- single kinds: lone marks are errors, changed blocks are recognised ------------------------


def test_lone_mark_after_a_full_block_is_an_issue_and_switching_refuses() -> None:
    text = f"# P\n{BLOCK}\nText\n{OPEN}\n"
    assert [(i.kind, i.line) for i in context_issues(text)] == [(KIND, 14)]
    for change in (remove_block, insert_block):
        with pytest.raises(ArrError):
            change(text, KIND)
    assert has_block(text, KIND)  # the full block is still found


def test_block_changed_only_when_it_differs_from_arrs_text() -> None:
    assert not block_changed(f"# P\n\n{BLOCK}\n", KIND)
    edited = BLOCK.replace("Arbeiten mit arr", "Arbeiten mit arr (eigene Notiz)")
    assert block_changed(f"# P\n\n{edited}\n", KIND)
    assert not block_changed("# P\n", KIND)
