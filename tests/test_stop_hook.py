"""Tests of the Claude Code ``Stop`` hook.

Тести хука ``Stop`` для Claude Code.
"""

import io
import json
import subprocess
import sys

import pytest

from scripts import stop_hook

FAILED = [("ruff check", "F401 unused import\nNo such file")]


@pytest.fixture(autouse=True)
def log_path(tmp_path, monkeypatch):
    path = tmp_path / "hook.log"
    monkeypatch.setattr(stop_hook, "LOG_PATH", path)
    return path


def run_main(monkeypatch, capsys, event: bytes, failed) -> str:
    monkeypatch.setattr(stop_hook, "run_checks", lambda: failed)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(event)))

    assert stop_hook.main() == 0
    return capsys.readouterr().out


def test_green_checks_say_nothing(monkeypatch, capsys):
    assert run_main(monkeypatch, capsys, b"{}", []) == ""


def test_red_checks_block_and_keep_full_output(monkeypatch, capsys, log_path):
    out = run_main(monkeypatch, capsys, b'{"stop_hook_active": false}', FAILED)
    answer = json.loads(out)

    assert answer["decision"] == "block"
    assert "ruff check" in answer["reason"]
    assert "F401" in log_path.read_text(encoding="utf-8")


def test_second_attempt_may_stop_but_warns(monkeypatch, capsys):
    out = run_main(monkeypatch, capsys, b'{"stop_hook_active": true}', FAILED)
    answer = json.loads(out)

    assert "decision" not in answer
    assert "ruff check" in answer["systemMessage"]


def test_bad_input_still_checks(monkeypatch, capsys):
    out = run_main(monkeypatch, capsys, b"not json", FAILED)

    assert json.loads(out)["decision"] == "block"


def test_only_failed_checks_are_reported(monkeypatch):
    def fake_run(command, **kwargs):
        code = 1 if "mypy" in command else 0
        return subprocess.CompletedProcess(command, code, stdout=b"boom")

    monkeypatch.setattr(stop_hook.subprocess, "run", fake_run)

    assert stop_hook.run_checks() == [("mypy", "boom")]


def test_timeout_counts_as_failure(monkeypatch):
    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(stop_hook.subprocess, "run", fake_run)

    assert len(stop_hook.run_checks()) == len(stop_hook.CHECKS)


def test_settings_register_hook_and_keep_protection():
    path = stop_hook.ROOT / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    (hook,) = settings["hooks"]["Stop"][0]["hooks"]

    assert hook["args"] == ["${CLAUDE_PROJECT_DIR}/scripts/stop_hook.py"]
    assert hook["timeout"] > stop_hook.BUDGET_SECONDS
    assert "Read(./.env)" in settings["permissions"]["deny"]
    assert "Read(./data/**)" in settings["permissions"]["deny"]
    assert "Read(./**/*.csv)" in settings["permissions"]["ask"]
