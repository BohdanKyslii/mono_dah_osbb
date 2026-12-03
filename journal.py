"""Payment journal in SQLite: one ``txn_id`` is sent to DAH at most once.

States: new → sending → done (→ cancelled) / queued / failed / unknown. Only
:meth:`Journal.start_sending` gives the right to call DAH. A payment left in
``sending`` or ``unknown`` may already be in DAH, so it is never sent again; a
person checks it. ``queued`` is accepted while DAH certainly has nothing.

Журнал платежів у SQLite: один ``txn_id`` надсилається в ДАХ щонайбільше раз.

Стани: new → sending → done / queued / failed / unknown. Право викликати ДАХ дає
лише :meth:`Journal.start_sending`. Платіж, що лишився в ``sending`` чи
``unknown``, міг уже потрапити в ДАХ, тому вдруге не надсилається; його перевіряє
людина. ``queued`` — прийнято, а в ДАХ точно нічого немає.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

# Only for annotations: the application imports this module, not the reverse.
# Лише для анотацій: цей модуль імпортує застосунок, а не навпаки.
if TYPE_CHECKING:
    from mob_gateway import PaymentRequest

# Success, temporary error and unfinished payment: none of them is a failure.
# Успіх, тимчасова помилка та незавершений платіж: жоден не є відмовою.
NOT_FAILURE_RESULTS = (0, 1, 90)
# Codes after which monobank repeats the request: never stored as the answer.
# Коди, після яких monobank повторює запит: як відповідь не зберігаються.
RETRY_RESULTS = (1, 90)
# Short wait for a locked database: monobank allows 7 s for the whole answer.
# Коротке очікування заблокованої бази: на всю відповідь monobank дає 7 с.
LOCK_TIMEOUT = 2.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_id TEXT NOT NULL,
    test INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL
        CHECK (state IN
            ('new', 'sending', 'done', 'queued', 'cancelled', 'failed',
             'unknown')),
    account TEXT NOT NULL,
    amount TEXT NOT NULL,
    pay_type INTEGER NOT NULL,
    txn_date TEXT NOT NULL,
    number TEXT,
    date TEXT,
    comment TEXT,
    apartment_id TEXT,
    flow_item_id TEXT,
    dah_document_id TEXT,
    result INTEGER,
    result_comment TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (txn_id, test)
);
CREATE TABLE IF NOT EXISTS checks (
    txn_id TEXT NOT NULL,
    test INTEGER NOT NULL DEFAULT 0,
    result INTEGER NOT NULL,
    comment TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (txn_id, test)
);
"""


class JournalError(Exception):
    """The requested change would break the rules of the journal.

    Запитана зміна порушила б правила журналу.
    """


class State(StrEnum):
    """State of a payment.

    Стан платежу.
    """

    NEW = "new"
    SENDING = "sending"
    DONE = "done"
    # Accepted, DAH certainly has nothing: the accountant loads it from a file.
    # Прийнято, у ДАХ точно нічого немає: бухгалтер завантажить із файла.
    QUEUED = "queued"
    # The document was deleted in DAH by a person's command; the answer to the
    # bank stays the same.
    # Документ видалено в ДАХ командою людини; відповідь банку не змінюється.
    CANCELLED = "cancelled"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Document:
    """What is sent to DAH; stored first, so the document can be recognised.

    Що надсилається в ДАХ; спершу зберігається, щоб документ можна було впізнати.
    """

    number: str
    date: str
    comment: str
    apartment_id: str
    flow_item_id: str


@dataclass(frozen=True)
class Payment:
    """One row of the journal.

    Один запис журналу.
    """

    # Our payment number for monobank (``prv_txn``).
    # Наш номер платежу для monobank (``prv_txn``).
    prv_txn: str
    txn_id: str
    state: State
    account: str
    amount: Decimal
    pay_type: int
    txn_date: datetime
    document: Document | None
    dah_document_id: str | None
    # The final answer; None while the outcome is open.
    # Остаточна відповідь; None, доки результат не визначено.
    result: int | None
    comment: str | None
    created_at: datetime


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]


def _needs_upgrade(connection: sqlite3.Connection) -> bool:
    """Tell whether the tables were made by an older version of the journal.

    Каже, чи таблиці створено старішою версією журналу.
    """
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'payments'"
    ).fetchone()
    if row is None:
        return False
    # The list of states is part of the table, so a new state needs a new table.
    # Перелік станів є частиною таблиці, тож новий стан потребує нової таблиці.
    return "test" not in _columns(connection, "payments") or "'cancelled'" not in row[0]


def _upgrade_script(connection: sqlite3.Connection) -> str:
    """Return a script that moves the old rows into the new tables.

    Every old row keeps its number, so ``prv_txn`` given to monobank stays valid.
    Everything is done in one transaction.

    Повертає скрипт, що переносить старі записи в нові таблиці. Кожен запис
    зберігає свій номер, тож ``prv_txn``, виданий monobank, лишається чинним.
    Усе виконується однією транзакцією.
    """
    test = "test" if "test" in _columns(connection, "payments") else "0"
    rebuild_checks = "test" not in _columns(connection, "checks")
    script = ["BEGIN IMMEDIATE;", "ALTER TABLE payments RENAME TO payments_old;"]
    if rebuild_checks:
        script.append("ALTER TABLE checks RENAME TO checks_old;")
    script.append(SCHEMA)
    script.append(
        f"""
        INSERT INTO payments (id, txn_id, test, state, account, amount, pay_type,
            txn_date, number, date, comment, apartment_id, flow_item_id,
            dah_document_id, result, result_comment, created_at, updated_at)
        SELECT id, txn_id, {test}, state, account, amount, pay_type, txn_date,
            number, date, comment, apartment_id, flow_item_id, dah_document_id,
            result, result_comment, created_at, updated_at FROM payments_old;
        DROP TABLE payments_old;
        """
    )
    if rebuild_checks:
        script.append(
            """
            INSERT INTO checks (txn_id, test, result, comment, created_at)
            SELECT txn_id, 0, result, comment, created_at FROM checks_old;
            DROP TABLE checks_old;
            """
        )
    script.append("COMMIT;")
    return "\n".join(script)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _payment(row: sqlite3.Row) -> Payment:
    document = None
    if row["number"] is not None:
        document = Document(**{f.name: row[f.name] for f in fields(Document)})
    return Payment(
        prv_txn=str(row["id"]),
        txn_id=row["txn_id"],
        state=State(row["state"]),
        account=row["account"],
        amount=Decimal(row["amount"]),
        pay_type=row["pay_type"],
        txn_date=datetime.fromisoformat(row["txn_date"]),
        document=document,
        dah_document_id=row["dah_document_id"],
        result=row["result"],
        comment=row["result_comment"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class Journal:
    """Access to the journal; safe for several threads and processes.

    Доступ до журналу; безпечний для кількох потоків і процесів.
    """

    def __init__(self, path: str | Path, *, test: bool = False) -> None:
        """Create the database and the tables if they do not exist.

        ``test`` selects the test area: the same database, but its own payments
        and answers, which never meet the real ones.

        Створює базу й таблиці, якщо їх немає. ``test`` обирає тестову область:
        та сама база, але власні платежі й відповіді, які ніколи не змішуються зі
        справжніми.
        """
        self._test = int(test)
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                _upgrade_script(connection) if _needs_upgrade(connection) else SCHEMA
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Autocommit: every statement is atomic and is on disk when it returns.
        # Автокоміт: кожна команда атомарна й після повернення вже на диску.
        connection = sqlite3.connect(
            self._path, timeout=LOCK_TIMEOUT, isolation_level=None
        )
        try:
            connection.row_factory = sqlite3.Row
            # The Pi may lose power at any moment.
            # Raspberry Pi може втратити живлення будь-якої миті.
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        finally:
            connection.close()

    def get(self, txn_id: str) -> Payment | None:
        """Return the payment, or None if there is none.

        Повертає платіж або None, якщо його немає.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM payments WHERE txn_id = ? AND test = ?",
                (txn_id, self._test),
            ).fetchone()
        return None if row is None else _payment(row)

    def payments(self, *states: State) -> list[Payment]:
        """Return the payments in the given states, oldest first.

        Повертає платежі в заданих станах, від найстаріших.
        """
        marks = ", ".join("?" for _ in states)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM payments WHERE test = ? AND state IN ({marks})"
                " ORDER BY id",
                (self._test, *states),
            ).fetchall()
        return [_payment(row) for row in rows]

    def queued(self) -> list[Payment]:
        """Return the accepted payments that DAH does not have, oldest first.

        Повертає прийняті платежі, яких немає в ДАХ, від найстаріших.
        """
        return self.payments(State.QUEUED)

    def register(self, request: "PaymentRequest") -> Payment:
        """Add a ``pay`` request as ``new``, or return the one already stored.

        Raise :class:`JournalError` if ``txn_id`` comes back with another
        account, sum or service.

        Додає запит ``pay`` зі станом ``new`` або повертає вже збережений. Кидає
        :class:`JournalError`, якщо ``txn_id`` повернувся з іншим рахунком,
        сумою чи послугою.
        """
        if request.command != "pay" or request.txn_date is None:
            raise JournalError("only a pay request is a payment")
        now = _now()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO payments (txn_id, test, state, account, amount, pay_type,"
                " txn_date, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (txn_id, test) DO NOTHING",
                (
                    request.txn_id,
                    self._test,
                    State.NEW,
                    request.account,
                    f"{request.amount:.2f}",
                    request.pay_type,
                    request.txn_date.isoformat(),
                    now,
                    now,
                ),
            )
        payment = self.get(request.txn_id)
        assert payment is not None
        stored = (payment.account, payment.amount, payment.pay_type)
        if stored != (request.account, request.amount, request.pay_type):
            raise JournalError("txn_id is already used by another payment")
        return payment

    def _move(
        self,
        txn_id: str,
        sources: tuple[State, ...],
        target: State,
        **values: object,
    ) -> bool:
        # The state is checked and changed by one statement, hence atomically.
        # Column names come only from this module.
        # Стан перевіряється й змінюється однією командою, тобто атомарно.
        # Назви стовпців беруться лише з цього модуля.
        columns = {"state": target, "updated_at": _now()} | values
        assignments = ", ".join(f"{name} = ?" for name in columns)
        marks = ", ".join("?" for _ in sources)
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE payments SET {assignments}"
                f" WHERE txn_id = ? AND test = ? AND state IN ({marks})",
                (*columns.values(), txn_id, self._test, *sources),
            )
        return cursor.rowcount == 1

    def start_sending(self, txn_id: str, document: Document) -> bool:
        """Claim the payment for sending; True only for one caller.

        Захоплює платіж для відправки; True лише для одного з тих, хто викликав.
        """
        return self._move(txn_id, (State.NEW,), State.SENDING, **asdict(document))

    def mark_done(self, txn_id: str, dah_document_id: str) -> None:
        """Record that DAH confirmed the document.

        Записує, що ДАХ підтвердив документ.
        """
        if not self._move(
            txn_id,
            (State.SENDING,),
            State.DONE,
            dah_document_id=dah_document_id,
            result=0,
            result_comment="OK",
        ):
            raise JournalError("only a payment being sent can be done")

    def mark_queued(self, txn_id: str) -> None:
        """Accept the payment for a file: DAH certainly created nothing.

        Приймає платіж для файла: ДАХ точно нічого не створив.
        """
        if not self._move(
            txn_id,
            (State.NEW, State.SENDING),
            State.QUEUED,
            result=0,
            result_comment="OK",
        ):
            raise JournalError("the payment is already finished")

    def accept_test(self, txn_id: str) -> None:
        """Finish a test payment: it is only recorded, DAH is never used.

        Завершує тестовий платіж: його лише записано, ДАХ не використовується.
        """
        if not self._test:
            raise JournalError("only the test area accepts without DAH")
        if not self._move(
            txn_id,
            (State.NEW,),
            State.DONE,
            result=0,
            result_comment="OK",
        ):
            raise JournalError("the payment is already finished")

    def mark_cancelled(self, txn_id: str) -> None:
        """Record that a person deleted the document in DAH.

        Записує, що людина видалила документ у ДАХ.
        """
        if not self._move(txn_id, (State.DONE,), State.CANCELLED):
            raise JournalError("only a done payment can be cancelled")

    def mark_failed(self, txn_id: str, result: int, comment: str) -> None:
        """Record a final refusal: no document was or will be created.

        Записує остаточну відмову: документ не створено й не буде.
        """
        if result in NOT_FAILURE_RESULTS:
            raise JournalError(f"result {result} is not a failure")
        if not self._move(
            txn_id,
            (State.NEW, State.SENDING),
            State.FAILED,
            result=result,
            result_comment=comment,
        ):
            raise JournalError("the payment is already finished")

    def mark_unknown(self, txn_id: str) -> None:
        """Record that it is unknown whether DAH created the document.

        Записує, що невідомо, чи створив ДАХ документ.
        """
        if not self._move(txn_id, (State.SENDING,), State.UNKNOWN):
            raise JournalError("only a payment being sent can become unknown")

    def release(self, txn_id: str) -> None:
        """Return to ``new``; only when DAH certainly created nothing.

        Повертає в ``new``; лише коли ДАХ точно нічого не створив.
        """
        if not self._move(txn_id, (State.SENDING,), State.NEW):
            raise JournalError("only a payment being sent can be released")

    def save_check(self, txn_id: str, result: int, comment: str) -> bool:
        """Keep the first final answer to ``check``; True if it was stored.

        Зберігає першу остаточну відповідь на ``check``; True, якщо записано.
        """
        if result in RETRY_RESULTS:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO checks (txn_id, test, result, comment, created_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (txn_id, test) DO NOTHING",
                (txn_id, self._test, result, comment, _now()),
            )
        return cursor.rowcount == 1

    def get_check(self, txn_id: str) -> tuple[int, str] | None:
        """Return the stored answer to ``check``, if any.

        Повертає збережену відповідь на ``check``, якщо вона є.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT result, comment FROM checks WHERE txn_id = ? AND test = ?",
                (txn_id, self._test),
            ).fetchone()
        return None if row is None else (row["result"], row["comment"])
