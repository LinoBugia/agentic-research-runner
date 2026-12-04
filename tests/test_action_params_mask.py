"""Parameters in the mask „Action starten“ and the overview (Auftrag W4c-07 §6.3, §6.4; A6,
A7, A9): one field per parameter with the standard filled in, the rules of the mask from
W4c-05 (checks after K7, any real change makes the preview stale, a change with the same value
is none, only the shown preview starts), text from the file only escaped, the start action
`ideen` with `n`. `MockApi`; no model, no login.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mcp_kit import until
from test_gui import gui_user
from test_gui_action_start_more import elements
from test_gui_action_start_rework import launch_buttons, mask_page
from test_gui_actions import _walk, one, page_html, see, values

from arr.actions import SkillSets, install_start_actions, read_action_text, start_action_text
from arr.service.api_models import ActionStartPreview, FieldIssue
from arr.service.mock_api import MockApi

HOSTILE_DOC = "<script>alert(1)</script> a\"b'c\nzwei\u202eevil"
_DOC = HOSTILE_DOC.replace("'", "''").replace("\n", " ")
HOSTILE_ACTION = (
    "---\nname: boese\ndescription: Text aus einer Datei\nsubmission: { format: text }\n"
    "inputs: []\nparams:\n"
    f"  x: {{ default: '<b>fett</b> \"q\"', doc: '{_DOC}' }}\n"
    "---\nSchreib über {{x}} und {{y}}.\n"
)


@pytest.fixture
def api() -> MockApi:
    return MockApi()


def field_value(user: Any, key: str) -> Any:
    return values(user).get(f"in-{key.replace('.', '-')}")


# --- A6: fields, standards, the rules of the mask ----------------------------------------------


async def test_the_mask_shows_one_field_per_parameter_with_its_standard(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/ideen?start=1")
        html = await see(user, 'data-mark="params"')
        assert field_value(user, "params.n") == "5"
        assert "Wie viele Ansätze der Agent vorschlägt." in html
        one(user, "action-start-go").click()
        html = await see(user, "Das wird gestartet")
        preview = html[html.index('data-mark="preview"') : html.index("<h4>Zusatz zum Auftrag")]
        assert "Schlage 5 verschiedene Ansätze" in preview and "{{n}}" not in preview
        await user.open("/actions/pruefen?start=1")
        html = await see(user, "✓ Bereit.")
        assert 'data-mark="params"' not in html  # no parameters: no block


async def test_a_required_field_without_value_stops_the_start_at_the_field(
    api: MockApi,
) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/beweis-schreiben?start=1")
        html = await see(user, "Trag einen Wert für „schwerpunkt“ ein.")
        assert "Pflichtfeld" in html and 'aria-required="true"' in html
        field = user.find(marker="field-params.schwerpunkt")
        field.trigger("input", "die Induktion")
        field.trigger("change", "die Induktion")
        await see(user, "✓ Bereit.")
        one(user, "action-start-go").click()
        html = await see(user, "Das wird gestartet")
        assert "Lege den Schwerpunkt auf die Induktion." in html


async def test_a_wrong_value_stands_at_its_field_after_leaving_never_while_typing(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/ideen?start=1")
        await see(user, "✓ Bereit.")
        real = api.preview_action_start
        calls: list[Any] = []

        async def counting(req: Any) -> Any:
            calls.append(req)
            return await real(req)

        monkeypatch.setattr(api, "preview_action_start", counting)
        field = user.find(marker="field-params.n")
        field.trigger("input", "11")
        for _ in range(5):
            await asyncio.sleep(0)
        assert calls == []
        field.trigger("change", "11")
        html = await see(user, "„n“ muss zwischen 1 und 10 liegen.")
        assert "Start gesperrt" in html and calls[-1].params == {"n": "11"}


async def test_a_value_changed_after_the_preview_starts_nothing(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    async def counting(req: Any) -> Any:
        calls.append(req)
        raise AssertionError("no start")

    monkeypatch.setattr(api, "start_action_run", counting)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-param-a", "ideen")
        with user.client:
            await mask.start()
        await see(user, "Das wird gestartet")
        [old] = launch_buttons(user)
        user.find(marker="field-params.n").trigger("input", "7")
        await until(lambda: "Das wird gestartet" not in page_html(user))
        with user.client:
            assert await mask.launch() is None
        with user.client:
            await mask.start()
        mask.texts["params.n"] = "8"  # changed without an event: the request differs
        with user.client:
            assert await mask.launch() is None
        assert calls == [] and old.is_deleted


async def test_a_change_with_the_same_value_keeps_the_preview_and_starts_once(
    api: MockApi,
) -> None:
    before = set(api.state.runs)
    async with gui_user(api) as user:
        mask = await mask_page(api, user, "/maske-param-b", "ideen")
        field = user.find(marker="field-params.n")
        field.trigger("input", "3")
        with user.client:
            await mask.start()
        field.trigger("change", "3")
        await see(user, "Das wird gestartet")
        assert "Schlage 3 verschiedene Ansätze" in page_html(user)
        assert mask.preview_request is not None and mask.preview_request.params == {"n": "3"}
        with user.client:
            run_id = await mask.launch()
            assert await mask.launch() is None
        assert run_id is not None and set(api.state.runs) - before == {run_id}


async def test_the_summary_names_a_value_off_its_standard(api: MockApi) -> None:
    async with gui_user(api) as user:
        await user.open("/actions/ideen?start=1")
        await see(user, "✓ Keine Abweichungen")
        field = user.find(marker="field-params.n")
        field.trigger("input", "7")
        field.trigger("change", "7")
        html = await see(user, "n = 7")
        assert "1 Abweichung von deinen Standards" in html and "● geändert (Standard 5)" in html


# --- A7: text from the file only escaped -------------------------------------------------------


async def test_text_of_the_file_reaches_mask_and_overview_only_escaped(api: MockApi) -> None:
    api.state.action_texts["boese"] = HOSTILE_ACTION
    async with gui_user(api) as user:
        await user.open("/actions/boese")
        html = await see(user, 'data-mark="action-params"')
        await user.open("/actions/boese?start=1")
        html += await see(user, 'data-mark="params"')
        assert field_value(user, "params.x") == '<b>fett</b> "q"'  # a value, not markup
        text = "\n".join(x for x in html.split("\n") if not x.startswith("value="))
        assert "<script" not in text and "<b>fett" not in text and "\u202e" not in html
        assert "&lt;script&gt;" in html and "&lt;b&gt;fett&lt;/b&gt;" in html
        for node in elements(user):
            assert not any(k.startswith("on") for k in node.props), node.props
            for key, value in node.props.items():
                if key != "innerHTML":
                    assert "\u202e" not in str(value) and "<script" not in str(value), key


async def test_a_problem_of_all_values_stands_at_the_block_and_in_the_list(
    api: MockApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size check of the service names the values at `params` (no single field)."""
    message = "Mit diesen Werten wird der Auftrag größer als 64 KB. Kürze die Werte."

    async def too_large(req: Any) -> ActionStartPreview:
        return ActionStartPreview(issues=[FieldIssue(path="params", message=message)])

    monkeypatch.setattr(api, "preview_action_start", too_large)
    async with gui_user(api) as user:
        await user.open("/actions/ideen?start=1")
        html = await see(user, message)
        with user.client:
            [block] = [n for n in elements(user) if n.props.get("data-mark") == "params"]
            [slot] = [n for n in _walk(block) if n.props.get("id") == "err-params"]
            assert getattr(slot, "content", "") == message
        checks = html[html.index("Start gesperrt") :]
        assert "Start gesperrt" in checks and message in checks


ALM = "\u061c"  # Arabic Letter Mark: a direction mark the reader knows


async def test_the_arabic_letter_mark_never_reaches_overview_or_mask(api: MockApi) -> None:
    api.state.action_texts["marke"] = HOSTILE_ACTION.replace("boese", "marke").replace(
        _DOC, f"vor{ALM}nach"
    )
    api.state.action_texts["standard"] = HOSTILE_ACTION.replace("boese", "standard").replace(
        "'<b>fett</b> \"q\"'", f'"a{ALM}b"'
    )
    async with gui_user(api) as user:
        await user.open("/actions/marke")
        html = await see(user, 'data-mark="action-params"')
        assert "vor�nach" in html
        await user.open("/actions/marke?start=1")
        html += await see(user, 'data-mark="params"')
        await user.open("/actions/standard")
        html += await see(user, "Steuer- oder Richtungszeichen")  # refused at its line
        assert ALM not in html
        for node in elements(user):
            assert all(ALM not in str(value) for value in node.props.values()), node.props


# --- A9: the start action `ideen` --------------------------------------------------------------


def test_the_start_action_ideen_has_the_parameter_n() -> None:
    text = start_action_text("ideen")
    draft = read_action_text("ideen", text, SkillSets())
    assert draft.action is not None and draft.problems == ()
    [n] = draft.action.params
    assert (n.name, n.default, n.min, n.max, n.number) == ("n", 5, 1, 10, True)
    assert n.doc and "{{n}}" in draft.task
    assert not any(ch.isdigit() for ch in draft.description) and "Fünf" not in draft.description


def test_installing_the_start_actions_never_overwrites(tmp_path: Path) -> None:
    folder = tmp_path / "wf"
    (folder / "actions").mkdir(parents=True)
    own = "---\nname: ideen\n---\nmeine eigene Fassung\n"
    (folder / "actions" / "ideen.md").write_text(own, "utf-8")
    done = install_start_actions(folder)
    assert "ideen" not in done.created
    assert (folder / "actions" / "ideen.md").read_text("utf-8") == own


def test_overview_lists_parameters_or_none() -> None:
    from arr.service.gui.pages.actions import params_html
    from arr.service.mock_actions import _info

    api = MockApi()
    with_n = _info(api, "ideen", api.state.action_texts["ideen"])
    assert "{{n}}" in params_html(with_n) and "Standard 5" in params_html(with_n)
    without = _info(api, "pruefen", api.state.action_texts["pruefen"])
    assert params_html(without) == "keine"
