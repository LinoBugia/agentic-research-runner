"""The core module `arr.actions`: model, hardened reader, check, discovery and the start
actions (research-docs/11 §3.1, §4.1; Auftrag W4c-03 A1–A6). Real files in `tmp_path`."""

import ast
import os
import time
from pathlib import Path

import pytest

from arr import actions
from arr.actions import (
    ACTIONS_DIR,
    MAX_ACTION_BYTES,
    START_ACTIONS,
    Action,
    ActionFileError,
    ActionProblem,
    check_action_text,
    discover_actions,
    install_start_actions,
    load_action,
)
from arr.errors import ArrError
from arr.skills import discover_skills
from arr.workfolder import init_workfolder

GOOD = """---
name: {name}
description: Ein Test
submission: {{ format: text }}
inputs: [file]
skills: [sympy-check]
turns: 1
---
Tu etwas.
"""


@pytest.fixture
def wf(tmp_path: Path) -> Path:
    return init_workfolder(tmp_path / "wf")


def catalog(wf: Path):  # noqa: ANN201
    return discover_skills(wf / "skills")


def put(wf: Path, name: str, text: str) -> Path:
    path = wf / ACTIONS_DIR / f"{name}.md"
    path.write_text(text, "utf-8")
    return path


def by_name(wf: Path) -> dict[str, object]:
    return {draft.name: draft for draft in discover_actions(wf, catalog(wf))}


# --- A1: the contract ---------------------------------------------------------------------------


def test_the_module_offers_the_contract_and_imports_nothing_of_the_service() -> None:
    for name in [
        "Action",
        "ActionProblem",
        "check_action_text",
        "discover_actions",
        "load_action",
        "install_start_actions",
        "ACTIONS_DIR",
    ]:
        assert hasattr(actions, name), name
    assert ACTIONS_DIR == "actions"
    tree = ast.parse(Path(actions.__file__).read_text("utf-8"))
    imported = [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ] + [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    assert not [m for m in imported if m.startswith("arr.service")], imported


def test_check_action_text_gives_an_action_or_problems() -> None:
    action, problems = check_action_text("t", GOOD.format(name="t"), tool_skills={"sympy-check"})
    assert problems == []
    assert isinstance(action, Action)
    assert action.submission.format == "text" and action.inputs == ("file",)
    assert action.skills == ("sympy-check",) and action.turns == 1 and action.task == "Tu etwas."
    with pytest.raises(AttributeError):
        action.name = "x"  # type: ignore[misc]  # unchangeable
    none, problems = check_action_text("t", GOOD.format(name="u"), tool_skills={"sympy-check"})
    assert none is None
    assert problems == [
        ActionProblem(
            line=2,
            message="Der Name „u“ passt nicht zur Datei t.md. Schreib name: t oder lege eine "
            "neue Action an.",
            field="name",
        )
    ]


# --- A5, A6: start actions -----------------------------------------------------------------------


def test_a_new_workfolder_has_seven_valid_start_actions(wf: Path) -> None:
    drafts = by_name(wf)
    assert sorted(drafts) == sorted(START_ACTIONS) and len(START_ACTIONS) == 7
    for name, draft in drafts.items():
        assert draft.action is not None, (name, draft.problems)  # type: ignore[attr-defined]
        assert draft.problems == (), (name, draft.problems)  # type: ignore[attr-defined]


def test_init_on_an_existing_workfolder_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "alt"
    init_workfolder(root)
    for path in (root / ACTIONS_DIR).iterdir():
        path.unlink()
    (root / ACTIONS_DIR).rmdir()
    init_workfolder(root)  # arr.yaml is there: no start actions again
    assert (root / ACTIONS_DIR).is_dir()
    assert list((root / ACTIONS_DIR).iterdir()) == []
    assert discover_actions(root, catalog(root)) == []


def test_install_start_actions_never_overwrites_and_follows_no_link(
    wf: Path, tmp_path: Path
) -> None:
    pruefen = wf / ACTIONS_DIR / "pruefen.md"
    pruefen.write_text("mein Text", "utf-8")
    (wf / ACTIONS_DIR / "ideen.md").unlink()
    outside = tmp_path / "draussen.md"
    outside.write_text("fremd", "utf-8")
    (wf / ACTIONS_DIR / "bewerten.md").unlink()
    (wf / ACTIONS_DIR / "bewerten.md").symlink_to(outside)
    done = install_start_actions(wf)
    assert done.created == ["ideen"]
    assert "pruefen" in done.existing and "bewerten" in done.existing
    assert pruefen.read_text("utf-8") == "mein Text"
    assert outside.read_text("utf-8") == "fremd"
    assert (wf / ACTIONS_DIR / "bewerten.md").is_symlink()
    assert install_start_actions(wf).created == []


def test_install_start_actions_refuses_a_linked_folder(tmp_path: Path) -> None:
    root = init_workfolder(tmp_path / "wf")
    target = tmp_path / "fremd"
    target.mkdir()
    for path in (root / ACTIONS_DIR).iterdir():
        path.unlink()
    (root / ACTIONS_DIR).rmdir()
    (root / ACTIONS_DIR).symlink_to(target, target_is_directory=True)
    with pytest.raises(ActionFileError, match="ist ein Link oder kein Ordner"):
        install_start_actions(root)
    assert list(target.iterdir()) == []
    with pytest.raises(ActionFileError, match="ist ein Link oder kein Ordner"):
        discover_actions(root, catalog(root))


def test_start_actions_name_only_skills_of_the_start_skills(tmp_path: Path) -> None:
    root = init_workfolder(tmp_path / "wf")
    tools = {n for n, info in catalog(root).skills.items() if not info.is_group and n != "arr"}
    for draft in discover_actions(root, catalog(root)):
        assert set(draft.skills) <= tools, draft.name


# --- A3, A4: hostile files ----------------------------------------------------------------------


def test_hostile_files_appear_as_invalid_or_are_passed_over(wf: Path, tmp_path: Path) -> None:
    folder = wf / ACTIONS_DIR
    secret = tmp_path / "geheim.md"
    secret.write_text(GOOD.format(name="link"), "utf-8")
    (folder / "link.md").symlink_to(secret)
    os.mkfifo(folder / "pipe.md")
    (folder / "ordner.md").mkdir()
    (folder / "gross.md").write_bytes(b"x" * (MAX_ACTION_BYTES + 1))
    (folder / "latin.md").write_bytes("---\nname: latin\n---\nÄ".encode("latin-1"))
    put(wf, "tief", "---\nname: tief\nx: " + "[" * 3000 + "]" * 3000 + "\n---\nA\n")
    put(wf, "anker", "---\nname: &n anker\ndescription: *n\n---\nA\n")
    for skipped in (".versteckt.md", ".DS_Store", "Anders.md", "notiz.txt", "a..b.md"):
        (folder / skipped).write_text("x", "utf-8")
    (folder / "unter").mkdir()
    (folder / "unter" / "x.md").write_text(GOOD.format(name="x"), "utf-8")
    drafts = by_name(wf)
    expect = {
        "link": "ist ein Link",
        "pipe": "keine normale Datei",
        "ordner": "ist ein Ordner",
        "gross": "zu groß",
        "latin": "keine UTF-8-Textdatei",
        "tief": "zu tief verschachtelt",
        "anker": "YAML-Anker oder Verweis",
    }
    for name, words in expect.items():
        draft = drafts[name]
        assert draft.action is None, name  # type: ignore[attr-defined]
        assert words in draft.problems[0].message, (name, draft.problems)  # type: ignore[attr-defined]
    assert not {"x", "unter", "Anders", "notiz", "versteckt"} & set(drafts)
    assert str(tmp_path) not in " ".join(
        p.message
        for d in drafts.values()
        for p in d.problems  # type: ignore[attr-defined]
    )


def test_a_deep_head_is_refused_before_it_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    """B8: 3000 nested brackets are no work for the parser; measured relative to a small
    head, and the parser is never called for the hostile one."""
    small = GOOD.format(name="t")
    deep = "---\nname: t\nx: " + "[" * 3000 + "]" * 3000 + "\n---\nA\n"
    calls: list[str] = []
    real = actions.YAML

    class Counting(real):  # type: ignore[misc, valid-type]
        def load(self, stream):  # noqa: ANN001, ANN202
            calls.append("load")
            return super().load(stream)

    monkeypatch.setattr(actions, "YAML", Counting)

    def timed(text: str) -> float:
        start = time.perf_counter()
        for _ in range(5):
            check_action_text("t", text, tool_skills={"sympy-check"})
        return time.perf_counter() - start

    small_s = timed(small)
    calls.clear()
    deep_s = timed(deep)
    assert calls == []  # never parsed
    assert deep_s < 20 * small_s + 0.05


@pytest.mark.parametrize(
    "head",
    [
        "x: &a [1]\ny: *a",
        "- &a x",
        "x: [&a 1, *a]",
        "x: {a: *b}",
        "x:\n  a1:\n    a2:\n      a3:\n        a4: 1",
    ],
)
def test_anchors_aliases_and_deep_indentation_are_refused(head: str) -> None:
    action, problems = check_action_text("t", f"---\n{head}\n---\nA\n", tool_skills=())
    assert action is None
    assert problems[0].line == 2
    assert "Anker" in problems[0].message or "zu tief verschachtelt" in problems[0].message


@pytest.mark.parametrize(
    "description",
    [
        "Ein *wichtiges* Wort & mehr",
        '"&anker im Text"',
        '"*stern* in Anführungszeichen"',
        "Summe a*b, c&d",
    ],
)
def test_ordinary_text_with_star_and_ampersand_stays_valid(description: str) -> None:
    text = GOOD.format(name="t").replace("description: Ein Test", f"description: {description}")
    action, problems = check_action_text("t", text, tool_skills={"sympy-check"})
    assert problems == [] and action is not None


def test_only_500_files_are_read(wf: Path) -> None:
    for i in range(505):
        put(wf, f"a{i:03d}", GOOD.format(name=f"a{i:03d}"))
    listed = discover_actions(wf, catalog(wf))
    assert len(listed) == 500 and listed.more == 512 - 500  # 505 plus the 7 start actions


# --- load_action ----------------------------------------------------------------------------------


def test_load_action_gives_the_action_or_a_german_error(wf: Path) -> None:
    action = load_action(wf, "pruefen", catalog(wf))
    assert action.name == "pruefen" and action.submission.format == "review"
    with pytest.raises(ArrError, match="Die Action „fehlt“ gibt es im Workfolder nicht"):
        load_action(wf, "fehlt", catalog(wf))
    put(wf, "kaputt", GOOD.format(name="kaputt").replace("turns: 1", "turns: 0"))
    with pytest.raises(ArrError, match="Die Action „kaputt“ ist ungültig. Zeile 7:"):
        load_action(wf, "kaputt", catalog(wf))
    with pytest.raises(ArrError, match="Ungültiger Name"):
        load_action(wf, "../geheim", catalog(wf))


def test_a_missing_or_broken_skill_is_a_hint_and_the_action_stays_usable(wf: Path) -> None:
    """Entscheidung 14 (B12): the check names the skill with line and sentence."""
    (wf / "skills" / "sympy-check" / "SKILL.md").write_text("kein Kopf", "utf-8")
    put(wf, "mit", GOOD.format(name="mit").replace("[sympy-check]", "[sympy-check, fehlt-x]"))
    draft = by_name(wf)["mit"]
    messages = [(p.line, p.hint, p.message) for p in draft.problems]  # type: ignore[attr-defined]
    assert [(line, hint) for line, hint, _m in messages] == [(6, True), (6, True)]
    assert "Der Skill „sympy-check“ ist ungültig" in messages[0][2]
    assert "Den Skill „fehlt-x“ gibt es im Workfolder nicht" in messages[1][2]
    action = load_action(wf, "mit", catalog(wf))
    assert action.skills == ("sympy-check", "fehlt-x")


# --- Nacharbeit W4c-03.1 ------------------------------------------------------------------------

DEEP = "[" * 2600 + "]" * 2600
TRICKS = {
    "block-text": 'description: |\n  "\n',
    "continuation": 'description: Text\n  "weiter\n',
    "block-folded": "description: >\n  'offen\n",
}


@pytest.mark.parametrize("trick", sorted(TRICKS))
@pytest.mark.parametrize("payload", ["deep", "anchor"])
def test_quotes_in_block_texts_do_not_switch_off_the_pre_scan(
    trick: str, payload: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: a lone quote in a block text or a continuation line once hid the rest of the head
    from the pre-scan; 2600 brackets reached ruamel and an anchor made a valid action."""
    rest = f"x: {DEEP}\n" if payload == "deep" else "submission: &s {{ format: text }}\nx: *s\n"
    rest = rest.replace("{{", "{").replace("}}", "}")
    head = f"name: t\n{TRICKS[trick]}{rest}"
    calls: list[str] = []
    real = actions.YAML

    class Counting(real):  # type: ignore[misc, valid-type]
        def load(self, stream):  # noqa: ANN001, ANN202
            calls.append("load")
            return super().load(stream)

    monkeypatch.setattr(actions, "YAML", Counting)
    small = GOOD.format(name="t")

    def timed(text: str) -> float:
        start = time.perf_counter()
        for _ in range(5):
            check_action_text("t", text, tool_skills={"sympy-check"})
        return time.perf_counter() - start

    small_s = timed(small)
    calls.clear()
    action, problems = check_action_text("t", f"---\n{head}---\nA\n", tool_skills=())
    assert action is None
    words = "zu tief verschachtelt" if payload == "deep" else "YAML-Anker oder Verweis"
    assert words in problems[0].message and problems[0].line == 2
    assert calls == []  # refused before it was built
    assert timed(f"---\n{head}---\nA\n") < 20 * small_s + 0.05


@pytest.mark.parametrize(
    "description",
    [
        '"Klammern [a [b]] und {c}, & und * im Text"',
        "Klammern [a] und & * ohne Anführungszeichen",
        "|\n  Block mit \" und ' und [ und &x\n  zweite Zeile",
        "Fortsetzung mit\n  \" und ' darin",
        "'*stern* &amp in einfachen'",
    ],
)
def test_flat_heads_with_special_characters_stay_valid(description: str) -> None:
    text = GOOD.format(name="t").replace("description: Ein Test", f"description: {description}")
    action, problems = check_action_text("t", text, tool_skills={"sympy-check"})
    assert problems == [] and action is not None, problems


def test_action_names_its_unusable_skills(wf: Path) -> None:
    """B3: `skills` stays the list of the file, `skills_unusable` names what a start leaves
    out."""
    (wf / "skills" / "latex-writeup" / "SKILL.md").write_text("kein Kopf", "utf-8")
    put(
        wf,
        "mit",
        GOOD.format(name="mit").replace("[sympy-check]", "[sympy-check, latex-writeup, nix]"),
    )
    action = load_action(wf, "mit", catalog(wf))
    assert action.skills == ("sympy-check", "latex-writeup", "nix")
    assert action.skills_unusable == ("latex-writeup", "nix")
    assert load_action(wf, "pruefen", catalog(wf)).skills_unusable == ()


@pytest.mark.parametrize("kind", ["link", "file"])
def test_a_new_workfolder_with_a_wrong_actions_entry_stays_empty(tmp_path: Path, kind: str) -> None:
    """B4: refused before anything is created."""
    root = tmp_path / "neu"
    root.mkdir()
    if kind == "link":
        (tmp_path / "ziel").mkdir()
        (root / ACTIONS_DIR).symlink_to(tmp_path / "ziel", target_is_directory=True)
    else:
        (root / ACTIONS_DIR).write_text("x", "utf-8")
    with pytest.raises(ArrError, match="ist ein Link oder kein Ordner"):
        init_workfolder(root)
    assert sorted(p.name for p in root.iterdir()) == [ACTIONS_DIR]
    if kind == "link":
        assert list((tmp_path / "ziel").iterdir()) == []


def test_a_file_name_in_another_case_is_neither_listed_nor_read(wf: Path) -> None:
    """B5: on a file system without case `Upper.md` would answer to `upper`; only the entry
    with exactly this name counts (on Linux the case does not arise: nothing breaks)."""
    (wf / ACTIONS_DIR / "Upper.md").write_text(GOOD.format(name="upper"), "utf-8")
    assert "upper" not in by_name(wf)
    with pytest.raises(ArrError, match="gibt es im Workfolder nicht"):
        load_action(wf, "upper", catalog(wf))
