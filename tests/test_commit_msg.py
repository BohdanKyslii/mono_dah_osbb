"""Tests of the commit message check.

Тести перевірки повідомлень комітів.
"""

import pytest

from scripts import check_commit_msg


@pytest.mark.parametrize(
    "message",
    [
        "fix: handle empty txn_id",
        "feat(registry): send CSV",
        "refactor!: drop old journal",
        "chore: add hooks\n\nТіло може бути будь-якою мовою.\n",
        "# comment\n\ndocs: update README\n",
        "Merge branch 'main' of github.com:owner/repo",
        'Revert "feat: send CSV"',
    ],
)
def test_accepted(message):
    assert check_commit_msg.is_valid(message)


@pytest.mark.parametrize(
    "message",
    [
        "",
        "# only a comment\n",
        "fix stuff",
        "fix:no space",
        "fix: ",
        "Fix: capital type",
        "wip: unknown type",
        "fix: виправити помилку",
    ],
)
def test_rejected(message):
    assert not check_commit_msg.is_valid(message)


def test_main_reads_the_message_file(tmp_path):
    path = tmp_path / "COMMIT_EDITMSG"

    path.write_text("fix: something\n", encoding="utf-8")
    assert check_commit_msg.main([str(path)]) == 0

    path.write_text("fix stuff\n", encoding="utf-8")
    assert check_commit_msg.main([str(path)]) == 1


def test_main_requires_one_argument():
    assert check_commit_msg.main([]) == 2
