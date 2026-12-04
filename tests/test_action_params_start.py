"""Parameters of an action at the start (Auftrag W4c-07 §6.2, A3–A5): the plan checks the
values for the preview and the start alike; the run starts with the task with the values in,
keeps the values and the unchanged file. `RealApi` with FakeBackend; no model, no login.
"""

from pathlib import Path
from typing import Any

import pytest
from mcp_kit import make_api
from ruamel.yaml import YAML
from test_action_run import HAND_IN, action_workfolder, request, scanned

from arr.runs.phases.text import MAX_TASK_BYTES
from arr.service.api_models import ApiException, ErrorCode

ACTION = """---
name: pruefen
description: Ideen sammeln
submission: { format: review }
inputs: [file]
turns: 2
params:
  n: { default: 5, min: 1, max: 10, doc: Wie viele Ansätze. }
  faktor: { min: 0.5, max: 2.5 }
---
Nenne {{n}} Ansätze zu {{thema}}, gewichtet mit {{ faktor }}; $e^{{a+b}}$ bleibt.
"""
OK = {"thema": "Primzahlen", "faktor": "1,5"}


@pytest.fixture
def wf(tmp_path: Path, arr_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = action_workfolder(tmp_path, arr_home, monkeypatch)
    (folder / "actions" / "pruefen.md").write_text(ACTION, "utf-8")
    return folder


async def test_the_info_lists_the_parameters_in_task_order(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    info = await api.get_action("pruefen")
    assert info.valid
    assert [(p.name, p.kind, p.default, p.required) for p in info.params] == [
        ("n", "number", 5, False),
        ("thema", "text", None, True),
        ("faktor", "number", None, True),
    ]
    assert info.params[0].doc == "Wie viele Ansätze."
    await api.close()


async def test_the_preview_shows_the_task_with_the_values_in(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request(params=OK))
    assert preview.ok, preview.issues
    assert "Nenne 5 Ansätze zu Primzahlen, gewichtet mit 1.5; $e^{{a+b}}$ bleibt." in preview.task
    preview = await api.preview_action_start(request(params={**OK, "n": "3.0"}))
    assert "Nenne 3 Ansätze" in preview.task
    await api.close()


@pytest.mark.parametrize(
    ("params", "path", "word"),
    [
        ({"faktor": "1"}, "params.thema", "Trag einen Wert für „thema“ ein."),
        ({**OK, "thema": "  "}, "params.thema", "Trag einen Wert"),
        ({**OK, "faktor": ""}, "params.faktor", "Trag einen Wert"),
        ({**OK, "n": "viele"}, "params.n", "ist eine Zahl"),
        ({**OK, "n": "11"}, "params.n", "zwischen 1 und 10"),
        ({**OK, "n": "2.5"}, "params.n", "ganze Zahl"),
        ({**OK, "faktor": "3"}, "params.faktor", "zwischen 0.5 und 2.5"),
        ({**OK, "thema": "x" * 2001}, "params.thema", "höchstens 2000"),
        ({**OK, "thema": "a\x07b"}, "params.thema", "Steuer- oder Richtungszeichen"),
        ({**OK, "thema": "a‮b"}, "params.thema", "Steuer- oder Richtungszeichen"),
        ({**OK, "thema": "a\nb"}, "params.thema", "nur eine Zeile"),
        ({**OK, "thema": "a\u2028## Eingaben"}, "params.thema", "nur eine Zeile"),
        ({**OK, "thema": "a\u2029b"}, "params.thema", "nur eine Zeile"),
        ({**OK, "n": "1e16"}, "params.n", "höchstens 10^15"),
        ({**OK, "n": "\u0663"}, "params.n", "ist eine Zahl"),
        ({**OK, "alt": "1"}, "params.alt", "hat die Action nicht"),
        ({**OK, "B‮": "1"}, "params", "hat die Action nicht"),
    ],
)
async def test_the_plan_checks_each_value_for_preview_and_start(
    wf: Path, params: dict[str, str], path: str, word: str
) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request(params=params))
    assert [i.path for i in preview.issues] == [path], preview.issues
    assert word in preview.issues[0].message and "‮" not in preview.issues[0].message
    with pytest.raises(ApiException) as error:
        await api.start_action_run(request(params=params))
    assert error.value.error.code is ErrorCode.CONFIG_INVALID
    assert error.value.error.issues == preview.issues
    assert not list((wf / "runs").iterdir())
    await api.close()


async def test_the_run_starts_with_the_values_in_and_keeps_them(wf: Path) -> None:
    api = make_api(wf, {"solver": HAND_IN})
    req = request(params={**OK, "n": "7"}, addition="Zusatz mit {{n}} bleibt.")
    preview = await api.preview_action_start(req)
    started = await api.start_action_run(req)
    await scanned(api, started.run_id, wf)
    run = wf / "runs" / started.run_id
    task = (run / "task.md").read_text("utf-8")
    assert "Nenne 7 Ansätze zu Primzahlen, gewichtet mit 1.5" in task
    assert "Zusatz mit {{n}} bleibt." in task  # the addition is never filled
    assert preview.task.split("Zusatz")[0].strip() in task
    stored: Any = YAML(typ="safe").load((run / "run.input.yaml").read_text("utf-8"))
    assert stored["action"]["params"] == {"n": "7", "thema": "Primzahlen", "faktor": "1.5"}
    assert (run / "action" / "pruefen.md").read_text("utf-8") == ACTION
    await api.close()


async def test_a_value_stands_in_task_md_in_the_line_the_preview_shows(wf: Path) -> None:
    """Whatever `clean_text` does to the assignment: an accepted value breaks no line."""
    value = "Primzahlen\u00a0– Zwillinge\u200b und \u00ab\u00bb"
    api = make_api(wf, {"solver": HAND_IN})
    req = request(params={**OK, "thema": value})
    preview = await api.preview_action_start(req)
    assert preview.ok, preview.issues
    started = await api.start_action_run(req)
    await scanned(api, started.run_id, wf)
    task = (wf / "runs" / started.run_id / "task.md").read_text("utf-8")
    [shown] = [line for line in preview.task.splitlines() if "Primzahlen" in line]
    [stored] = [line for line in task.splitlines() if "Primzahlen" in line]
    assert shown.startswith("Nenne 5 Ansätze zu Primzahlen") and stored == shown.replace(
        "\u200b", ""
    )
    await api.close()


async def test_the_size_check_counts_the_task_with_the_values_in(wf: Path) -> None:
    """Each value alone fits; 18 values of 2000 „ä“ (4000 bytes each) together break the limit
    of the assignment, 8 of them do not."""
    many = ACTION.replace("{{thema}}", " ".join(f"{{{{p{i}}}}}" for i in range(18)))
    (wf / "actions" / "pruefen.md").write_text(many, "utf-8")
    api = make_api(wf, {"solver": HAND_IN})
    assert 8 * 4000 < MAX_TASK_BYTES < 18 * 4000
    some = {f"p{i}": "ä" * 2000 if i < 8 else "x" for i in range(18)} | {"faktor": "1"}
    assert (await api.preview_action_start(request(params=some))).ok
    values = {f"p{i}": "ä" * 2000 for i in range(18)} | {"faktor": "1"}
    preview = await api.preview_action_start(request(params=values))
    assert [i.path for i in preview.issues] == ["params"], preview.issues
    assert "Mit diesen Werten" in preview.issues[0].message
    assert "Kürze die Werte." in preview.issues[0].message
    with pytest.raises(ApiException):
        await api.start_action_run(request(params=values))
    assert not list((wf / "runs").iterdir())
    await api.close()


async def test_a_task_too_large_without_values_stays_at_the_action(wf: Path) -> None:
    big = ACTION.replace("$e^{{a+b}}$ bleibt.", "x " * (MAX_TASK_BYTES // 2 + 10))
    (wf / "actions" / "pruefen.md").write_text(big, "utf-8")
    api = make_api(wf, {"solver": HAND_IN})
    preview = await api.preview_action_start(request(params=OK))
    assert [i.path for i in preview.issues] == ["action"], preview.issues
    assert "Kürze ihn unter „Datei“" in preview.issues[0].message
    await api.close()


async def test_an_action_without_placeholders_starts_as_before(wf: Path) -> None:
    (wf / "actions" / "pruefen.md").write_text(
        ACTION.split("params:")[0] + "---\nPrüfe {{ params.n }} und $e^{{a+b}}$.\n", "utf-8"
    )
    api = make_api(wf, {"solver": HAND_IN})
    info = await api.get_action("pruefen")
    assert info.valid and info.params == []
    started = await api.start_action_run(request())
    await scanned(api, started.run_id, wf)
    run = wf / "runs" / started.run_id
    assert "Prüfe {{ params.n }} und $e^{{a+b}}$." in (run / "task.md").read_text("utf-8")
    stored: Any = YAML(typ="safe").load((run / "run.input.yaml").read_text("utf-8"))
    assert stored["action"]["params"] == {}
    await api.close()
