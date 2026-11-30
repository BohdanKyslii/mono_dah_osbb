"""Reject files that are too large for the repository.

Usage: ``python scripts/check_large_files.py <files>``.

Відхиляє файли, завеликі для репозиторію.
"""

import sys
from pathlib import Path

MAX_BYTES = 500 * 1024


def main(argv: list[str]) -> int:
    """Return 1 if any of the given files is larger than ``MAX_BYTES``.

    Повертає 1, якщо хоч один із файлів більший за ``MAX_BYTES``.
    """
    failed = False
    for name in argv:
        path = Path(name)
        if path.is_file() and path.stat().st_size > MAX_BYTES:
            print(
                f"Завеликий файл (понад {MAX_BYTES // 1024} КБ): {name}",
                file=sys.stderr,
            )
            failed = True
    return int(failed)


if __name__ == "__main__":
    # Windows consoles and pipes may not be UTF-8 by default.
    # Консоль і канали у Windows типово можуть бути не в UTF-8.
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(main(sys.argv[1:]))
