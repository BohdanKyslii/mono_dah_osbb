"""Payment gateway between monobank and DAH.

``check`` is answered from the local copy of DAH dictionaries. ``pay`` creates one
money document in DAH per ``txn_id``. When DAH certainly created nothing, the
payment is queued for a file and accepted; when the result is unknown, it is never
sent again and monobank gets code 90. ``/monobank/test/`` never reaches DAH.

Шлюз платежів між monobank і ДАХ. ``check`` відповідає за локальною копією
довідників ДАХ. ``pay`` створює один документ «Надходження коштів» у ДАХ на
``txn_id``. Якщо ДАХ точно нічого не створив, платіж ставиться в чергу для файла й
приймається; якщо результат невідомий, він не надсилається повторно, а банк
отримує код 90. ``/monobank/test/`` до ДАХ не доходить.
"""

import logging
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from xml.etree import ElementTree

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from config import settings
from dah import (
    DahBusyError,
    DahClient,
    DahRejectedError,
    DahUnavailableError,
)
from dictionaries import Dictionaries
from journal import Document, Journal, JournalError, Payment, State
from payers import Payer, Payers
from services import Resolved, ServiceError, Services

logger = logging.getLogger("mob_gateway")

# monobank result code: temporary error, repeat the request later.
# Код monobank: тимчасова помилка, повторити запит пізніше.
RESULT_OK = 0
RESULT_TEMPORARY_ERROR = 1
# The payment is not finished; monobank asks again later.
# Платіж не завершено; monobank запитає знову пізніше.
RESULT_PAYMENT_PENDING = 90
# Fatal errors: monobank does not repeat the request.
# Фатальні помилки: monobank не повторює запит.
RESULT_FATAL_ERROR = 2
RESULT_INVALID_ACCOUNT = 5

# Limits of one payment, UAH, the same for every service.
# Межі одного платежу, грн, однакові для всіх послуг.
MIN_AMOUNT = Decimal("0.01")
MAX_AMOUNT = Decimal("100000")

# ASCII digits only: \d would also accept digits of other scripts.
# Лише ASCII-цифри: \d прийняв би також цифри інших писемностей.
TXN_ID_RE = re.compile(r"[0-9]{1,20}")
AMOUNT_RE = re.compile(r"[0-9]{1,9}(\.[0-9]{1,2})?")
PAY_TYPE_RE = re.compile(r"[0-9]{1,5}")
TXN_DATE_RE = re.compile(r"[0-9]{14}")
MAX_ACCOUNT_LENGTH = 200


def _addresses(value: str) -> set[str]:
    return {item.strip() for item in value.split(",") if item.strip()}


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


# One extra field of the answer to ``check``: (tag, name, value).
# Одне додаткове поле відповіді на ``check``: (тег, ім'я, значення).
Field = tuple[str, str, str]


def build_response(
    txn_id: str, result: int, comment: str, fields: Sequence[Field] = ()
) -> Response:
    """Build the answer to ``check``, also used for errors.

    ``fields`` go between ``result`` and ``comment``, as the protocol shows.

    Формує відповідь на ``check``; також використовується для помилок. ``fields``
    стоять між ``result`` і ``comment``, як у протоколі.
    """
    root = ElementTree.Element("response")
    ElementTree.SubElement(root, "txn_id").text = txn_id
    ElementTree.SubElement(root, "result").text = str(result)
    if fields:
        block = ElementTree.SubElement(root, "fields")
        for tag, name, value in fields:
            ElementTree.SubElement(block, tag, {"name": name}).text = value
    ElementTree.SubElement(root, "comment").text = comment
    body = ElementTree.tostring(root, encoding="UTF-8", xml_declaration=True)
    return Response(content=body, media_type="application/xml")


def balance_text(debt: Decimal) -> str:
    """Return the sum to pay as monobank wants it: a debt is negative.

    ``155.48`` -> ``-155.48``; no debt -> ``0.00``.

    Повертає суму до сплати, як хоче monobank: борг від'ємний. Немає боргу — ``0.00``.
    """
    cents = debt.quantize(Decimal("0.01"))
    return f"-{cents}" if cents > 0 else "0.00"


def payer_fields(payer: Payer, pay_type: int) -> list[Field]:
    """Return the fields for the payer; a field without data is left out.

    The number of a field is fixed by its name: PIB 1, adrs 2, balance 3.

    Повертає поля для платника; поле без даних не додається. Номер поля сталий за
    іменем: PIB 1, adrs 2, balance 3.
    """
    fields: list[Field] = []
    if payer.names:
        fields.append(("field1", "PIB", payer.names))
    if payer.address:
        fields.append(("field2", "adrs", payer.address))
    debt = payer.debt(pay_type)
    if debt is not None:
        fields.append(("field3", "balance", balance_text(debt)))
    return fields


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
    """Everything the gateway works with.

    Усе, з чим працює шлюз.
    """

    journal: Journal
    # The same database, but a separate area: test payments never meet real ones.
    # Та сама база, але окрема область: тестові платежі не стикаються зі справжніми.
    test_journal: Journal
    dictionaries: Dictionaries
    services: Services
    dah: DahClient
    # Names, addresses and debts from the file of the site.
    # Імена, адреси й борги з файла сайту.
    payers: Payers

    @classmethod
    def open(
        cls,
        path: str | Path,
        dah: DahClient | None = None,
        payers: Payers | None = None,
    ) -> "Gateway":
        """Open (and create) the database at ``path``.

        Відкриває (і створює) базу за адресою ``path``.
        """
        return cls(
            Journal(path),
            Journal(path, test=True),
            Dictionaries(path),
            Services(path),
            dah or DahClient(settings.dah_api_url, settings.dah_api_token),
            payers if payers is not None else Payers(settings.payers_path),
        )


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


def _scope(gateway: Gateway, test: bool) -> Journal:
    return gateway.test_journal if test else gateway.journal


def check_answer(
    gateway: Gateway, request: PaymentRequest, test: bool = False
) -> tuple[int, str]:
    """Return the result code and the comment for a ``check`` request.

    Повертає код результату й коментар для запиту ``check``.
    """
    journal = _scope(gateway, test)
    stored = journal.get_check(request.txn_id)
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
    journal.save_check(request.txn_id, *result)
    return result


def check_fields(gateway: Gateway, request: PaymentRequest) -> list[Field]:
    """Return the fields for an accepted ``check``; none if nothing is known.

    Повертає поля для прийнятого ``check``; порожньо, якщо нічого не відомо.
    """
    try:
        resolved = gateway.services.resolve(
            request.pay_type, request.account, request.amount
        )
    except ServiceError:
        return []
    payer = gateway.payers.get(resolved.account)
    return [] if payer is None else payer_fields(payer, request.pay_type)


@dataclass(frozen=True)
class PayAnswer:
    """What monobank is told about a ``pay`` request.

    Що кажуть monobank про запит ``pay``.
    """

    result: int
    comment: str
    # Set when the payment is accepted.
    # Заповнено, коли платіж прийнято.
    payment: Payment | None = None


PENDING = PayAnswer(RESULT_PAYMENT_PENDING, "Проведення платежу не завершено")
TEMPORARY = PayAnswer(RESULT_TEMPORARY_ERROR, "Тимчасова помилка")


def _stored_answer(payment: Payment) -> PayAnswer:
    """Return the answer that follows from the state of a known payment.

    Повертає відповідь, що випливає зі стану відомого платежу.
    """
    if payment.state in (State.DONE, State.QUEUED, State.CANCELLED):
        return PayAnswer(RESULT_OK, "OK", payment)
    if payment.state is State.FAILED:
        return PayAnswer(payment.result or RESULT_FATAL_ERROR, payment.comment or "")
    if payment.state is State.NEW:
        return TEMPORARY
    # SENDING or UNKNOWN: DAH may already have the document.
    # SENDING або UNKNOWN: документ уже міг потрапити в ДАХ.
    return PENDING


@dataclass(frozen=True)
class _Accepted:
    resolved: Resolved
    apartment_id: str
    apartment_number: str


@dataclass(frozen=True)
class _Refused:
    result: int
    comment: str
    # A temporary refusal is not written down: the next request is judged anew.
    # Тимчасова відмова не записується: наступний запит оцінюється наново.
    record: bool = True


def _validate(gateway: Gateway, request: PaymentRequest) -> _Accepted | _Refused:
    try:
        resolved = gateway.services.resolve(
            request.pay_type, request.account, request.amount
        )
    except ServiceError as error:
        return _Refused(error.result, error.comment)
    if gateway.dictionaries.synced_at() is None:
        return _Refused(RESULT_TEMPORARY_ERROR, "Довідники ще не завантажено", False)
    apartment = gateway.dictionaries.find_apartment(resolved.account)
    if apartment is None:
        return _Refused(RESULT_INVALID_ACCOUNT, "Приміщення не знайдено")
    number = apartment.number or resolved.account[3:].lstrip("0")
    return _Accepted(resolved, apartment.id, number)


def _document(request: PaymentRequest, accepted: _Accepted) -> Document:
    """Build the document for DAH; the same request gives the same document.

    Формує документ для ДАХ; той самий запит дає той самий документ.
    """
    service = accepted.resolved.service
    assert request.txn_date is not None
    assert service.flow_item_id is not None
    return Document(
        number=request.txn_id,
        date=request.txn_date.strftime("%Y-%m-%dT%H:%M"),
        comment=service.purpose(accepted.resolved.account, accepted.apartment_number),
        apartment_id=accepted.apartment_id,
        flow_item_id=service.flow_item_id,
    )


def _send(
    gateway: Gateway, journal: Journal, request: PaymentRequest, document: Document
) -> None:
    """Call DAH once and record what is known about the document.

    Раз звертається до ДАХ і записує, що відомо про документ.
    """
    txn_id = request.txn_id
    try:
        document_id = gateway.dah.create_money_document(document, request.amount)
    except DahRejectedError:
        journal.mark_failed(txn_id, RESULT_FATAL_ERROR, "Платіж відхилено ДАХ")
    except DahBusyError as error:
        # DAH asked to repeat later and created nothing: monobank asks again, and
        # the payment is not queued, so it cannot reach DAH twice.
        # ДАХ просить повторити пізніше й нічого не створив: monobank запитає
        # знову, а платіж не ставиться в чергу, тож у ДАХ двічі він не потрапить.
        logger.warning("DAH is busy, payment will be asked again: %s", error)
        journal.release(txn_id)
    except DahUnavailableError as error:
        # DAH certainly created nothing: the accountant loads it from a file.
        # Say so in the log: nobody else would learn that DAH is not receiving.
        # ДАХ точно нічого не створив: бухгалтер завантажить із файла. Пишемо це в
        # лог: інакше ніхто не дізнається, що ДАХ не приймає платежі.
        logger.warning("payment queued, DAH did not take it: %s", error)
        journal.mark_queued(txn_id)
    except Exception as error:  # noqa: BLE001
        # The result is unknown, also after a bug of ours: never send it again.
        # Результат невідомий, у тому числі після нашої помилки: не повторювати.
        logger.warning("DAH call not finished: %s", type(error).__name__)
        journal.mark_unknown(txn_id)
    else:
        journal.mark_done(txn_id, document_id)


def pay_answer(
    gateway: Gateway, request: PaymentRequest, test: bool = False
) -> PayAnswer:
    """Process a ``pay`` request; one ``txn_id`` is sent to DAH at most once.

    Обробляє запит ``pay``; один ``txn_id`` іде в ДАХ щонайбільше раз.
    """
    journal = _scope(gateway, test)
    known = journal.get(request.txn_id)
    if known is not None:
        same = (known.account, known.amount, known.pay_type) == (
            request.account,
            request.amount,
            request.pay_type,
        )
        if not same:
            return PayAnswer(RESULT_FATAL_ERROR, "txn_id уже використано")
        if known.state is not State.NEW:
            return _stored_answer(known)

    verdict = _validate(gateway, request)
    if isinstance(verdict, _Refused) and not verdict.record:
        return PayAnswer(verdict.result, verdict.comment)
    try:
        journal.register(request)
        if isinstance(verdict, _Refused):
            journal.mark_failed(request.txn_id, verdict.result, verdict.comment)
        elif test:
            journal.accept_test(request.txn_id)
        else:
            document = _document(request, verdict)
            if journal.start_sending(request.txn_id, document):
                _send(gateway, journal, request, document)
    except JournalError:
        # Another request finished or took this payment first: read the outcome.
        # Інший запит першим завершив або забрав цей платіж: читаємо результат.
        pass
    payment = journal.get(request.txn_id)
    return TEMPORARY if payment is None else _stored_answer(payment)


def _xml_txn_id(request: Request) -> str:
    # Echo txn_id only if it is safe to put into XML.
    # txn_id повертається, лише якщо його безпечно вставити в XML.
    txn_id = request.query_params.get("txn_id", "")
    return txn_id if TXN_ID_RE.fullmatch(txn_id) else ""


def _handle(request: Request, gateway: Gateway, test: bool) -> Response:
    try:
        parsed = parse_request(request.query_params)
    except RequestError as error:
        return build_response(_xml_txn_id(request), error.result, error.comment)
    fields: list[Field] = []
    try:
        if parsed.command == "pay":
            answer = pay_answer(gateway, parsed, test)
        else:
            result, comment = check_answer(gateway, parsed, test)
            answer = PayAnswer(result, comment)
            if result == RESULT_OK:
                # Fresh on every request: the balance changes, the answer is kept.
                # Щоразу свіжі: баланс змінюється, а відповідь зберігається.
                fields = check_fields(gateway, parsed)
    except sqlite3.Error as error:
        # Only the type: the message may quote the request.
        # Лише тип: повідомлення може цитувати запит.
        logger.warning("database error: %s", type(error).__name__)
        # After a failure of ``pay`` the document may already be in DAH.
        # Після збою ``pay`` документ уже міг потрапити в ДАХ.
        answer = PENDING if parsed.command == "pay" else TEMPORARY
    if parsed.command == "pay" and answer.payment is not None:
        payment = answer.payment
        return build_pay_response(
            parsed.txn_id,
            payment.prv_txn,
            payment.created_at,
            payment.amount,
            answer.result,
            answer.comment,
        )
    return build_response(parsed.txn_id, answer.result, answer.comment, fields)


@app.get("/monobank/", dependencies=[Depends(require_monobank_ip)])
def monobank(
    request: Request, gateway: Annotated[Gateway, Depends(get_gateway)]
) -> Response:
    """Answer ``check`` and ``pay`` of monobank.

    Відповідає на ``check`` і ``pay`` від monobank.
    """
    return _handle(request, gateway, test=False)


@app.get("/monobank/test/", dependencies=[Depends(require_monobank_ip)])
def monobank_test(
    request: Request, gateway: Annotated[Gateway, Depends(get_gateway)]
) -> Response:
    """Like the real point, but ``pay`` is only recorded and never reaches DAH.

    Як справжня точка, але ``pay`` лише записується й до ДАХ не доходить.
    """
    return _handle(request, gateway, test=True)
