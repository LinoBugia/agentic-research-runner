import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ["ARR_NOTIFY"] = "off"  # no test shows a real notification, child processes inherit it

MACOS_ONLY = "nur macOS"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """The marker `macos` skips by itself on every other system (W4-01.3, User 11.11.).

    `sys.platform` is read here, at collection time, so one place decides for every test.
    """
    if sys.platform == "darwin":
        return
    for item in items:
        if item.get_closest_marker("macos") is not None:
            item.add_marker(pytest.mark.skip(reason=MACOS_ONLY))


@pytest.fixture
def arr_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ARR_HOME at a temporary directory for the duration of a test."""
    home = tmp_path / "arr-home"
    monkeypatch.setenv("ARR_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def no_real_arr_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test writes to the real `~/.arr`: `arr_home` or a test's own `ARR_HOME` wins.

    Building the options of an agent writes the `git` stub to `app_dir()` (W3-06.4).
    """
    monkeypatch.setenv("ARR_HOME", str(tmp_path / "arr-home-default"))


@pytest.fixture(autouse=True)
def venv_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ARR_VENV_ROOT at a temporary directory (not created) for every test.

    Run venvs and base venvs live below this root (`arr.venvs`); no test may touch
    `/Users/Shared` or `/var/tmp`.
    """
    root = tmp_path / "venv-root"
    monkeypatch.setenv("ARR_VENV_ROOT", str(root))
    return root


@pytest.fixture
def restore_root_logger() -> Iterator[logging.Logger]:
    """Give a test the root logger and restore its handlers and level afterwards.

    Use it in every test that calls `arr.log.setup_logging()`; otherwise the root logger
    keeps a handler on a closed capture stream and later log calls fail.
    """
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield root
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture(autouse=True)
def no_real_gatekeeper(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """No test without the marker `live` calls the real supervising agent (W4-04): a run with
    `decider: gatekeeper…` gets a model that refuses, and the test fails afterwards."""
    if request.node.get_closest_marker("live") is not None:
        yield
        return
    asked: list[str] = []

    def refuse(*_args: object) -> object:
        class Refusing:
            model = "refused"

            async def ask(self, system: str, prompt: str) -> object:
                asked.append(prompt)
                raise RuntimeError("Der echte Aufsichts-Agent ist in Tests gesperrt.")

        return Refusing()

    monkeypatch.setattr("arr.runs.manager.default_gatekeeper_model", refuse)
    yield
    assert not asked, "Der echte Aufsichts-Agent wurde ohne live-Marker gerufen."


@pytest.fixture(autouse=True)
def no_real_program_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts Finder or VS Code: the starter of `real_api/projects.py` fails the test.

    `test_api_projects_real.py` checks the real starter with `subprocess.run` replaced."""

    def refuse(argv: object) -> None:
        raise AssertionError(f"a test tried to start a program: {argv}")

    monkeypatch.setattr("arr.service.real_api.projects._start", refuse)
