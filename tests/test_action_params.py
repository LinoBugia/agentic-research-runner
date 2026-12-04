"""Parameters of an action in the core (Auftrag W4c-07 §6.1, A1, A2): placeholders in the
task, `params:` in the head, the check of a value and putting the values in. No service.
"""

import pytest

from arr.actions import (
    MAX_PARAMS,
    ActionParam,
    SkillSets,
    check_param_value,
    fill_params,
    read_action_text,
)


def file(task: str, params: str = "") -> str:
    head = "name: ideen\ndescription: Ideen\nsubmission: { format: list }\n" + params
    return f"---\n{head}---\n{task}\n"


def draft(task: str, params: str = ""):  # type: ignore[no-untyped-def]
    return read_action_text("ideen", file(task, params), SkillSets())


def errors(d) -> list[tuple[int | None, str]]:  # type: ignore[no-untyped-def]
    return [(p.line, p.message) for p in d.problems if not p.hint]


def hints(d) -> list[tuple[int | None, str]]:  # type: ignore[no-untyped-def]
    return [(p.line, p.message) for p in d.problems if p.hint]


# --- A1: placeholders and the head ---------------------------------------------------------------


def test_every_name_in_the_task_is_a_parameter_in_task_order() -> None:
    d = draft("Nenne {{ n }} Ansätze zu {{thema}}.\nDann noch {{n}} und {{art_2}}.")
    assert d.action is not None and errors(d) == []
    assert [p.name for p in d.action.params] == ["n", "thema", "art_2"]
    assert all(p.required and not p.number for p in d.action.params)


def test_other_double_braces_stay_text_without_a_problem() -> None:
    d = draft(r"Zeige $e^{{a+b}}$ und \frac{{1}}{{2}} sowie {{ }} und {{x y}}.")
    assert d.action is not None and d.action.params == () and d.problems == ()


def test_the_flow_spelling_and_an_almost_name_get_a_hint_at_their_line() -> None:
    d = draft("Erste Zeile.\nNenne {{ params.n }} Ideen.\n{{N}} und {{anzahl-ideen}}.")
    assert d.action is not None and d.action.params == ()  # hints only
    found = hints(d)
    assert found[0][0] == 7 and "In einer Action schreibst du {{n}}" in found[0][1]
    assert [line for line, _ in found[1:]] == [8, 8]
    assert "{{n}}" in found[1][1] and "{{anzahl_ideen}}" in found[2][1]


def test_params_in_the_head_give_kind_default_bounds_and_doc() -> None:
    head = (
        "params:\n"
        "  n: { default: 5, min: 1, max: 10, doc: '  Wie viele\n    Ansätze. ' }\n"
        "  thema: { default: Primzahlen }\n"
        "  faktor: { min: 0.5 }\n"
    )
    d = draft("{{thema}}: {{n}} mal {{faktor}}.", head)
    assert d.action is not None and errors(d) == []
    thema, n, faktor = d.action.params
    assert n == ActionParam("n", True, 5, 1, 10, "Wie viele Ansätze.")
    assert n.whole and not n.required
    assert thema == ActionParam("thema", False, "Primzahlen")
    assert faktor.number and faktor.required and not faktor.whole


@pytest.mark.parametrize(
    ("params", "word"),
    [
        ("params: [n]\n", "Zuordnung"),
        ("params:\n  n: 5\n", "Zuordnung"),
        ("params:\n  N: {}\n", "Ungültiger Parametername"),
        ("params:\n  n: { standard: 5 }\n", "Erlaubt sind default, min, max und doc."),
        ("params:\n  n: { defualt: 5 }\n", "Meintest du „default“?"),
        ("params:\n  n: { default: true }\n", "kein Wahrheitswert"),
        ("params:\n  n: { default: [1] }\n", "keine Liste"),
        ("params:\n  n: { min: eins }\n", "„min“ von „n“ muss eine Zahl sein"),
        ("params:\n  n: { min: 5, max: 1 }\n", "größer als max"),
        ("params:\n  n: { default: 11, min: 1, max: 10 }\n", "nicht zwischen min und max"),
        ("params:\n  n: { default: 0, min: 1 }\n", "nicht zwischen min und max"),
        ("params:\n  n: { default: fünf, max: 10 }\n", "Standard eine Zahl"),
        ("params:\n  n: { doc: " + "x" * 301 + " }\n", "höchstens 300 Zeichen"),
    ],
)
def test_each_rule_of_the_head_is_a_problem_at_its_line(params: str, word: str) -> None:
    d = draft("Nenne {{n}} Ansätze.", params)
    assert d.action is None, params
    [(line, message)] = errors(d)
    assert word in message and line is not None and 5 <= line <= 7, (line, message)


def test_a_head_entry_missing_in_the_task_is_a_hint() -> None:
    d = draft("Nenne fünf Ansätze.", "params:\n  n: { default: 5 }\n")
    assert d.action is not None and d.action.params == ()
    [(line, message)] = hints(d)
    assert line == 6 and "kommt im Auftrag nicht vor" in message


def test_at_most_twenty_parameters() -> None:
    names = " ".join(f"{{{{p{i}}}}}" for i in range(MAX_PARAMS + 1))
    d = draft("Erste Zeile.\n" + names)
    assert d.action is None
    [(line, message)] = errors(d)
    assert line == 7 and "höchstens 20 Parameter" in message and "{{p20}}" in message
    ok = draft(" ".join(f"{{{{p{i}}}}}" for i in range(MAX_PARAMS)))
    assert ok.action is not None and len(ok.action.params) == MAX_PARAMS


def test_an_action_without_placeholders_is_as_before() -> None:
    d = draft("Prüfe den Beweis.")
    assert d.action is not None and d.action.params == () and d.problems == ()


# --- the value of a parameter -----------------------------------------------------------------

N = ActionParam("n", True, 5, 1, 10)
F = ActionParam("f", True, None, 0.5, None)
T = ActionParam("thema")


@pytest.mark.parametrize(
    ("param", "raw", "value", "word"),
    [
        (N, "", "5", None),
        (N, " 3 ", "3", None),
        (N, "3.0", "3", None),
        (N, "3,5", None, "ganze Zahl"),
        (N, "drei", None, "ist eine Zahl"),
        (N, "11", None, "zwischen 1 und 10"),
        (N, "0", None, "zwischen 1 und 10"),
        (N, "nan", None, "ist eine Zahl"),
        (N, "1_0", None, "ist eine Zahl"),
        (F, "", None, "Trag einen Wert für „f“ ein."),
        (F, "2,5", "2.5", None),
        (F, "0.25", None, "mindestens 0.5"),
        (F, "1e400", None, "ist eine Zahl"),
        (T, "Primzahlen", "Primzahlen", None),
        (T, "  ", None, "Trag einen Wert"),
        (T, "a\nb", None, "nur eine Zeile"),
        (T, "x" * 2001, None, "höchstens 2000"),
        (T, "a\x07b", None, "Steuer- oder Richtungszeichen"),
        (T, "a\tb", None, "Steuer- oder Richtungszeichen"),
        (T, "a‮b", None, "Steuer- oder Richtungszeichen"),
    ],
)
def test_a_value_is_checked_as_the_mask_sends_it(
    param: ActionParam, raw: str, value: str | None, word: str | None
) -> None:
    got, problem = check_param_value(param, raw)
    assert got == value
    assert (problem is None) == (word is None) and (word is None or word in str(problem)), problem


# --- A2: putting the values in ---------------------------------------------------------------


def test_values_go_in_in_one_pass_and_only_for_names() -> None:
    task = "Nenne {{ n }} Ansätze zu {{thema}}; $e^{{a+b}}$ und {{ params.n }} bleiben."
    out = fill_params(task, {"n": "{{thema}}", "thema": "Primzahlen {{n}}"})
    assert out == (
        "Nenne {{thema}} Ansätze zu Primzahlen {{n}}; $e^{{a+b}}$ und {{ params.n }} bleiben."
    )
    assert fill_params("{{unbekannt}}", {"n": "3"}) == "{{unbekannt}}"
