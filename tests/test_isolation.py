"""Tests must not see local settings: neither ``.env`` nor the environment.

Тести не повинні бачити локальні налаштування: ні ``.env``, ні змінні середовища.
"""

import os
import subprocess
import sys
from pathlib import Path

import config
import mob_gateway

ROOT = Path(__file__).resolve().parent.parent
FAKE = {
    "DAH_API_URL": "https://dah.example.com",
    "DAH_API_TOKEN": "fake",
    "FLOW_ITEMS": '{"1": "fake"}',
    "DB_PATH": "fake.sqlite3",
    "MONOBANK_IPS": "8.8.8.8",
    "TRUSTED_PROXIES": "8.8.4.4",
    "SMTP_HOST": "smtp.example.com",
    "SMTP_PORT": "2525",
    "SMTP_USER": "fake-user",
    "SMTP_PASSWORD": "fake-password",
    "REGISTRY_FROM": "from@example.com",
    "REGISTRY_TO": "to@example.com",
    "REGISTRY_EDRPOU": "1",
    "SITE_EXPORT_PATH": "/etc/fake.json",
    "PAYERS_PATH": "/etc/fake-payers.json",
}


def test_settings_are_isolated():
    settings = mob_gateway.settings

    assert settings.dah_api_url == "http://dah.invalid"
    assert settings.dah_api_token.get_secret_value() == ""
    assert settings.flow_items == {}
    assert settings.monobank_ips == "3.123.182.27,63.180.143.70"
    assert settings.trusted_proxies == "127.0.0.1,::1"
    # No real mailbox can be reached from a test.
    # З тесту не можна дістатися справжньої скриньки.
    assert settings.smtp_host == ""
    assert settings.smtp_user == ""
    assert settings.smtp_password.get_secret_value() == ""
    assert settings.registry_from == settings.registry_to == ""
    assert settings.registry_edrpou == ""
    assert settings.site_export_path == "export/payments.json"
    assert Path(settings.db_path).is_absolute()


def test_environment_values_are_overridden():
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    command.append(f"{__file__}::test_settings_are_isolated")

    done = subprocess.run(
        command, cwd=ROOT, env={**os.environ, **FAKE}, capture_output=True, text=True
    )

    assert done.returncode == 0, done.stdout


def read_token(directory: Path, extra: dict[str, str]) -> str:
    """Import the application in ``directory`` and return the token it sees.

    Імпортує застосунок у теці ``directory`` і повертає токен, який він бачить.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if name.upper() not in (*FAKE, "MOB_GATEWAY_ENV_FILE")
    }
    env.update({"PYTHONPATH": str(ROOT), **extra})
    code = (
        "import mob_gateway;"
        "print(mob_gateway.settings.dah_api_token.get_secret_value())"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_env_file_is_read_by_default(tmp_path):
    (tmp_path / ".env").write_text("DAH_API_TOKEN=from-file\n", encoding="utf-8")

    assert read_token(tmp_path, {}) == "from-file"


def test_env_file_can_be_switched_off(tmp_path):
    (tmp_path / ".env").write_text("DAH_API_TOKEN=from-file\n", encoding="utf-8")

    assert read_token(tmp_path, {"MOB_GATEWAY_ENV_FILE": ""}) == ""


def test_every_setting_is_isolated():
    assert set(config.Settings.model_fields) == {name.lower() for name in FAKE}
