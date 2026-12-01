"""Payment gateway between monobank and DAH.

``check`` is answered from the local copy of DAH dictionaries. ``pay`` is not
processed yet: a correct request is answered with the temporary error code, so
no money is accepted.

Шлюз платежів між monobank і ДАХ. ``check`` відповідає за локальною копією
довідників ДАХ. ``pay`` ще не обробляється: на коректний запит повертається код
тимчасової помилки, тож гроші не приймаються.
"""

import logging
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from xml.etree import ElementTree

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from dictionaries import Dictionaries
from journal import Journal
from services import ServiceError, Services

logger = logging.getLogger("mob_gateway")

# monobank result code: temporary error, repeat the request later.
# Код monobank: тимчасова помилка, повторити запит пізніше.
RESULT_OK = 0
RESULT_TEMPORARY_ERROR = 1
# Fatal errors: monobank does not repeat the request.
# Фатальні помилки: monobank не повторює запит.
RESULT_FATAL_ERROR = 2
RESULT_INVALID_ACCOUNT = 5

# Limits of one payment, UAH, the same for every service.
# Межі одного платежу, грн, однакові для всіх послуг.
MIN_AMOUNT = Decimal("1")
MAX_AMOUNT = Decimal("100000")

# ASCII digits only: \d would also accept digits of other scripts.
# Лише ASCII-цифри: \d прийняв би також цифри інших писемностей.
TXN_ID_RE = re.compile(r"[0-9]{1,20}")
AMOUNT_RE = re.compile(r"[0-9]{1,9}(\.[0-9]{1,2})?")
PAY_TYPE_RE = re.compile(r"[0-9]{1,5}")
TXN_DATE_RE = re.compile(r"[0-9]{14}")
MAX_ACCOUNT_LENGTH = 200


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


def _addresses(value: str) -> set[str]:
    return {item.strip() for item in value.split(",") if item.strip()}


settings = Settings()
# No interactive docs: the service has a single machine client.
# Без інтерактивної документації: у сервісу один машинний клієнт.
app = FastAPI(title="mob_gateway", docs_url=None, redoc_url=None, openapi_url=None)


@dataclass(frozen=True)
class PaymentRequest:
    """A ``check`` or ``pay`` request with validated parameters.

    Запит ``check`` або ``pay`` з перевіреними параметрами.
    """

    command: str
    txn_id: str
    account: str
    amount: Decimal
    pay_type: int
    # Only ``pay`` has it; monobank does not name the time zone.
    # Є лише в ``pay``; часовий пояс monobank не називає.
    txn_date: datetime | None


class RequestError(Exception):
    """A request that must be answered with an error code.

    Запит, на який треба відповісти кодом помилки.
    """

    def __init__(self, result: int, comment: str) -> None:
        """Keep the result code and the comment for the answer.

        Зберігає код результату та коментар для відповіді.
        """
        super().__init__(comment)
        self.result = result
        self.comment = comment


def parse_request(params: Mapping[str, str]) -> PaymentRequest:
    """Validate the query parameters; unknown parameters are ignored.

    Whether the account and the service exist is not checked here.

    Перевіряє параметри запиту; невідомі параметри ігноруються. Чи існують
    рахунок і послуга, тут не перевіряється.
    """
    command = params.get("command", "")
    if command not in ("check", "pay"):
        raise RequestError(RESULT_FATAL_ERROR, "Невідома команда")

    txn_id = params.get("txn_id", "")
    if not TXN_ID_RE.fullmatch(txn_id):
        raise RequestError(RESULT_FATAL_ERROR, "Некоректний txn_id")

    account = params.get("account", "")
    if not (0 < len(account) <= MAX_ACCOUNT_LENGTH and account.isprintable()):
        raise RequestError(RESULT_INVALID_ACCOUNT, "Некоректний рахунок")

    raw_amount = params.get("sum", "")
    if not AMOUNT_RE.fullmatch(raw_amount):
        raise RequestError(RESULT_FATAL_ERROR, "Некоректна сума")
    amount = Decimal(raw_amount)
    if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
        raise RequestError(RESULT_FATAL_ERROR, "Сума поза дозволеними межами")

    pay_type = params.get("pay_type", "")
    if not PAY_TYPE_RE.fullmatch(pay_type):
        raise RequestError(RESULT_FATAL_ERROR, "Некоректний pay_type")

    txn_date = None
    if command == "pay":
        txn_date = _parse_txn_date(params.get("txn_date", ""))

    return PaymentRequest(command, txn_id, account, amount, int(pay_type), txn_date)


def _parse_txn_date(value: str) -> datetime:
    """Read ``YYYYMMDDHHMMSS``.

    Читає ``РРРРММДДГГХХСС``.
    """
    # strptime alone also accepts shorter fields, hence the length check.
    # Сам strptime приймає й коротші поля, тому спершу перевірка довжини.
    if TXN_DATE_RE.fullmatch(value):
        try:
            return datetime.strptime(value, "%Y%m%d%H%M%S")
        except ValueError:
            pass
    raise RequestError(RESULT_FATAL_ERROR, "Некоректний txn_date")


def _xml_response(fields: list[tuple[str, str]]) -> Response:
    """Wrap the fields into ``<response>``.

    Загортає поля в ``<response>``.
    """
    root = ElementTree.Element("response")
    for tag, value in fields:
        ElementTree.SubElement(root, tag).text = value
    body = ElementTree.tostring(root, encoding="UTF-8", xml_declaration=True)
    return Response(content=body, media_type="application/xml")


def build_response(txn_id: str, result: int, comment: str) -> Response:
    """Build the answer to ``check``, also used for errors.

    Формує відповідь на ``check``; також використовується для помилок.
    """
    return _xml_response(
        [("txn_id", txn_id), ("result", str(result)), ("comment", comment)]
    )


def build_pay_response(
    txn_id: str,
    prv_txn: str,
    prv_txn_date: datetime,
    amount: Decimal,
    result: int,
    comment: str,
) -> Response:
    """Build the answer to ``pay``.

    Формує відповідь на ``pay``.
    """
    return _xml_response(
        [
            ("txn_id", txn_id),
            ("prv_txn", prv_txn),
            ("prv_txn_date", prv_txn_date.strftime("%Y-%m-%d %H:%M:%S")),
            ("sum", f"{amount:.2f}"),
            ("result", str(result)),
            ("comment", comment),
        ]
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Tell that the process is alive.

    Повідомляє, що процес працює.
    """
    return {"status": "ok"}


@dataclass(frozen=True)
class Gateway:
    """Everything stored in the database of the gateway.

    Усе, що зберігається в базі шлюзу.
    """

    journal: Journal
    dictionaries: Dictionaries
    services: Services

    @classmethod
    def open(cls, path: str | Path) -> "Gateway":
        """Open (and create) the database at ``path``.

        Відкриває (і створює) базу за адресою ``path``.
        """
        return cls(Journal(path), Dictionaries(path), Services(path))


@lru_cache(maxsize=1)
def get_gateway() -> Gateway:
    """Open the database named in the settings once.

    Один раз відкриває базу з налаштувань.
    """
    return Gateway.open(settings.db_path)


def client_ip(request: Request) -> str:
    """Return the address of the caller.

    ``CF-Connecting-IP`` is believed only when the direct peer is a trusted
    proxy; ``X-Forwarded-For`` is never used, anybody can write it.

    Повертає адресу того, хто звертається. ``CF-Connecting-IP`` береться лише від
    довіреного вузла; ``X-Forwarded-For`` не використовується: його може вписати
    будь-хто.
    """
    peer = request.client.host if request.client else ""
    if peer in _addresses(settings.trusted_proxies):
        return request.headers.get("cf-connecting-ip", "").strip()
    return peer


def require_monobank_ip(request: Request) -> None:
    """Refuse everybody except the addresses of monobank.

    Відмовляє всім, крім адрес monobank.
    """
    if client_ip(request) not in _addresses(settings.monobank_ips):
        raise HTTPException(status_code=403, detail="forbidden")


def check_answer(gateway: Gateway, request: PaymentRequest) -> tuple[int, str]:
    """Return the result code and the comment for a ``check`` request.

    Повертає код результату й коментар для запиту ``check``.
    """
    stored = gateway.journal.get_check(request.txn_id)
    if stored is not None:
        # A repeated txn_id gets the previous answer, whatever else it carries.
        # Повторний txn_id отримує попередню відповідь, що б іще він не містив.
        return stored
    try:
        resolved = gateway.services.resolve(
            request.pay_type, request.account, request.amount
        )
        result: tuple[int, str] = (RESULT_OK, "OK")
        if gateway.dictionaries.synced_at() is None:
            # No copy of DAH yet: that is our problem, not a wrong account.
            # Копії ДАХ ще немає: це наша проблема, а не хибний рахунок.
            return RESULT_TEMPORARY_ERROR, "Довідники ще не завантажено"
        if gateway.dictionaries.find_apartment(resolved.account) is None:
            result = (RESULT_INVALID_ACCOUNT, "Приміщення не знайдено")
    except ServiceError as error:
        result = (error.result, error.comment)
    gateway.journal.save_check(request.txn_id, *result)
    return result


def _xml_txn_id(request: Request) -> str:
    # Echo txn_id only if it is safe to put into XML.
    # txn_id повертається, лише якщо його безпечно вставити в XML.
    txn_id = request.query_params.get("txn_id", "")
    return txn_id if TXN_ID_RE.fullmatch(txn_id) else ""


@app.get("/monobank/", dependencies=[Depends(require_monobank_ip)])
@app.get("/monobank/test/", dependencies=[Depends(require_monobank_ip)])
def monobank(
    request: Request, gateway: Annotated[Gateway, Depends(get_gateway)]
) -> Response:
    """Answer ``check`` and ``pay``; ``pay`` is not implemented yet.

    Відповідає на ``check`` і ``pay``; ``pay`` ще не реалізовано.
    """
    try:
        parsed = parse_request(request.query_params)
    except RequestError as error:
        return build_response(_xml_txn_id(request), error.result, error.comment)
    if parsed.command == "pay":
        return build_response(
            parsed.txn_id, RESULT_TEMPORARY_ERROR, "Сервіс ще не працює"
        )
    try:
        result, comment = check_answer(gateway, parsed)
    except sqlite3.Error as error:
        # Only the type: the message may quote the request.
        # Лише тип: повідомлення може цитувати запит.
        logger.warning("check failed: %s", type(error).__name__)
        result, comment = RESULT_TEMPORARY_ERROR, "Тимчасова помилка"
    return build_response(parsed.txn_id, result, comment)
