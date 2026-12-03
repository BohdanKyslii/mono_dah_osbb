"""Daily letter for the accountant: a registry in Excel and a file for DAH.

Payments are passed to DAH automatically. The letter lets the accountant check it:

* an Excel registry of every accepted payment since the previous letter, with what
  happened to it (in DAH, not in DAH, to be checked by hand, deleted);
* a dBase file (``<code>_<date>_<number>.dbf``, the format of the Portmone sample)
  with the payments that DAH did not take (state ``queued``); the accountant loads
  it by hand only if DAH misses them. Commission is always 0.

A payment goes into one registry and one file only. If a letter could not be sent,
the next one carries the old and the new payments together. Nothing is sent when
there is nothing to report.

Щоденний лист бухгалтеру: реєстр в Excel і файл для ДАХ.

Платежі передаються в ДАХ автоматично. Лист дає бухгалтеру змогу це перевірити:

* реєстр в Excel усіх прийнятих платежів від попереднього листа зі станом кожного
  (у ДАХ, не в ДАХ, перевірити вручну, видалено);
* файл dBase (``<код>_<дата>_<номер>.dbf``, формат зразка Портмоне) із платежами,
  яких ДАХ не прийняв (стан ``queued``); бухгалтер завантажує його вручну, лише
  якщо ДАХ їх не має. Комісія завжди 0.

Платіж потрапляє лише в один реєстр і один файл. Якщо лист не вдалося надіслати,
наступний несе старі й нові платежі разом. Коли звітувати нема про що, нічого не
надсилається.
"""

import io
import smtplib
import sqlite3
import struct
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from dah import DahClient, DahError
from dictionaries import Dictionaries, utf8_output
from journal import Journal, Payment, State
from mob_gateway import Settings, settings
from services import Services

ENCODING = "cp866"
# name, type, length, decimals: exactly as in the sample file.
# назва, тип, довжина, знаків після коми: точно як у зразку.
FIELDS = (
    ("PAYERIDENT", "C", 50, 0),
    ("FIO", "C", 50, 0),
    ("STREET", "C", 100, 0),
    ("BUILDING", "C", 10, 0),
    ("FLAT", "C", 10, 0),
    ("SERVICECOD", "C", 15, 0),
    ("SUM", "N", 13, 2),
    ("PAY_DATE", "D", 8, 0),
    ("PAY_TIME", "C", 8, 0),
    ("COMMISSION", "N", 8, 2),
)
# The address of the building, as in the sample.
# Адреса будинку, як у зразку.
STREET = "вул. Милославська"
BUILDING = "16"

# What the accountant reads in the registry for every state of a payment.
# Що бухгалтер читає в реєстрі для кожного стану платежу.
STATUS_TEXT = {
    State.DONE: "Передано в ДАХ автоматично",
    State.QUEUED: "НЕ в ДАХ: завантажте файл",
    State.UNKNOWN: "Невідомо, чи є в ДАХ: перевірте вручну",
    State.CANCELLED: "Видалено з ДАХ",
}
# A payment that has been "being sent" for this long is in doubt, not in flight.
# Платіж, що «надсилається» так довго, під сумнівом, а не в дорозі.
STUCK_AFTER = timedelta(hours=1)

BATCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS {table}s (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS {table}_items (
    payment TEXT PRIMARY KEY,
    {table}_id INTEGER NOT NULL REFERENCES {table}s (id)
);
"""


@dataclass(frozen=True)
class Line:
    """One payment as a line of the dBase file.

    Один платіж як рядок файла dBase.
    """

    account: str
    flat: str
    service_code: str
    amount: Decimal
    paid_at: datetime


def _text(value: str, length: int) -> bytes:
    return value.encode(ENCODING, errors="replace")[:length].ljust(length, b" ")


def _number(value: Decimal, length: int, decimals: int) -> bytes:
    text = f"{value:.{decimals}f}"
    if len(text) > length:
        raise ValueError(f"{text} does not fit into {length} characters")
    return text.rjust(length).encode("ascii")


def dbf_bytes(lines: list[Line], created: date) -> bytes:
    """Build the dBase III file.

    Формує файл dBase III.
    """
    header_length = 32 + 32 * len(FIELDS) + 1
    record_length = 1 + sum(length for _, _, length, _ in FIELDS)
    header = struct.pack(
        "<BBBBIHH",
        3,
        created.year - 1900,
        created.month,
        created.day,
        len(lines),
        header_length,
        record_length,
    ).ljust(32, b"\0")
    descriptors = b"".join(
        name.encode("ascii").ljust(11, b"\0")
        + kind.encode("ascii")
        + b"\0" * 4
        + bytes([length, decimals])
        + b"\0" * 14
        for name, kind, length, decimals in FIELDS
    )
    records = b"".join(
        b" "
        + _text(line.account, 50)
        + _text("", 50)
        + _text(STREET, 100)
        + _text(BUILDING, 10)
        + _text(line.flat, 10)
        + _text(line.service_code, 15)
        + _number(line.amount, 13, 2)
        + line.paid_at.strftime("%Y%m%d").encode("ascii")
        + _text(line.paid_at.strftime("%H:%M:%S"), 8)
        + _number(Decimal(0), 8, 2)
        for line in lines
    )
    return header + descriptors + b"\r" + records + b"\x1a"


@dataclass(frozen=True)
class Row:
    """One payment as a row of the Excel registry.

    Один платіж як рядок реєстру в Excel.
    """

    paid_at: datetime
    txn_id: str
    account: str
    flat: str
    service: str
    amount: Decimal
    state: State
    dah_document: str
    phones: str


HEADERS = (
    "Дата",
    "Час",
    "Номер операції",
    "Особовий рахунок",
    "Квартира",
    "Послуга",
    "Сума, грн",
    "Статус",
    "Документ ДАХ",
    "Телефон",
)
WIDTHS = (12, 10, 24, 18, 10, 42, 12, 42, 40, 30)


def xlsx_bytes(rows: list[Row]) -> bytes:
    """Build the Excel registry: the payments and a summary by status.

    Формує реєстр в Excel: платежі та підсумок за статусами.
    """
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Платежі"
    sheet.append(list(HEADERS))
    for index, width in enumerate(WIDTHS):
        sheet.column_dimensions[chr(ord("A") + index)].width = width
    for row in rows:
        sheet.append(
            [
                row.paid_at.strftime("%d.%m.%Y"),
                row.paid_at.strftime("%H:%M:%S"),
                row.txn_id,
                row.account,
                row.flat,
                row.service,
                row.amount,
                STATUS_TEXT[row.state],
                row.dah_document,
                row.phones,
            ]
        )
        sheet.cell(row=sheet.max_row, column=7).number_format = "0.00"
    summary = book.create_sheet("Підсумок")
    summary.append(["Статус", "Платежів", "Сума, грн"])
    summary.column_dimensions["A"].width = 42
    for state, text in STATUS_TEXT.items():
        chosen = [row for row in rows if row.state is state]
        summary.append([text, len(chosen), sum((r.amount for r in chosen), Decimal(0))])
        summary.cell(row=summary.max_row, column=3).number_format = "0.00"
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


@dataclass(frozen=True)
class Batch:
    """A group of payments formed for one file: its number, date and payments.

    Група платежів, сформована для одного файла: номер, дата й платежі.
    """

    number: int
    file_date: date
    payments: tuple[str, ...]

    def file_name(self, code: str, extension: str) -> str:
        """Return ``<code>_<date>_<number>.<extension>``.

        Повертає ``<код>_<дата>_<номер>.<розширення>``.
        """
        return f"{code}_{self.file_date:%Y%m%d}_{self.number}.{extension}"


class Batches:
    """Which payments went into which file; kept in the database of the gateway.

    Одна таблиця на один вид файлів (``export`` — dBase, ``report`` — Excel).

    Які платежі потрапили в який файл; зберігається в базі шлюзу. Одна таблиця на
    один вид файлів (``export`` — dBase, ``report`` — Excel).
    """

    def __init__(self, path: str | Path, kind: str) -> None:
        """Create the tables of this kind if they do not exist.

        Створює таблиці цього виду, якщо їх немає.
        """
        assert kind in ("export", "report")
        self._path = Path(path)
        self._kind = kind
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(BATCH_SCHEMA.format(table=kind))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        finally:
            connection.close()

    def pending(self) -> list[Batch]:
        """Return the files formed but not sent yet.

        Повертає файли, що сформовані, але ще не надіслані.
        """
        kind = self._kind
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT id, file_date FROM {kind}s WHERE sent_at IS NULL ORDER BY id"
            ).fetchall()
            return [
                Batch(
                    number=row[0],
                    file_date=date.fromisoformat(row[1]),
                    payments=tuple(
                        item[0]
                        for item in connection.execute(
                            f"SELECT payment FROM {kind}_items WHERE {kind}_id = ?"
                            " ORDER BY CAST(payment AS INTEGER)",
                            (row[0],),
                        )
                    ),
                )
                for row in rows
            ]

    def taken(self) -> set[str]:
        """Return the numbers of all payments that are already in some file.

        Повертає номери всіх платежів, що вже є в якомусь файлі.
        """
        with self._connect() as connection:
            rows = connection.execute(f"SELECT payment FROM {self._kind}_items")
            return {row[0] for row in rows}

    def add(self, payments: list[str], file_date: date) -> None:
        """Form one file of the new payments together with the unsent old ones.

        A payment can be in one file only. The unsent files disappear: their
        payments move into the new one, so the accountant gets one file.

        Формує один файл із нових платежів разом із неналагодженими старими.
        Платіж може бути лише в одному файлі. Неналагоджені файли зникають: їхні
        платежі переходять у новий, тож бухгалтер отримує один файл.
        """
        if not payments:
            return
        kind = self._kind
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                old = [
                    row[0]
                    for row in connection.execute(
                        f"SELECT id FROM {kind}s WHERE sent_at IS NULL"
                    )
                ]
                number = connection.execute(
                    f"INSERT INTO {kind}s (file_date, created_at) VALUES (?, ?)",
                    (file_date.isoformat(), now),
                ).lastrowid
                connection.executemany(
                    f"INSERT INTO {kind}_items (payment, {kind}_id) VALUES (?, ?)",
                    [(payment, number) for payment in payments],
                )
                for identifier in old:
                    connection.execute(
                        f"UPDATE {kind}_items SET {kind}_id = ? WHERE {kind}_id = ?",
                        (number, identifier),
                    )
                    connection.execute(
                        f"DELETE FROM {kind}s WHERE id = ?", (identifier,)
                    )
            except sqlite3.Error:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")

    def mark_sent(self, number: int) -> None:
        """Record that the file was sent.

        Записує, що файл надіслано.
        """
        with self._connect() as connection:
            connection.execute(
                f"UPDATE {self._kind}s SET sent_at = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), number),
            )


def _flat(account: str, apartment_number: str) -> str:
    return apartment_number or account[3:].lstrip("0")


def _lines(
    payments: dict[str, Payment], batch: Batch, dictionaries: Dictionaries
) -> list[Line]:
    lines = []
    for number in batch.payments:
        payment = payments.get(number)
        if payment is None:  # no longer waiting for a file: nothing to load
            continue
        apartment = dictionaries.find_apartment(payment.account)
        lines.append(
            Line(
                account=payment.account,
                flat=_flat(payment.account, apartment.number if apartment else ""),
                service_code=str(payment.pay_type),
                amount=payment.amount,
                paid_at=payment.txn_date,
            )
        )
    return lines


def _rows(
    payments: dict[str, Payment],
    batch: Batch,
    dictionaries: Dictionaries,
    services: Services,
    phones: dict[str, list[str]],
) -> list[Row]:
    rows = []
    for number in batch.payments:
        payment = payments.get(number)
        if payment is None:
            continue
        apartment = dictionaries.find_apartment(payment.account)
        service = services.get(payment.pay_type)
        # The state "being sent" this long ago is the same as "unknown".
        # Стан «надсилається» так давно — це те саме, що «невідомо».
        state = State.UNKNOWN if payment.state is State.SENDING else payment.state
        rows.append(
            Row(
                paid_at=payment.txn_date,
                txn_id=payment.txn_id,
                account=payment.account,
                flat=_flat(payment.account, apartment.number if apartment else ""),
                service=service.name if service else str(payment.pay_type),
                amount=payment.amount,
                state=state,
                dah_document=payment.dah_document_id or "",
                phones=", ".join(phones.get(apartment.id, [])) if apartment else "",
            )
        )
    return rows


def _message(
    config: Settings,
    today: date,
    attachments: dict[str, bytes],
    rows: list[Row],
    lines: list[Line],
    phones_known: bool,
) -> EmailMessage:
    message = EmailMessage()
    message["From"] = config.registry_from
    message["To"] = config.registry_to
    message["Subject"] = f"Платежі monobank за {today:%d.%m.%Y}"
    parts = [f"Реєстр платежів, прийнятих від попереднього листа: {len(rows)}."]
    for state, text in STATUS_TEXT.items():
        chosen = [row for row in rows if row.state is state]
        if chosen:
            total = sum((row.amount for row in chosen), Decimal(0))
            parts.append(f"  {text}: {len(chosen)}, {total:.2f} грн")
    if lines:
        parts.append(
            f"Файл .dbf містить {len(lines)} платежів, яких немає в ДАХ. Завантажте "
            "його в ДАХ вручну, лише якщо в ДАХ цих платежів справді немає."
        )
    if rows and not phones_known:
        parts.append("Телефони з ДАХ зараз недоступні, колонку «Телефон» не заповнено.")
    message.set_content("\n".join(parts))
    for name, content in attachments.items():
        message.add_attachment(
            content, maintype="application", subtype="octet-stream", filename=name
        )
    return message


def smtp_connection(config: Settings) -> smtplib.SMTP:
    """Connect: TLS at once on port 465, otherwise STARTTLS.

    З'єднується: TLS одразу на порту 465, інакше STARTTLS.
    """
    if config.smtp_port == 465:
        return smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=30)
    connection = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=30)
    connection.starttls()
    return connection


def missing_settings(config: Settings) -> list[str]:
    """Return the names of the variables that must be filled but are not.

    Повертає назви змінних, які треба заповнити, але вони порожні.
    """
    required = {
        "SMTP_HOST": config.smtp_host,
        "REGISTRY_FROM": config.registry_from,
        "REGISTRY_TO": config.registry_to,
        "REGISTRY_EDRPOU": config.registry_edrpou,
    }
    return [name for name, value in required.items() if not value.strip()]


def fetch_phones(config: Settings) -> dict[str, list[str]] | None:
    """Return phones by premises from DAH, or None when DAH does not answer.

    Names are not in the open API, and nothing from DAH is stored here.

    Повертає телефони за приміщеннями з ДАХ або None, коли ДАХ не відповідає.
    Імен у відкритому API немає, і нічого з ДАХ тут не зберігається.
    """
    client = DahClient(config.dah_api_url, config.dah_api_token)
    try:
        tenants = client.tenants()
    except DahError:
        return None
    finally:
        client.close()
    phones: dict[str, set[str]] = {}
    for tenant in tenants:
        for apartment_id in tenant.apartment_ids:
            phones.setdefault(apartment_id, set()).add(tenant.phone)
    return {key: sorted(value) for key, value in phones.items()}


def run(
    journal: Journal,
    dictionaries: Dictionaries,
    services: Services,
    exports: Batches,
    reports: Batches,
    config: Settings,
    today: date,
    connect: Callable[[Settings], Any] | None = None,
    phones: Callable[[], dict[str, list[str]] | None] = lambda: None,
) -> list[str]:
    """Send the letter if there is anything to report; return the file names.

    Надсилає лист, якщо є про що звітувати; повертає назви файлів.
    """
    connect = connect or smtp_connection
    queued = {payment.prv_txn: payment for payment in journal.queued()}
    reportable = {
        payment.prv_txn: payment
        for payment in journal.payments(
            State.DONE, State.QUEUED, State.UNKNOWN, State.CANCELLED
        )
    }
    stuck = datetime.now(UTC) - STUCK_AFTER
    reportable.update(
        {
            payment.prv_txn: payment
            for payment in journal.payments(State.SENDING)
            if payment.created_at < stuck
        }
    )
    exports.add([n for n in queued if n not in exports.taken()], today)
    reports.add(sorted(set(reportable) - reports.taken(), key=int), today)
    pending_export = exports.pending()
    pending_report = reports.pending()
    if not pending_export and not pending_report:
        return []

    code = config.registry_edrpou
    attachments: dict[str, bytes] = {}
    rows: list[Row] = []
    lines: list[Line] = []
    found = phones() if pending_report else None
    for batch in pending_report:
        rows += _rows(reportable, batch, dictionaries, services, found or {})
        name = batch.file_name(code, "xlsx")
        attachments[name] = xlsx_bytes(rows)
    for batch in pending_export:
        lines += _lines(queued, batch, dictionaries)
        name = batch.file_name(code, "dbf")
        attachments[name] = dbf_bytes(lines, batch.file_date)
    with connect(config) as server:
        if config.smtp_user:
            server.login(config.smtp_user, config.smtp_password.get_secret_value())
        server.send_message(
            _message(config, today, attachments, rows, lines, found is not None)
        )
    for batch in pending_report:
        reports.mark_sent(batch.number)
    for batch in pending_export:
        exports.mark_sent(batch.number)
    return list(attachments)


def main() -> int:
    """Send the letter; exit code 1 on a mistake of the settings or of the mail.

    Надсилає лист; код 1 при помилці налаштувань чи пошти.
    """
    utf8_output()
    missing = missing_settings(settings)
    if missing:
        print("Не заповнено в .env: " + ", ".join(missing), file=sys.stderr)
        return 1
    path = settings.db_path
    try:
        names = run(
            Journal(path),
            Dictionaries(path),
            Services(path),
            Batches(path, "export"),
            Batches(path, "report"),
            settings,
            date.today(),
            phones=lambda: fetch_phones(settings),
        )
    except (OSError, smtplib.SMTPException) as error:
        print(f"Пошту не надіслано ({type(error).__name__}).", file=sys.stderr)
        return 1
    if not names:
        print("Нових платежів немає, лист не надсилався.")
    else:
        print(f"Надіслано файлів: {len(names)}" + "".join(f"\n  {n}" for n in names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
