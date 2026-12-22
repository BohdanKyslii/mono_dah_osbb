"""Isolate tests from local settings before the application is imported.

Ізолює тести від локальних налаштувань до імпорту застосунку.
"""

import os
import tempfile
from pathlib import Path

# Real environment values are overwritten, and ``.env`` is not read at all.
# Справжні значення оточення перезаписуються, а ``.env`` не читається взагалі.
os.environ.update(
    {
        "MOB_GATEWAY_ENV_FILE": "",
        # The ".invalid" domain never resolves.
        # Домен ".invalid" ніколи не резолвиться.
        "DAH_API_URL": "http://dah.invalid",
        "DAH_API_TOKEN": "",
        "FLOW_ITEMS": "{}",
        "SMTP_HOST": "",
        "SMTP_PORT": "587",
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
        "REGISTRY_FROM": "",
        "REGISTRY_TO": "",
        "REGISTRY_EDRPOU": "",
        "SITE_EXPORT_PATH": "export/payments.json",
        "PAYERS_PATH": "",
        "MONOBANK_IPS": "3.123.182.27,63.180.143.70",
        "TRUSTED_PROXIES": "127.0.0.1,::1",
        "DB_PATH": str(
            Path(tempfile.gettempdir()) / "mob_gateway_tests" / "payments.sqlite3"
        ),
    }
)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def gateway(tmp_path):
    """Give every test its own empty database instead of the shared one.

    Дає кожному тесту власну порожню базу замість спільної.
    """
    import httpx
    from pydantic import SecretStr

    from dah import DahClient
    from mob_gateway import Gateway, app, get_gateway

    reached = []

    def forbidden(request):
        reached.append(request)
        raise AssertionError("a test must not reach DAH")

    # Tests that need DAH give the gateway their own client.
    # Тести, яким потрібен ДАХ, дають шлюзу власного клієнта.
    blocked = DahClient(
        "http://dah.invalid",
        SecretStr("fake"),
        transport=httpx.MockTransport(forbidden),
    )
    database = Gateway.open(tmp_path / "payments.sqlite3", dah=blocked)
    app.dependency_overrides[get_gateway] = lambda: database
    yield database
    app.dependency_overrides.clear()
    # The application would turn the error above into "unknown": check here.
    # Застосунок перетворив би помилку вище на «невідомо»: перевіряємо тут.
    assert not reached, "a test reached DAH"
