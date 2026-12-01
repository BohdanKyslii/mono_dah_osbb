"""File of payments for the accountant, sent by e-mail every day.

Payments that DAH did not take (state ``queued``) are written to a dBase file in
the format the accountant already imports (``<code>_<date>_<number>.dbf``, the
sample of Portmone). Every payment goes into one file only; a file that could not
be sent is sent again under the same name and number. Commission is always 0.

Файл платежів для бухгалтера, який щодня надсилається поштою.

Платежі, яких не прийняв ДАХ (стан ``queued``), записуються у файл dBase у
форматі, який бухгалтер уже завантажує (``<код>_<дата>_<номер>.dbf``, зразок
Портмоне). Кожен платіж потрапляє лише в один файл; файл, який не вдалося
надіслати, надсилається знову з тією самою назвою й номером. Комісія завжди 0.
"""

import smtplib
import sqlite3
import struct
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from dictionaries import Dictionaries, utf8_output
from journal import Journal, Payment
from mob_gateway import Settings, settings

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

SCHEMA = """
CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS export_items (
    payment TEXT PRIMARY KEY,
    export_id INTEGER NOT NULL REFERENCES exports (id)
);
"""


@dataclass(frozen=True)
class Line:
    """One payment as a line of the file.

    Один платіж як рядок файла.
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
class Export:
    """A file that has been formed: its number, date and payments.

    Сформований файл: його номер, дата й платежі.
    """

    number: int
    file_date: date
    payments: tuple[str, ...]
    sent: bool

    def file_name(self, code: str) -> str:
        """Return ``<code>_<date>_<number>.dbf``.

        Повертає ``<код>_<дата>_<номер>.dbf``.
        """
        return f"{code}_{self.file_date:%Y%m%d}_{self.number}.dbf"


class Exports:
    """Which payments went into which file; in the database of the gateway.

    Які платежі потрапили в який файл; у базі шлюзу.
    """

    def __init__(self, path: str | Path) -> None:
        """Create the tables if they do not exist.

        Створює таблиці, якщо їх немає.
        """
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        finally:
            connection.close()

    def _exports(self, where: str) -> list[Export]:
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT id, file_date, sent_at FROM exports {where} ORDER BY id"
            ).fetchall()
            return [
                Export(
                    number=row[0],
                    file_date=date.fromisoformat(row[1]),
                    payments=tuple(
                        item[0]
                        for item in connection.execute(
                            "SELECT payment FROM export_items WHERE export_id = ?"
                            " ORDER BY CAST(payment AS INTEGER)",
                            (row[0],),
                        )
                    ),
                    sent=row[2] is not None,
                )
                for row in rows
            ]

    def pending(self) -> list[Export]:
        """Return the files formed but not sent yet.

        Повертає файли, що сформовані, але ще не надіслані.
        """
        return self._exports("WHERE sent_at IS NULL")

    def taken(self) -> set[str]:
        """Return the numbers of all payments that are already in some file.

        Повертає номери всіх платежів, що вже є в якомусь файлі.
        """
        with self._connect() as connection:
            return {
                row[0] for row in connection.execute("SELECT payment FROM export_items")
            }

    def allocate(self, payments: list[str], file_date: date) -> Export:
        """Put the payments into a new file; a payment can be in one file only.

        Кладе платежі в новий файл; платіж може бути лише в одному файлі.
        """
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "INSERT INTO exports (file_date, created_at) VALUES (?, ?)",
                    (file_date.isoformat(), now),
                )
                number = cursor.lastrowid
                connection.executemany(
                    "INSERT INTO export_items (payment, export_id) VALUES (?, ?)",
                    [(payment, number) for payment in payments],
                )
            except sqlite3.Error:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")
        assert number is not None
        return Export(number, file_date, tuple(payments), sent=False)

    def mark_sent(self, number: int) -> None:
        """Record that the file was sent.

        Записує, що файл надіслано.
        """
        with self._connect() as connection:
            connection.execute(
                "UPDATE exports SET sent_at = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), number),
            )


def _lines(
    payments: dict[str, Payment], export: Export, dictionaries: Dictionaries
) -> list[Line]:
    lines = []
    for number in export.payments:
        payment = payments[number]
        apartment = dictionaries.find_apartment(payment.account)
        flat = (apartment.number if apartment else "") or payment.account[3:].lstrip(
            "0"
        )
        lines.append(
            Line(
                account=payment.account,
                flat=flat,
                service_code=str(payment.pay_type),
                amount=payment.amount,
                paid_at=payment.txn_date,
            )
        )
    return lines


def _message(
    config: Settings, name: str, content: bytes, lines: list[Line]
) -> EmailMessage:
    total = sum((line.amount for line in lines), Decimal(0))
    message = EmailMessage()
    message["From"] = config.registry_from
    message["To"] = config.registry_to
    message["Subject"] = f"Платежі monobank: {name}"
    message.set_content(
        f"Файл платежів для завантаження в ДАХ: {name}.\n"
        f"Платежів: {len(lines)}, сума: {total:.2f} грн."
    )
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


def run(
    journal: Journal,
    dictionaries: Dictionaries,
    exports: Exports,
    config: Settings,
    today: date,
    connect: Callable[[Settings], Any] = smtp_connection,
) -> list[str]:
    """Send the files that were not sent, then a new one; return their names.

    Надсилає файли, що не були надіслані, потім новий; повертає їхні назви.
    """
    queued = {payment.prv_txn: payment for payment in journal.queued()}
    taken = exports.taken()
    new = [number for number in queued if number not in taken]
    if new:
        exports.allocate(new, today)
    sent = []
    for export in exports.pending():
        lines = _lines(queued, export, dictionaries)
        name = export.file_name(config.registry_edrpou)
        content = dbf_bytes(lines, export.file_date)
        with connect(config) as server:
            if config.smtp_user:
                server.login(config.smtp_user, config.smtp_password.get_secret_value())
            server.send_message(_message(config, name, content, lines))
        exports.mark_sent(export.number)
        sent.append(name)
    return sent


def main() -> int:
    """Send the file of payments; exit code 1 on a mistake of the settings or mail.

    Надсилає файл платежів; код 1 при помилці налаштувань чи пошти.
    """
    utf8_output()
    missing = missing_settings(settings)
    if missing:
        print("Не заповнено в .env: " + ", ".join(missing), file=sys.stderr)
        return 1
    journal = Journal(settings.db_path)
    try:
        names = run(
            journal,
            Dictionaries(settings.db_path),
            Exports(settings.db_path),
            settings,
            date.today(),
        )
    except (OSError, smtplib.SMTPException) as error:
        print(f"Пошту не надіслано ({type(error).__name__}).", file=sys.stderr)
        return 1
    print(f"Надіслано файлів: {len(names)}" + "".join(f"\n  {name}" for name in names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
