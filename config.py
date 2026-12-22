"""Settings shared by every payment system and tool.

Kept apart from the monobank endpoint so that tools and other payment systems
need not import monobank code.

Налаштування, спільні для всіх платіжних систем і утиліт. Винесені з точки
monobank, щоб утиліти й інші платіжні системи не імпортували код monobank.
"""

import os

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings from environment variables and ``.env``.

    ``MOB_GATEWAY_ENV_FILE`` names another file; an empty value reads none.

    Налаштування зі змінних середовища та ``.env``. ``MOB_GATEWAY_ENV_FILE``
    задає інший файл; порожнє значення вимикає читання файлу.
    """

    model_config = SettingsConfigDict(
        env_file=os.environ.get("MOB_GATEWAY_ENV_FILE", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dah_api_url: str = "https://open.api.dah-online.com"
    dah_api_token: SecretStr = SecretStr("")
    # pay_type of monobank -> id of the DAH cash flow item, as JSON.
    # pay_type monobank -> id статті руху коштів ДАХ, у форматі JSON.
    flow_items: dict[str, str] = {}
    db_path: str = "data/payments.sqlite3"
    # Addresses of monobank (Test and Prod channels), comma separated.
    # Адреси monobank (канали Test і Prod), через кому.
    monobank_ips: str = "3.123.182.27,63.180.143.70"
    # Peers whose ``CF-Connecting-IP`` is trusted: ``cloudflared`` on this host.
    # Вузли, чий ``CF-Connecting-IP`` приймається: ``cloudflared`` на цьому хості.
    trusted_proxies: str = "127.0.0.1,::1"
    # Mail with the file of payments for the accountant (see ``registry.py``).
    # Пошта з файлом платежів для бухгалтера (див. ``registry.py``).
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    registry_from: str = ""
    registry_to: str = ""
    # Code of the organisation, the first part of the file name.
    # Код організації, перша частина назви файла.
    registry_edrpou: str = ""
    # The file for the site (see ``site_export.py``).
    # Файл для сайту (див. ``site_export.py``).
    site_export_path: str = "export/payments.json"
    # The file written by the site with names, addresses and debts of the payers
    # (see ``payers.py``); empty switches the extra fields off.
    # Файл від сайту з іменами, адресами й боргами платників (див. ``payers.py``);
    # порожнє значення вимикає додаткові поля.
    payers_path: str = ""


settings = Settings()
