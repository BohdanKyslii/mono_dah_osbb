"""Claude Code ``Stop`` hook: do not let the agent finish with red checks.

The first attempt to finish is blocked. If the checks are still red on the next
one (``stop_hook_active``), the agent may stop, so there is no endless loop, and
the user sees a warning.

Хук ``Stop`` для Claude Code: не дає агенту завершити з червоними перевірками.
Першу спробу завершити заблоковано. Якщо й під час наступної
(``stop_hook_active``) перевірки червоні, агент може зупинитися, щоб не було
нескінченного циклу, а людина бачить попередження.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The script is started by path, so the project root is not importable yet.
# Скрипт запускається за шляхом, тож корінь проєкту ще не імпортується.
sys.path.insert(0, str(ROOT))

from scripts import run_tool  # noqa: E402

CHECKS = (
    ("ruff", "format", "--check", "."),
    ("ruff", "check", "--no-fix", "."),
    ("mypy",),
    ("pytest", "-q"),
)
# Shorter than the hook timeout in .claude/settings.json: a hook that Claude Code
# cancels blocks nothing.
# Менше за тайм-аут хука в .claude/settings.json: хук, скасований Claude Code,
# нічого не блокує.
BUDGET_SECONDS = 90
TAIL_CHARS = 3000
LOG_PATH = Path(tempfile.gettempdir()) / f"{ROOT.name}-stop-hook.log"


def run_checks() -> list[tuple[str, str]]:
    """Run all checks and return ``(command, output)`` of the failed ones.

    Запускає всі перевірки й повертає ``(команда, вивід)`` тих, що не пройшли.
    """
    python = run_tool.find_python(ROOT)
    deadline = time.monotonic() + BUDGET_SECONDS
    failed = []
    for check in CHECKS:
        name = " ".join(check)
        try:
            done = subprocess.run(
                [python, "-m", *check],
                cwd=ROOT,
                env={**os.environ, "PYTHONUTF8": "1"},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=max(deadline - time.monotonic(), 1),
                check=False,
            )
        except subprocess.TimeoutExpired:
            failed.append((name, f"Не вклалося в {BUDGET_SECONDS} с."))
            continue
        if done.returncode != 0:
            failed.append((name, done.stdout.decode("utf-8", "replace")))
    return failed


def describe(failed: list[tuple[str, str]]) -> str:
    """Save the full output to a file and return a short report.

    Зберігає повний вивід у файл і повертає короткий звіт.
    """
    full = "\n".join(f"$ {name}\n{output}" for name, output in failed)
    LOG_PATH.write_text(full, encoding="utf-8")
    return (
        f"Червоні перевірки: {', '.join(name for name, _ in failed)}.\n"
        "Виправте свої помилки; чужі незакомічені зміни не чіпайте, а повідомте "
        "про них людину. Тести й перевірки не послаблюйте.\n"
        f"Повний вивід: {LOG_PATH}\n\n{full[-TAIL_CHARS:]}"
    )


def decide(failed: list[tuple[str, str]], already_blocked: bool) -> dict[str, str]:
    """Return the JSON answer for Claude Code; empty means "may stop".

    Повертає JSON-відповідь для Claude Code; порожня означає «можна зупинитися».
    """
    if not failed:
        return {}
    report = describe(failed)
    if already_blocked:
        return {"systemMessage": f"УВАГА: агент завершує роботу.\n{report}"}
    return {"decision": "block", "reason": report}


def main() -> int:
    """Read the hook input, run the checks and print the decision.

    Читає вхідні дані хука, запускає перевірки й друкує рішення.
    """
    try:
        event = json.loads(sys.stdin.buffer.read() or b"{}")
    except ValueError:
        event = {}
    already_blocked = bool(event.get("stop_hook_active"))
    try:
        failed = run_checks()
    except OSError as error:
        failed = [("запуск перевірок", str(error))]
    answer = decide(failed, already_blocked)
    if answer:
        # ASCII-only JSON does not depend on the console encoding.
        # JSON лише з ASCII не залежить від кодування консолі.
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
