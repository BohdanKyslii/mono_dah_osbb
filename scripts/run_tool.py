"""Run a Python tool from the project virtual environment.

Usage: ``python scripts/run_tool.py <module> [arguments]``.

Запускає Python-інструмент із віртуального середовища проєкту.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def find_python(root: Path) -> str:
    """Return the interpreter that must run the tools.

    Without ``.venv`` (a clean CI machine) the current interpreter is used. A
    ``.venv`` without an interpreter is an error, never a silent fallback.

    Повертає інтерпретатор для інструментів. Без ``.venv`` (чиста машина CI) це
    поточний інтерпретатор. ``.venv`` без інтерпретатора — помилка, а не тиха
    заміна.
    """
    venv = root / ".venv"
    if not venv.exists():
        return sys.executable
    for relative in ("Scripts/python.exe", "bin/python"):
        candidate = venv / relative
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError(f"У {venv} немає інтерпретатора Python.")


def main(argv: list[str]) -> int:
    """Run ``python -m <module>`` and return its exit code.

    A missing module makes Python exit with an error, so the hook fails.

    Запускає ``python -m <module>`` і повертає його код завершення. Якщо модуля
    немає, Python завершується помилкою, тож хук падає.
    """
    if not argv:
        print("Вкажіть інструмент, напр. ruff.", file=sys.stderr)
        return 2
    try:
        python = find_python(ROOT)
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 2
    return subprocess.run([python, "-m", *argv], check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
