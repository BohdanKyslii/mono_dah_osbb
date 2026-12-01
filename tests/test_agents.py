"""Tests of the agent files: the verifier must stay read-only.

Тести файлів агентів: перевіряльник має лишатися лише для читання.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFIER = ROOT / ".claude" / "agents" / "verifier.md"
# Tools that change files or reach beyond the repository.
# Інструменти, що змінюють файли або виходять за межі репозиторію.
FORBIDDEN_TOOLS = {"Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Agent"}


def frontmatter(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, "\n".join(lines[end + 1 :])


def test_verifier_has_the_agreed_fields():
    fields, _ = frontmatter(VERIFIER)

    assert fields["name"] == "verifier"
    assert fields["description"]
    assert fields["model"] == "opus"


def test_verifier_can_only_read_and_run_checks():
    fields, _ = frontmatter(VERIFIER)
    tools = {tool.strip() for tool in fields["tools"].split(",")}

    assert tools == {"Read", "Glob", "Grep", "Bash"}
    assert not tools & FORBIDDEN_TOOLS


def test_verifier_keeps_the_project_prohibitions():
    _, body = frontmatter(VERIFIER)

    for text in (
        "Не довіряй звіту виконавця",
        "Нічого не змінюй",
        ".env",
        "data/",
        "git status --short",
        "не підтверджено",
    ):
        assert text in body, text
