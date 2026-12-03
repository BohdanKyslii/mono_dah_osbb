"""Tests of the deployment files and of the backup script.

Тести файлів розгортання та скрипта резервної копії.
"""

import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
BACKUP = ROOT / "scripts" / "backup.sh"
INSTALL = (DEPLOY / "install.sh").read_text(encoding="utf-8")
LINUX_FILES = [
    *DEPLOY.iterdir(),
    *(ROOT / "scripts").glob("*.sh"),
]


def read(name):
    return (DEPLOY / name).read_text(encoding="utf-8")


def settings(text):
    """Return the non-comment lines of a unit file.

    Повертає рядки юніта без коментарів.
    """
    return [line for line in text.splitlines() if line and not line.startswith("#")]


@pytest.mark.parametrize("path", LINUX_FILES, ids=lambda path: path.name)
def test_linux_files_have_lf_line_endings(path):
    assert b"\r" not in path.read_bytes()


@pytest.mark.parametrize("path", LINUX_FILES, ids=lambda path: path.name)
def test_no_literal_backslash_n_in_linux_files(path):
    # A stray backslash and the letter n once became a file name "n".
    # Зайві зворотна скісна риска й літера n колись стали назвою файла "n".
    assert chr(92) + "n" not in path.read_text(encoding="utf-8")


def test_the_gateway_listens_only_on_the_local_port_and_logs_no_requests():
    service = settings(read("mob-gateway.service"))
    [start] = [line for line in service if line.startswith("ExecStart=")]

    assert "--host 127.0.0.1" in start
    assert "--port 8010" in start
    assert "--no-access-log" in start
    assert "0.0.0.0" not in start
    assert "User=mobgateway" in service
    assert "ReadWritePaths=/opt/mob_gateway/data" in service
    assert "ProtectSystem=strict" in service


def test_the_tunnel_example_points_at_the_same_port():
    example = read("cloudflared-ingress.example.yml")

    assert "hostname: pay.m16.kyiv.ua" in example
    assert "service: http://localhost:8010" in example


def test_nginx_is_gone():
    assert not (DEPLOY / "nginx-mob-gateway.conf").exists()
    assert "nginx" not in INSTALL.lower()
    assert "nginx" not in " ".join(settings(read("mob-gateway.service"))).lower()


def test_letter_runs_every_day_not_only_on_working_days():
    timer = settings(read("mob-gateway-registry.timer"))
    [calendar] = [line for line in timer if line.startswith("OnCalendar=")]

    assert calendar == "OnCalendar=*-*-* 10:00:00 Europe/Kyiv"
    assert "Persistent=true" in timer
    assert any(
        "registry.py" in x for x in settings(read("mob-gateway-registry.service"))
    )


def test_backup_runs_every_day_and_cannot_fall_back_to_the_sd_card():
    timer = settings(read("mob-gateway-backup.timer"))
    service = settings(read("mob-gateway-backup.service"))
    [start] = [line for line in service if line.startswith("ExecStart=")]

    assert "OnCalendar=*-*-* 04:10:00 Europe/Kyiv" in timer
    assert "Persistent=true" in timer
    assert "EnvironmentFile=/etc/default/mob-gateway-backup" in service
    assert "Environment=BACKUP_STRICT=1" in service
    assert start.endswith(
        "scripts/backup.sh /opt/mob_gateway/data/payments.sqlite3 ${BACKUP_DIR}"
    )


def test_install_script_installs_every_unit_and_the_backup_script():
    for name in sorted(path.name for path in DEPLOY.glob("*.service")) + sorted(
        path.name for path in DEPLOY.glob("*.timer")
    ):
        assert f"deploy/{name}" in INSTALL, name
    assert "install -m 755 scripts/backup.sh" in INSTALL


def test_install_script_switches_nothing_on():
    commands = [
        line.strip()
        for line in INSTALL.splitlines()
        if line.strip() and not line.strip().startswith(("#", "echo"))
    ]

    for command in commands:
        assert not command.startswith(
            (
                "systemctl enable",
                "systemctl start",
                "systemctl restart",
                "systemctl stop",
            )
        ), command
        assert "cloudflared" not in command
        assert "nginx" not in command


def test_install_script_never_replaces_the_backup_settings_of_a_person():
    assert 'if [ ! -f "$BACKUP_CONFIG" ]; then' in INSTALL


def test_install_script_needs_python_3_11():
    assert "sys.version_info < (3, 11)" in INSTALL


def test_external_check_expects_the_new_addresses():
    script = (ROOT / "scripts" / "check_external.sh").read_text(encoding="utf-8")

    for text in ("/health", "/monobank/", "/monobank/test/", "/payment"):
        assert f'"$BASE{text}"' in script
    assert '[ "$health" = 200 ]' in script
    assert '[ "$old" = 403 ] || [ "$old" = 404 ]' in script


# --- the backup script itself -------------------------------------------------


def _can_run_backup():
    """Tell whether ``sh`` and a working ``python3`` exist (as in CI on Linux).

    Каже, чи є ``sh`` і справжній ``python3`` (як у CI на Linux).
    """
    if not shutil.which("sh"):
        return False
    try:
        done = subprocess.run(
            ["python3", "-c", "import sqlite3"], capture_output=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


needs_posix = pytest.mark.skipif(
    not _can_run_backup(), reason="needs sh and python3 (runs in CI on Linux)"
)


def make_database(path):
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE payments (id INTEGER, amount TEXT)")
        connection.execute("INSERT INTO payments VALUES (1, '10.45')")
    connection.close()


def run_backup(*args, **environment):
    env = {**os.environ, **{key: str(value) for key, value in environment.items()}}
    for name in ("BACKUP_STRICT", "BACKUP_MOUNT", "KEEP_DAYS"):
        if name not in environment:
            env.pop(name, None)
    return subprocess.run(
        ["sh", str(BACKUP), *map(str, args)], capture_output=True, text=True, env=env
    )


@needs_posix
def test_backup_makes_a_readable_copy(tmp_path):
    database = tmp_path / "source.sqlite3"
    make_database(database)
    target = tmp_path / "copies"

    done = run_backup(database, target)

    assert done.returncode == 0, done.stderr
    [copy] = list(target.glob("payments-*.sqlite3"))
    assert done.stdout.strip().endswith(copy.name)
    with sqlite3.connect(copy) as connection:
        assert connection.execute("SELECT amount FROM payments").fetchall() == [
            ("10.45",)
        ]
    connection.close()


@needs_posix
def test_backup_refuses_a_missing_database(tmp_path):
    done = run_backup(tmp_path / "none.sqlite3", tmp_path / "copies")

    assert done.returncode == 1
    assert not (tmp_path / "copies").exists()


@needs_posix
def test_backup_deletes_only_old_copies_of_its_own(tmp_path):
    database = tmp_path / "source.sqlite3"
    make_database(database)
    target = tmp_path / "copies"
    target.mkdir()
    old = target / "payments-20200101-000000.sqlite3"
    fresh = target / "payments-20261130-000000.sqlite3"
    other = target / "notes.txt"
    long_ago = time.time() - 40 * 86400
    for path in (old, fresh, other):
        path.write_text("x")
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))

    done = run_backup(database, target, KEEP_DAYS=30)

    assert done.returncode == 0, done.stderr
    assert not old.exists()
    assert fresh.exists()
    assert other.exists()


@needs_posix
def test_strict_mode_does_not_guess_the_place(tmp_path):
    database = tmp_path / "source.sqlite3"
    make_database(database)

    without_directory = run_backup(database, BACKUP_STRICT=1, BACKUP_MOUNT=tmp_path)
    without_mount = run_backup(database, tmp_path / "copies", BACKUP_STRICT=1)

    assert without_directory.returncode == 1
    assert without_mount.returncode == 1
    assert not (tmp_path / "copies").exists()


@needs_posix
@pytest.mark.skipif(not shutil.which("mountpoint"), reason="needs mountpoint")
def test_a_missing_flash_drive_does_not_become_a_copy_on_the_sd_card(tmp_path):
    database = tmp_path / "source.sqlite3"
    make_database(database)
    not_mounted = tmp_path / "usb"
    not_mounted.mkdir()

    done = run_backup(
        database, not_mounted / "mob_gateway", BACKUP_STRICT=1, BACKUP_MOUNT=not_mounted
    )

    assert done.returncode == 1
    assert "не змонтовано" in done.stderr
    assert not (not_mounted / "mob_gateway").exists()
