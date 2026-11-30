"""Check that a commit message follows Conventional Commits.

Usage: ``python scripts/check_commit_msg.py <message file>``.

Перевіряє, що повідомлення коміту відповідає Conventional Commits.
"""

import re
import sys
from pathlib import Path

TYPES = "build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test"
# type(optional scope)!: description
# тип(необов'язкова область)!: опис
HEADER_RE = re.compile(rf"(?:{TYPES})(?:\([a-z0-9._-]+\))?!?: \S.*")
# Messages that Git writes itself.
# Повідомлення, які Git створює сам.
GENERATED_RE = re.compile(r'Merge |Revert "')


def find_header(message: str) -> str:
    """Return the first line that is neither empty nor a Git comment.

    Повертає перший рядок, який не порожній і не є коментарем Git.
    """
    for line in message.splitlines():
        if line.strip() and not line.startswith("#"):
            return line.rstrip()
    return ""


def is_valid(message: str) -> bool:
    """Tell whether the header of the message is acceptable.

    The header must be ASCII, as commit messages are written in English.

    Чи прийнятний заголовок повідомлення. Заголовок має бути ASCII, бо
    повідомлення комітів пишуться англійською.
    """
    header = find_header(message)
    if GENERATED_RE.match(header):
        return True
    return header.isascii() and HEADER_RE.fullmatch(header) is not None


def main(argv: list[str]) -> int:
    """Return 0 for an acceptable message file, otherwise explain and return 1.

    Повертає 0 для прийнятного повідомлення, інакше пояснює й повертає 1.
    """
    if len(argv) != 1:
        print("Потрібен шлях до файлу з повідомленням.", file=sys.stderr)
        return 2
    message = Path(argv[0]).read_text(encoding="utf-8-sig", errors="replace")
    if is_valid(message):
        return 0
    print(
        "Заголовок коміту має бути англійською (ASCII) у форматі "
        "Conventional Commits, напр. «fix: handle empty txn_id».\n"
        f"Типи: {TYPES.replace('|', ', ')}.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    # Windows consoles and pipes may not be UTF-8 by default.
    # Консоль і канали у Windows типово можуть бути не в UTF-8.
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
