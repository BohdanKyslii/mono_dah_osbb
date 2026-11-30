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
        "DB_PATH": str(
            Path(tempfile.gettempdir()) / "mob_gateway_tests" / "payments.sqlite3"
        ),
    }
)
