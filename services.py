"""The five services of the gateway and their link to DAH cash flow items.

The names, limits and account formats are fixed by the agreement with monobank
(see ``docs/questions.md``). The only thing stored in the database is the link
of a service to a flow item of DAH; until it is set, the service accepts no
money.

``python services.py`` shows the services, ``link <pay_type> <flow_item_id>`` and
``unlink <pay_type>`` change the link.

П'ять послуг шлюзу та їхній зв'язок зі статтями руху коштів ДАХ.

Назви, межі й формати рахунку зафіксовані домовленістю з monobank (див.
``docs/questions.md``). У базі зберігається лише зв'язок послуги зі статтею ДАХ;
доки його немає, послуга не приймає гроші.

``python services.py`` показує послуги, ``link <pay_type> <flow_item_id>`` і
``unlink <pay_type>`` змінюють зв'язок.
"""

import re
import sqlite3
import sys
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

# Result codes of monobank, the same as in the protocol document.
# Коди результату monobank, ті самі, що в документі протоколу.
RESULT_FATAL_ERROR = 2
RESULT_INVALID_ACCOUNT = 5
RESULT_PAYMENTS_FORBIDDEN = 7

MIN_AMOUNT = Decimal("1")
MAX_AMOUNT = Decimal("100000")
# ASCII digits only; 000 is not a premises number.
# Лише ASCII-цифри; 000 не є номером приміщення.
FULL_ACCOUNT_RE = re.compile(r"160(?!000)[0-9]{3}")
SHORT_ACCOUNT_RE = re.compile(r"(?!000)[0-9]{3}")
ACCOUNT_PREFIX = "160"

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    pay_type INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    min_amount TEXT NOT NULL,
    max_amount TEXT NOT NULL,
    short_account INTEGER NOT NULL,
    flow_item_id TEXT
);
"""


@dataclass(frozen=True)
class Definition:
    """What is agreed with monobank about one service.

    Що погоджено з monobank про одну послугу.
    """

    pay_type: int
    name: str
    purpose: str
    short_account: bool = False


# ``{account}`` is the personal account, ``{apartment}`` the premises number.
# ``{account}`` — особовий рахунок, ``{apartment}`` — номер приміщення.
DEFINITIONS = (
    Definition(
        1,
        "Внески на утримання будинку (квартплата)",
        'Оплата внесків ОСББ "М16", о/р: {account}',
    ),
    Definition(
        2,
        "Внесок на розвиток ОСББ",
        "Разовий внесок на розвиток ОСББ, кв. {apartment}",
        short_account=True,
    ),
    Definition(
        3,
        "Додатковий внесок (комірка)",
        "Додатковий внесок (комірка), кв. {apartment}",
    ),
    Definition(
        4,
        "Відшкодування витрат на пальне",
        "Відшкодування витрат на пальне, кв. {apartment}",
    ),
    Definition(
        5,
        "Перерозподіл витрат на СБЖ",
        "Перерозподіл витрат на СБЖ, кв. {apartment}",
    ),
)


class ServiceError(Exception):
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


@dataclass(frozen=True)
class Service:
    """A service with its link to DAH.

    Послуга зі зв'язком із ДАХ.
    """

    pay_type: int
    name: str
    purpose_template: str
    min_amount: Decimal
    max_amount: Decimal
    short_account: bool
    flow_item_id: str | None

    def purpose(self, account: str, apartment: str) -> str:
        """Return the purpose of payment, the base of the DAH comment.

        Повертає призначення платежу, основу коментаря в ДАХ.
        """
        return self.purpose_template.format(account=account, apartment=apartment)


@dataclass(frozen=True)
class Resolved:
    """A service that accepts the request, and the personal account.

    Послуга, що приймає запит, і особовий рахунок.
    """

    service: Service
    account: str


def _service(row: tuple[object, ...]) -> Service:
    pay_type, name, purpose, low, high, short, flow_item_id = row
    return Service(
        pay_type=int(str(pay_type)),
        name=str(name),
        purpose_template=str(purpose),
        min_amount=Decimal(str(low)),
        max_amount=Decimal(str(high)),
        short_account=bool(short),
        flow_item_id=None if flow_item_id is None else str(flow_item_id),
    )


class Services:
    """The services in SQLite, next to the payment journal.

    Послуги в SQLite, поруч із журналом платежів.
    """

    def __init__(self, path: str | Path) -> None:
        """Create the table; refresh the agreed fields, keep the links.

        Створює таблицю; оновлює погоджені поля, зв'язки лишає.
        """
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
            for item in DEFINITIONS:
                connection.execute(
                    "INSERT INTO services (pay_type, name, purpose, min_amount,"
                    " max_amount, short_account) VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (pay_type) DO UPDATE SET name = excluded.name,"
                    " purpose = excluded.purpose, min_amount = excluded.min_amount,"
                    " max_amount = excluded.max_amount,"
                    " short_account = excluded.short_account",
                    (
                        item.pay_type,
                        item.name,
                        item.purpose,
                        str(MIN_AMOUNT),
                        str(MAX_AMOUNT),
                        int(item.short_account),
                    ),
                )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=2.0, isolation_level=None)
        try:
            yield connection
        finally:
            connection.close()

    def all(self) -> list[Service]:
        """Return all services ordered by ``pay_type``.

        Повертає всі послуги за порядком ``pay_type``.
        """
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM services ORDER BY pay_type")
            return [_service(row) for row in rows.fetchall()]

    def get(self, pay_type: int) -> Service | None:
        """Return the service, or None if there is none.

        Повертає послугу або None, якщо її немає.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM services WHERE pay_type = ?", (pay_type,)
            ).fetchone()
        return None if row is None else _service(row)

    def link(self, pay_type: int, flow_item_id: str, known: Collection[str]) -> None:
        """Link the service to a flow item; ``known`` are the ids in DAH.

        Зв'язує послугу зі статтею; ``known`` — id статей, що є в ДАХ.
        """
        if flow_item_id not in known:
            raise ServiceError(RESULT_FATAL_ERROR, "Невідома стаття руху коштів")
        if not self._set_link(pay_type, flow_item_id):
            raise ServiceError(RESULT_FATAL_ERROR, "Невідома послуга")

    def unlink(self, pay_type: int) -> None:
        """Remove the link; the service stops accepting money.

        Прибирає зв'язок; послуга перестає приймати гроші.
        """
        if not self._set_link(pay_type, None):
            raise ServiceError(RESULT_FATAL_ERROR, "Невідома послуга")

    def _set_link(self, pay_type: int, flow_item_id: str | None) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE services SET flow_item_id = ? WHERE pay_type = ?",
                (flow_item_id, pay_type),
            )
        return cursor.rowcount == 1

    def resolve(self, pay_type: int, account: str, amount: Decimal) -> Resolved:
        """Check that the service accepts this account and sum.

        Raise :class:`ServiceError` with the code for monobank otherwise.
        Whether the premises exist is not checked here.

        Перевіряє, що послуга приймає цей рахунок і суму; інакше кидає
        :class:`ServiceError` з кодом для monobank. Чи існує приміщення, тут не
        перевіряється.
        """
        service = self.get(pay_type)
        if service is None:
            raise ServiceError(RESULT_FATAL_ERROR, "Невідома послуга")
        number = _account_number(service, account)
        if number is None:
            raise ServiceError(RESULT_INVALID_ACCOUNT, "Некоректний рахунок")
        if service.flow_item_id is None:
            raise ServiceError(
                RESULT_PAYMENTS_FORBIDDEN, "Прийом платежів за цією послугою вимкнено"
            )
        if not service.min_amount <= amount <= service.max_amount:
            raise ServiceError(RESULT_FATAL_ERROR, "Сума поза дозволеними межами")
        return Resolved(service, number)


def _account_number(service: Service, account: str) -> str | None:
    if FULL_ACCOUNT_RE.fullmatch(account):
        return account
    if service.short_account and SHORT_ACCOUNT_RE.fullmatch(account):
        return ACCOUNT_PREFIX + account
    return None


def _describe(store: Services, flow_names: dict[str, str]) -> None:
    for service in store.all():
        if service.flow_item_id is None:
            link = "не зв'язано"
        else:
            name = flow_names.get(service.flow_item_id, "немає в копії довідників")
            link = f"{service.flow_item_id} ({name})"
        print(f"{service.pay_type}  {service.name}: {link}")


def main(argv: list[str] | None = None) -> int:
    """Show the services, or link and unlink one of them.

    Показує послуги або зв'язує чи розв'язує одну з них.
    """
    # Imported here: the application will import this module itself.
    # Імпорт тут: застосунок сам імпортуватиме цей модуль.
    from dictionaries import Dictionaries, utf8_output
    from mob_gateway import settings

    utf8_output()

    args = sys.argv[1:] if argv is None else argv
    store = Services(settings.db_path)
    flow_names = {
        item.id: item.name for item in Dictionaries(settings.db_path).flow_items()
    }
    try:
        if not args:
            _describe(store, flow_names)
        elif args[0] == "link" and len(args) == 3:
            store.link(int(args[1]), args[2], known=flow_names)
            _describe(store, flow_names)
        elif args[0] == "unlink" and len(args) == 2:
            store.unlink(int(args[1]))
            _describe(store, flow_names)
        else:
            print(
                "Використання: python services.py [link <pay_type> <flow_item_id>"
                " | unlink <pay_type>]",
                file=sys.stderr,
            )
            return 1
    except ValueError:
        print("pay_type має бути числом.", file=sys.stderr)
        return 1
    except ServiceError as error:
        hint = ""
        if not flow_names:
            hint = " Спершу виконайте python dictionaries.py."
        print(f"{error.comment}.{hint}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
