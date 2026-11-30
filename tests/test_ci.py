"""Tests that the CI workflow keeps the agreed checks.

Тести, що workflow CI зберігає погоджені перевірки.
"""

import re
from pathlib import Path

import pytest

WORKFLOW = (
    Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "fragment",
    [
        "pre-commit run --all-files",
        "python -m pytest",
        "gitleaks-history",
        "fetch-depth: 0",
        'sh -n "$script"',
        '["3.11", "3.12"]',
        "permissions:\n  contents: read\n",
    ],
)
def test_workflow_contains(fragment):
    assert fragment in WORKFLOW


def test_workflow_uses_no_secrets():
    assert "secrets." not in WORKFLOW


def test_actions_are_pinned_to_commits():
    used = re.findall(r"uses: (\S+)", WORKFLOW)

    assert used
    assert all(re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", item) for item in used)
