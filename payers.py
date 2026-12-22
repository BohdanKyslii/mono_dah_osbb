"""Data of the payers written by the site: ``accounts.json``, version 1.

The site keeps the register of premises and owners and the debt report; after each
change it writes this file. The gateway only reads it, to tell monobank the name, the
address and the debt of an account in the answer to ``check``. The names are already
shortened by the site ("Іванов І. І."). A missing or broken file means "no data":
``check`` still works, only without the extra fields. Names are never logged.

Дані платників, які записує сайт: ``accounts.json``, версія 1. Сайт веде реєстр
приміщень і власників та звіт про борги; після кожної зміни він записує цей файл.
Шлюз його лише читає, щоб у відповіді на ``check`` сказати monobank ім'я, адресу й
борг рахунку. Імена вже скорочені сайтом («Іванов І. І.»). Відсутній чи пошкоджений
файл означає «даних немає»: ``check`` працює, лише без додаткових полів. Імена
ніколи не потрапляють у лог.
"""

import json
import logging
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

logger = logging.getLogger("mob_gateway")

VERSION = 1
# The real file is a few dozen kilobytes; the limit keeps a wrong file out.
# Справжній файл — кілька десятків кілобайт; межа відсікає помилковий файл.
MAX_FILE_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class Payer:
    """What is known about one personal account.

    Що відомо про один особовий рахунок.
    """

    account: str
    names: str
    address: str
    # pay_type -> debt, positive, as in the report of DAH.
    # pay_type -> борг, додатний, як у звіті ДАХ.
    debts: dict[int, Decimal]

    def debt(self, pay_type: int) -> Decimal | None:
        """Return the debt for the service; None if the file does not say.

        Повертає борг за послугою; None, якщо файл про це не каже.
        """
        return self.debts.get(pay_type)


def _money(value: Any) -> Decimal | None:
    if not isinstance(value, str):
        return None
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _debts(raw: Any) -> dict[int, Decimal]:
    result: dict[int, Decimal] = {}
    if not isinstance(raw, dict):
        return result
    for key, value in raw.items():
        amount = _money(value)
        if isinstance(key, str) and key.isdecimal() and amount is not None:
            result[int(key)] = amount
    return result


def _parse(text: str) -> dict[str, Payer]:
    """Return the payers of the file; raise ``ValueError`` if it is not ours.

    Повертає платників файла; кидає ``ValueError``, якщо файл не наш.
    """
    raw = json.loads(text)
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        raise ValueError("version")
    accounts = raw.get("accounts")
    if not isinstance(accounts, dict):
        raise ValueError("accounts")
    payers: dict[str, Payer] = {}
    for account, item in accounts.items():
        if not isinstance(item, dict):
            continue
        payers[str(account)] = Payer(
            account=str(account),
            names=_text(item.get("names")),
            address=_text(item.get("address")),
            debts=_debts(item.get("debts")),
        )
    return payers


class Payers:
    """The payers of the file, re-read when the file changes.

    Платники з файла; файл читається знову, коли він змінюється.
    """

    def __init__(self, path: str | Path = "") -> None:
        """Remember the path; an empty one switches the feature off.

        Запам'ятовує шлях; порожній вимикає можливість.
        """
        self.path = str(path)
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._payers: dict[str, Payer] = {}

    def get(self, account: str) -> Payer | None:
        """Return the payer of the account, or None if there is no data.

        Повертає платника рахунку або None, якщо даних немає.
        """
        if not self.path:
            return None
        with self._lock:
            self._refresh()
            return self._payers.get(account)

    def _refresh(self) -> None:
        try:
            info = Path(self.path).stat()
        except OSError:
            if self._stamp != (-1, -1):
                logger.warning("payers file is not available")
                self._stamp, self._payers = (-1, -1), {}
            return
        stamp = (info.st_mtime_ns, info.st_size)
        if stamp == self._stamp:
            return
        # Remember the stamp before reading: a broken file is reported once.
        # Запам'ятовуємо мітку до читання: пошкоджений файл звітується раз.
        self._stamp, self._payers = stamp, {}
        if info.st_size > MAX_FILE_BYTES:
            logger.warning("payers file is too large")
            return
        try:
            self._payers = _parse(Path(self.path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            # Only the type: the message may quote the file.
            # Лише тип: повідомлення може цитувати файл.
            logger.warning("payers file is not usable: %s", type(error).__name__)
