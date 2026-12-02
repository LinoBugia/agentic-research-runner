"""Secret scan over a run folder (W2-05 A4): planted values and patterns are found and named by
file, line and kind, never by value; a clean folder is clean. W2-05.1 M2: profile values are
found in every regular file (`tmp/home/`, `tmp/cache/`, `.venv/`, binary and UTF-16 files),
patterns only in text files outside `.venv/`. W2-05.2 N1: only regular files are opened, a
FIFO in an agent's work folder does not block the scan."""

import json
import os
import sys
import time
from pathlib import Path

import pytest

from arr.models import AuthKind, AuthProfile
from arr.runs import secret_scan as scan_module
from arr.runs.orchestrator import OrchestratorLog
from arr.runs.secret_scan import (
    SCAN_KIND,
    Finding,
    ScanReport,
    format_report,
    profile_secrets,
    record_scan,
    scan_run_dir,
)

VALUE = "PLANTED-VALUE-9f8e7d6c5b4a"
ANTHROPIC = "sk-ant-api03-PLANTEDPLANTEDPLANTED"
GITHUB = "ghp_" + "A" * 36


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run_dir(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    _write(run / "meta.json", '{"status": "done"}\n')
    _write(run / "agents/a/transcript.jsonl", '{"kind": "text", "data": {"text": "ok"}}\n')
    return run


def test_finds_planted_values_and_patterns_without_naming_them(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    _write(run / "agents/a/raw.jsonl", f'{{"a": 1}}\n{{"token": "{VALUE}"}}\n')
    _write(run / "orchestrator.jsonl", f'{{"kind": "x", "data": {{"m": "{ANTHROPIC}"}}}}\n')
    _write(run / "base/notes.md", f"# Notizen\n\nexport GITHUB_TOKEN={GITHUB}\n")
    _write(run / "agents/a/work/run.sh", "curl -u bob:hunter2 https://user:pw@example.org/\n")
    _write(run / ".venv/lib/site.py", f"KEY = '{ANTHROPIC}'\n")  # installed software: no patterns
    _write(run / "tmp/cache/pip/x.txt", VALUE + "\n")  # cache: values are searched (M2)
    _write(run / "tmp/work.txt", "harmlos\n")
    (run / "groupchats").mkdir()
    (run / "groupchats/room.sqlite").write_bytes(b"SQLite format 3\0" + VALUE.encode())  # binary

    report = scan_run_dir(run, {"Profil „max“": VALUE, "kurz": "ab"})
    assert report.secrets == 1, "a short secret is not searched for"
    found = {(f.file, f.line, f.kind) for f in report.findings}
    assert found == {
        ("agents/a/raw.jsonl", 2, "Wert von Profil „max“"),
        ("tmp/cache/pip/x.txt", 1, "Wert von Profil „max“"),
        ("groupchats/room.sqlite", 1, "Wert von Profil „max“"),
        ("orchestrator.jsonl", 1, "anthropic_key"),
        ("orchestrator.jsonl", 1, "openai_key"),  # the generic `sk-` pattern matches as well
        ("base/notes.md", 3, "github_token"),
        ("base/notes.md", 3, "env_assignment"),
        ("agents/a/work/run.sh", 1, "url_credentials"),
    }
    assert not report.clean and report.skipped == []
    assert report.files == 10, "every regular file is read"
    text = format_report(report) + json.dumps(report.to_data())
    for secret in (VALUE, ANTHROPIC, GITHUB, "hunter2", "user:pw"):
        assert secret not in text
    assert "agents/a/raw.jsonl:2 – Wert von Profil „max“" in text
    assert "8 Funde" in text


def test_w2_05_1_values_are_found_in_every_file_and_patterns_only_in_text_outside_the_venv(
    tmp_path: Path,
) -> None:
    run = _run_dir(tmp_path)
    _write(run / "tmp/home/prover/.bash_history", f"echo {VALUE} > ~/x\n")  # Codex HOME
    _write(run / "tmp/cache/pip/log.txt", f"downloaded {VALUE}\n")
    _write(run / ".venv/lib/python3.12/site-packages/leak.txt", f"x\n{VALUE}\n")  # overlay
    (run / "groupchats").mkdir()
    (run / "groupchats/room.sqlite").write_bytes(b"SQLite format 3\0" * 5 + b"\n" + VALUE.encode())
    (run / "agents/a/work").mkdir()
    (run / "agents/a/work/notes-utf16.txt").write_text(f"Hinweis\n{VALUE}\n", encoding="utf-16")
    chunk = scan_module._CHUNK
    (run / "agents/a/work/big.bin").write_bytes(b"\0" * (chunk - 5) + VALUE.encode() + b"\n")
    _write(run / ".venv/lib/site.py", f"KEY = '{ANTHROPIC}'\n")  # a pattern in the venv: no
    _write(run / "tmp/home/prover/.zshrc", f"export GITHUB_TOKEN={GITHUB}\n")  # outside: yes

    report = scan_run_dir(run, {"Profil „max“": VALUE})
    found = {(f.file, f.line, f.kind) for f in report.findings}
    value = "Wert von Profil „max“"
    assert found == {
        ("tmp/home/prover/.bash_history", 1, value),
        ("tmp/cache/pip/log.txt", 1, value),
        (".venv/lib/python3.12/site-packages/leak.txt", 2, value),
        ("groupchats/room.sqlite", 2, value),
        ("agents/a/work/notes-utf16.txt", 2, value),
        ("agents/a/work/big.bin", 1, value),  # across the chunk boundary
        ("tmp/home/prover/.zshrc", 1, "github_token"),
        ("tmp/home/prover/.zshrc", 1, "env_assignment"),
    }
    assert report.files == 10 and report.skipped == []
    assert VALUE not in format_report(report) + json.dumps(report.to_data())


def test_clean_folder_is_clean_and_symlinks_are_not_followed(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text(ANTHROPIC + "\n", encoding="utf-8")
    (run / "agents/a/link.txt").symlink_to(outside)
    (run / "agents/a/dir-link").symlink_to(tmp_path, target_is_directory=True)
    report = scan_run_dir(run, {"Profil „max“": ANTHROPIC})
    assert report.clean and report.files == 2 and report.secrets == 1
    assert format_report(report).startswith("Secret-Scan: sauber (2 Dateien geprüft")


def test_record_scan_writes_the_entry_without_values(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    report = ScanReport(files=3, secrets=1, findings=[Finding("agents/a/raw.jsonl", 2, "x")])
    record_scan(run, report)
    [entry] = [e for e in OrchestratorLog(run).entries() if e["kind"] == SCAN_KIND]
    assert entry["data"] == {
        "clean": False,
        "files": 3,
        "secrets": 1,
        "findings": [{"file": "agents/a/raw.jsonl", "line": 2, "kind": "x"}],
        "skipped": [],
    }


def test_profile_secrets_come_from_keychain_and_codex_login_in_memory(tmp_path: Path) -> None:
    login = tmp_path / "login"
    login.mkdir()
    (login / "auth.json").write_text(
        json.dumps(
            {
                "OPENAI_API_KEY": None,
                "tokens": {
                    "id_token": "id." + "x" * 40,
                    "access_token": "acc." + "y" * 40,
                    "refresh_token": "ref." + "z" * 40,
                    "account_id": "acct-short",
                },
                "last_refresh": "2026-10-29T08:11:00.000000Z",
            }
        )
    )
    profiles = [
        AuthProfile(name="max", kind=AuthKind.CLAUDE_OAUTH),
        AuthProfile(name="api", kind=AuthKind.CLAUDE_API_KEY),
        AuthProfile(name="gpt", kind=AuthKind.CODEX_CHATGPT, login_dir=str(login)),
    ]
    reader = lambda service, account: {"max": "oauth-token-123456"}.get(account)  # noqa: E731
    secrets = profile_secrets(profiles, reader)
    assert secrets == {
        "Profil „max“": "oauth-token-123456",
        "Profil „gpt“, Login-Token 1": "id." + "x" * 40,
        "Profil „gpt“, Login-Token 2": "acc." + "y" * 40,
        "Profil „gpt“, Login-Token 3": "ref." + "z" * 40,
    }, "no value for a profile without secret; dates and short ids are not tokens"


def test_keychain_errors_do_not_stop_the_scan() -> None:
    def broken(service: str, account: str) -> str | None:
        raise RuntimeError("no keyring")

    assert profile_secrets([AuthProfile(name="max", kind=AuthKind.CLAUDE_OAUTH)], broken) == {}


@pytest.mark.skipif(sys.platform == "win32", reason="os.mkfifo")
def test_w2_05_2_a_fifo_in_the_work_folder_does_not_block_the_scan(tmp_path: Path) -> None:
    """`open()` on a FIFO without a writer blocks forever; an agent can create one with
    `mkfifo`. The scan skips everything that is not a regular file and still finds the value in
    the file next to it."""
    run = _run_dir(tmp_path)
    work = run / "agents/a/work"
    work.mkdir()
    os.mkfifo(work / "pipe")
    _write(work / "notes.txt", f"x\n{VALUE}\n")
    started = time.monotonic()
    report = scan_run_dir(run, {"Profil „max“": VALUE})
    assert time.monotonic() - started < 2
    assert {(f.file, f.line, f.kind) for f in report.findings} == {
        ("agents/a/work/notes.txt", 2, "Wert von Profil „max“")
    }
    assert report.files == 3 and report.skipped == []  # the FIFO is neither read nor "unreadable"


# -- W3-00: the run venv lives outside the run folder -------------------------------------


def _meta(run: Path, run_venv: Path | None) -> None:
    data = {
        "run_id": run.name,
        "status": "done",
        "starter": "cli",
        "project": "demo",
        "created": 1.0,
        "arr_version": "0.1.0",
        "run_venv": str(run_venv) if run_venv else None,
    }
    _write(run / "meta.json", json.dumps(data) + "\n")


def test_w3_00_value_in_the_run_venv_at_its_new_place_is_found(
    tmp_path: Path, venv_root: Path
) -> None:
    run = _run_dir(tmp_path)
    venv = venv_root / "runs" / run.name
    _meta(run, venv)
    _write(venv / "lib/python3.12/site-packages/leak.txt", f"x\n{VALUE}\n")
    _write(venv / "lib/python3.12/site-packages/pip/x.py", f"KEY = '{ANTHROPIC}'\n")  # no
    _write(venv / "bin/activate", "harmlos\n")

    report = scan_run_dir(run, {"Profil „max“": VALUE})
    found = {(f.file, f.line, f.kind) for f in report.findings}
    assert found == {("run-venv/lib/python3.12/site-packages/leak.txt", 2, "Wert von Profil „max“")}
    assert report.files == 2 + 3  # meta.json, transcript.jsonl and the three venv files
    text = format_report(report)
    assert "run-venv/lib/python3.12/site-packages/leak.txt:2" in text
    assert str(venv_root) not in text and VALUE not in text


def test_w3_00_a_linked_run_venv_is_not_followed(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "leak.txt", VALUE + "\n")
    link = tmp_path / "venv-link"
    link.symlink_to(elsewhere)
    _meta(run, link)
    assert scan_run_dir(run, {"Profil „max“": VALUE}).clean


def test_w3_00_missing_or_absent_run_venv_scans_the_run_folder_only(
    tmp_path: Path, venv_root: Path
) -> None:
    run = _run_dir(tmp_path)
    _meta(run, venv_root / "runs" / run.name)  # recorded, but never created
    assert scan_run_dir(run, {"Profil „max“": VALUE}).files == 2
    _meta(run, None)
    assert scan_run_dir(run, {"Profil „max“": VALUE}).files == 2


CODE_LINES = (
    "ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)",
    "    key=lambda n: steps[n],",
    "best = max(pairs, key=itemgetter(1))",
    "top = sorted(counts, key=counts.get)",
    "order = sorted(words, key=str.lower)[:10]",
    "token = make(token=os.environ['X'])",
    '{"input": {"command": "python -c \\"print(sorted(x, key=lambda t: -t))\\""}}',
    "allow: python3 collatz.py # key=«entfernt»",
    '{"command": "sort key=\\u00abentfernt\\u00bb"}',
)
"""Python code from the UX acceptance 3 runs (U2) and redacted values: no secret."""

SECRET_LINES = (
    "export API_KEY=abc123def456ghi",
    "API_KEY=sk_live_planted",
    'token="planted-value-9f8e7d6c"',
    "PASSWORD='hunter2hunter2'",
    "curl -H x MY_SECRET=plain",
    "GITHUB_TOKEN=Ab12Cd34Ef56Gh78Ij90)",
)
"""Real assignments of secrets: still hits."""


def test_w3_08_u2_python_code_is_no_env_assignment_but_real_secrets_are(tmp_path: Path) -> None:
    from arr.permissions.policy import _SECRET_ASSIGN_RE

    for line in CODE_LINES[:6]:
        assert _SECRET_ASSIGN_RE.search(line), f"counter-check: the old rule flags {line!r}"
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/code.py", "\n".join(CODE_LINES) + "\n")
    _write(run / "approvals.jsonl", json.dumps({"command": "sort key=«entfernt»"}) + "\n")
    assert scan_run_dir(run).clean

    _write(run / "agents/a/work/env.sh", "\n".join(SECRET_LINES) + "\n")
    report = scan_run_dir(run)
    found = {(f.file, f.line) for f in report.findings if f.kind == "env_assignment"}
    assert found == {("agents/a/work/env.sh", n) for n in range(1, len(SECRET_LINES) + 1)}
    text = format_report(report) + json.dumps(report.to_data())
    for secret in ("abc123def456ghi", "planted-value", "hunter2", "Ab12Cd34"):
        assert secret not in text


def test_w3_08_u2_a_secret_after_code_on_the_same_line_is_found(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    _write(run / "x.sh", "sorted(a, key=len); export API_TOKEN=planted123planted\n")
    assert [(f.file, f.kind) for f in scan_run_dir(run).findings] == [("x.sh", "env_assignment")]


LOST_IN_REVIEW = (
    "(API_KEY=a1b2c3d4e5f6a7b8c9d0e1f2)",
    "API_KEY=deadbeef0123456789abcdef, next",
    "API_KEY=0a1b2c3d4e5f6a7b8c9d,",
    "{PATH=/usr/bin, API_KEY=supersecretvalue, HOME=/x}",
    "{HOME=/x, API_KEY=supersecretvalue}",
    "(set PASSWORD=hunter2)",
    "- [TOKEN=lowercasetokenvalue1234567890]",
    "Config(apiKey=secretvalue123, url=x)",
    "api_key=deadbeef0123456789abcdef,",
    "SECRET=my.secret.value)",
    "TOKEN=«entfernt»realsecretvalue123",
    'TOKEN="«entfernt»realsecretvalue123"',
    "TOKEN=\\u00abentfernt\\u00bbrealsecretvalue123",
    "password=letmein",
)
"""W3-08.1: real cases the first exemption of U2 lost (review findings 1 and 2), all fake."""


@pytest.mark.parametrize("line", LOST_IN_REVIEW)
def test_w3_08_1_u2_cases_lost_in_the_review_are_hits_again(tmp_path: Path, line: str) -> None:
    from arr.permissions.policy import _SECRET_ASSIGN_RE

    assert _SECRET_ASSIGN_RE.search(line), "the old rule found it"
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/env.txt", line + "\n")
    found = [(f.file, f.line, f.kind) for f in scan_run_dir(run).findings]
    assert ("agents/a/work/env.txt", 1, "env_assignment") in found


def test_w3_08_1_u2_only_the_exact_placeholder_counts_as_redacted(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    lines = [
        "allow: sort key=«entfernt»",
        json.dumps({"command": "sort key=«entfernt» -n"}),
        json.dumps({"command": "sort key=«entfernt»"}, ensure_ascii=True),
        "x(token='«entfernt»')",
        "f(key=«entfernt»)",
    ]
    _write(run / "approvals.jsonl", "\n".join(lines) + "\n")
    assert scan_run_dir(run).clean


CHAINED = (
    "helm install x --set key=value,API_KEY=fakefake123",
    "f(key=len,API_KEY=fakefake123)",
    "X_TOKEN=«entfernt»,API_KEY=fakefake123",
)
"""W3-08.1 N2: a secret chained after a value counted as code or redacted, all fake."""


@pytest.mark.parametrize("line", CHAINED)
def test_w3_08_1_n2_a_chained_assignment_after_code_is_found(tmp_path: Path, line: str) -> None:
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/deploy.sh", line + "\n")
    found = [(f.file, f.line, f.kind) for f in scan_run_dir(run).findings]
    assert found == [("agents/a/work/deploy.sh", 1, "env_assignment")]
    assert "fakefake123" not in format_report(scan_run_dir(run))


def test_w3_08_1_n2_counter_check_without_searching_on_the_chain_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arr.permissions.policy import _SECRET_ASSIGN_RE
    from arr.runs import secret_scan

    def first_only(self: object, line: str) -> bool:
        return any(
            secret_scan._is_secret(m.group(1), m.group(2)) for m in _SECRET_ASSIGN_RE.finditer(line)
        )

    monkeypatch.setattr(secret_scan._SecretAssignment, "search", first_only)
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/deploy.sh", "\n".join(CHAINED) + "\n")
    assert scan_run_dir(run).clean, "the old search loses all three"


LONG_LINES = {
    "chain": lambda n: "f(" + "key=len," * (n // 8) + ")",  # NB1: code values, one after another
    "name_run": lambda n: "KEY" * (n // 3),  # many names, no `=`
    "long_ident": lambda n: "key=" + "aA" * (n // 2) + ")",  # one huge name as value
}
"""W3-07.2 NB1: lines an agent can write that took quadratic time (no secret in them)."""


@pytest.mark.parametrize("shape", list(LONG_LINES))
@pytest.mark.parametrize(("size", "limit_s"), [(1 << 20, 1.0), (4 << 20, 4.0)], ids=["1MB", "4MB"])
def test_w3_07_2_nb1_a_long_line_is_scanned_in_linear_time(
    shape: str, size: int, limit_s: float
) -> None:
    """1 MB in under 1 s, 4 MB in under 4 s; on `dcb40b5` 200 KB of `chain` took 10.8 s."""
    from arr.runs.secret_scan import _NAMED_PATTERNS

    rule = dict(_NAMED_PATTERNS)["env_assignment"]
    line = LONG_LINES[shape](size)
    started = time.perf_counter()
    assert not rule.search(line)
    assert time.perf_counter() - started < limit_s


def test_w3_07_2_nb1_a_long_chained_line_in_a_run_is_scanned_at_once(tmp_path: Path) -> None:
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/gen.py", LONG_LINES["chain"](1 << 20) + "\n")
    _write(run / "agents/a/work/env.sh", LONG_LINES["chain"](1 << 20) + ",API_KEY=fakefake123\n")
    started = time.perf_counter()
    found = [(f.file, f.line, f.kind) for f in scan_run_dir(run).findings]
    assert time.perf_counter() - started < 2.0
    assert found == [("agents/a/work/env.sh", 1, "env_assignment")], "the chain is still found"


def _search_before_w3_07_2(line: str) -> bool:
    """The search of `dcb40b5` (quadratic): from one character after each code value."""
    from arr.permissions.policy import _SECRET_ASSIGN_RE
    from arr.runs import secret_scan

    pos = 0
    while (m := _SECRET_ASSIGN_RE.search(line, pos)) is not None:
        if secret_scan._is_secret(m.group(1), m.group(2)):
            return True
        pos = m.start(2) + 1
    return False


PIECES = (
    "KEY", "key", "api_key", "Api_Key", "TOKEN", "x_token", "=", "=", "len", ",", "(", ")",
    " ", '"', "'", "«entfernt»", "\\u00abentfernt\\u00bb", "lambda", "x", "a1B2c3D4e5F6g7H8i9",
    ".", ";", "é", "1", "A", "aaaaaaaaaaaaaaaa", "[", "]", "}", "\\", "|", "&", "\t", "_",
    "counts.get", "itemgetter(1)", "PASSWORD", "ſ", "-", "--set ",
)  # fmt: skip
"""Pieces of random lines: names, values, quotes, placeholders, delimiters, code (all fake)."""


def test_w3_07_2_nb1_the_linear_search_finds_the_same() -> None:
    import random

    from arr.runs.secret_scan import _NAMED_PATTERNS, _RANDOM_SEGMENT_RE, _random_segment

    rule = dict(_NAMED_PATTERNS)["env_assignment"]
    rnd = random.Random(7)
    hits = 0
    for _ in range(20_000):
        line = "".join(rnd.choice(PIECES) for _ in range(rnd.randint(1, 14)))
        expected = _search_before_w3_07_2(line)
        assert bool(rule.search(line)) is expected, f"line {line!r}"
        hits += expected
    assert hits > 500, "both outcomes are covered"
    for _ in range(20_000):
        ident = "".join(rnd.choice(("a", "A", "1", "_", ".", "é", "Z9")) for _ in range(40))
        assert _random_segment(ident) is bool(_RANDOM_SEGMENT_RE.search(ident)), ident


URL_LINES = {
    "dotted": lambda n: "a." * (n // 2),  # NB5: `a.a.a…` without `://`
    "dashed": lambda n: "a-" * (n // 2),
    "sk": lambda n: "sk-" * (n // 3),
    "xoxb": lambda n: "xoxb-" * (n // 5),
    "dotted_scheme": lambda n: "a." * (n // 2) + "://x:y",  # `://` at the end, no `@`
}
"""W3-09 NB5: lines on which `url_credentials` took quadratic time on `2b7760f` (no secret)."""


@pytest.mark.parametrize("shape", list(URL_LINES))
@pytest.mark.parametrize(("size", "limit_s"), [(1 << 20, 1.0), (4 << 20, 4.0)], ids=["1MB", "4MB"])
def test_w3_09_nb5_url_credentials_in_linear_time(shape: str, size: int, limit_s: float) -> None:
    """1 MB in under 1 s, 4 MB in under 4 s; on `2b7760f` 80 000 characters took 13–73 s."""
    from arr.runs.secret_scan import _NAMED_PATTERNS

    rule = dict(_NAMED_PATTERNS)["url_credentials"]
    line = URL_LINES[shape](size)
    started = time.perf_counter()
    assert not rule.search(line)
    assert time.perf_counter() - started < limit_s


def test_w3_09_nb5_a_run_with_a_4_mb_line_is_scanned_at_once(tmp_path: Path) -> None:
    """`scan_url_run.py` of the review as a test: 200 KB took 57 s, 4 MB now in under 4 s."""
    run = _run_dir(tmp_path)
    _write(run / "agents/a/work/perm.txt", URL_LINES["dotted"](4 << 20) + "\n")
    _write(run / "agents/a/work/url.txt", "a." * 1000 + "https://bot:fake-pass-123@host/x\n")
    started = time.perf_counter()
    found = [(f.file, f.line, f.kind) for f in scan_run_dir(run).findings]
    assert time.perf_counter() - started < 4.0
    assert found == [("agents/a/work/url.txt", 1, "url_credentials")]


URL_PIECES = (
    "http", "https", "git+ssh", "a", "A", "Z", "ſ", "K", "é", "_", "9", "x", "ab.cd",
    "abcdefghijklmnopq", "A1b2C3d4E5f6G7h8I9", ".", "+", "-", ":", "://", "//", "/", "@", " ",
    "\t", "user", "pa.ss", "p@ss", "host", ":p", "::", "a-", "sk-", "«entfernt»",
)  # fmt: skip
"""Pieces of random lines for the URL rule: schemes, long names, delimiters (all fake)."""


def test_w3_09_nb5_the_linear_url_rule_finds_the_same() -> None:
    """Same matches as the plain pattern of `2b7760f`, also for schemes longer than 32
    characters, which a bounded scheme `{0,31}` would miss; `redact` gives the same text."""
    import random

    from arr.permissions.policy import _URL_CREDS_PLAIN, _URL_CREDS_RE, redact

    rnd = random.Random(7)
    hits = 0
    for _ in range(30_000):
        line = "".join(rnd.choice(URL_PIECES) for _ in range(rnd.randint(1, 18)))
        plain, linear = _URL_CREDS_PLAIN.search(line), _URL_CREDS_RE.search(line)
        assert (plain and plain.span(), plain and plain.groups()) == (
            linear and linear.span(),
            linear and linear.groups(),
        ), f"line {line!r}"
        expected = _URL_CREDS_PLAIN.sub(lambda m: f"{m.group(1)}X@", line)
        assert _URL_CREDS_RE.sub(lambda m: f"{m.group(1)}X@", line) == expected
        hits += plain is not None
    assert hits > 50, "both outcomes are covered"
    long_scheme = "abcdefghijklmnopqA1b2C3d4E5f6G7h8I9://bot:fake-pass@host"
    assert _URL_CREDS_RE.search(long_scheme) is not None
    assert redact(long_scheme) == "abcdefghijklmnopqA1b2C3d4E5f6G7h8I9://«entfernt»@host"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_w4c_05_an_unreadable_folder_is_named_in_skipped(tmp_path: Path) -> None:
    """`os.walk` used to swallow a folder it cannot list; now it stands in `skipped`, and a
    tree that cannot be listed at all is `"."`. Nothing else of the report changes."""
    run = _run_dir(tmp_path)
    _write(run / "agents" / "a" / "work" / "x.md", "text\n")
    _write(run / "agents" / "b" / "y.md", "text\n")
    closed = run / "agents" / "a"
    closed.chmod(0)
    try:
        report = scan_run_dir(run)
    finally:
        closed.chmod(0o755)
    assert report.skipped == ["agents/a"]
    assert report.findings == [] and report.files == 2  # meta.json, agents/b/y.md
    assert sorted(report.to_data()) == ["clean", "files", "findings", "secrets", "skipped"]
    whole = ScanReport()
    closed.chmod(0)
    try:
        scan_module._scan_tree(whole, closed, "", [], [])
    finally:
        closed.chmod(0o755)
    assert whole.skipped == ["."] and whole.files == 0
