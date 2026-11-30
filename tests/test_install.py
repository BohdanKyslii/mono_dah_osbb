"""Tests of the text of the install script; the script itself is never run.

Тести тексту скрипта встановлення; сам скрипт не запускається.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")


def test_backup_script_is_installed():
    lines = SCRIPT.splitlines()

    assert 'install -d -m 755 "$APP_DIR/scripts"' in lines
    assert 'install -m 755 scripts/backup.sh "$APP_DIR/scripts/"' in lines
    assert (ROOT / "scripts" / "backup.sh").is_file()


def test_script_directory_is_created_before_the_copy():
    assert SCRIPT.index('"$APP_DIR/scripts"') < SCRIPT.index("scripts/backup.sh")
