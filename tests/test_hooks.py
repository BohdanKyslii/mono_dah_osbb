"""Tests of the helper scripts used by the Git hooks.

Тести допоміжних скриптів для git-хуків.
"""

import sys

import pytest

from scripts import check_large_files, run_tool


def test_without_venv_the_current_interpreter_is_used(tmp_path):
    assert run_tool.find_python(tmp_path) == sys.executable


@pytest.mark.parametrize("relative", ["Scripts/python.exe", "bin/python"])
def test_interpreter_from_venv_is_preferred(tmp_path, relative):
    python = tmp_path / ".venv" / relative
    python.parent.mkdir(parents=True)
    python.touch()

    assert run_tool.find_python(tmp_path) == str(python)


def test_broken_venv_fails_instead_of_falling_back(tmp_path, monkeypatch):
    (tmp_path / ".venv").mkdir()
    monkeypatch.setattr(run_tool, "ROOT", tmp_path)

    assert run_tool.main(["ruff"]) == 2


def test_missing_tool_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(run_tool, "ROOT", tmp_path)

    assert run_tool.main(["no_such_tool_here"]) != 0


def test_no_tool_given_fails():
    assert run_tool.main([]) == 2


@pytest.mark.parametrize(
    ("size", "expected"),
    [(check_large_files.MAX_BYTES, 0), (check_large_files.MAX_BYTES + 1, 1)],
)
def test_large_file_limit(tmp_path, size, expected):
    path = tmp_path / "file.bin"
    path.write_bytes(b"x" * size)

    assert check_large_files.main([str(path)]) == expected


def test_tests_run_before_push():
    config = (run_tool.ROOT / ".pre-commit-config.yaml").read_text("utf-8")
    lines = config.splitlines()
    hook = config.split("- id: pytest", 1)[1].split("- repo:", 1)[0]

    assert any("default_install_hook_types" in x and "pre-push" in x for x in lines)
    assert "stages: [pre-push]" in hook
    assert "always_run: true" in hook
