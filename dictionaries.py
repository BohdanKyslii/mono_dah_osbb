"""Local copy of the DAH dictionaries: premises, flow items, services.

``python dictionaries.py`` reads them from DAH and replaces the copy. It only
reads from DAH. The token comes from the settings (``.env``).

Локальна копія довідників ДАХ: приміщення, статті руху коштів, послуги.

``python dictionaries.py`` читає їх із ДАХ і замінює копію. З ДАХ лише читає.
Токен береться з налаштувань (``.env``).
"""

import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from dah import (
    Apartment,
    DahAccessError,
    DahClient,
    DahError,
    DahUnavailableError,
    FlowItem,
    Service,
    access_hint,
)

# Nobody waits for this command, unlike a request of monobank.
# На цю команду ніхто не чекає, на відміну від запиту monobank.
SYNC_TIMEOUT = httpx.Timeout(30.0)
# The assumed format of a personal account; the summary shows if it holds.
# Припущений формат особового рахунку; підсумок показує, чи він справджується.
ACCOUNT_RE = re.compile(r"160[0-9]{3}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS apartments (
    id TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    number TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS apartments_account ON apartments (account);
CREATE TABLE IF NOT EXISTS flow_items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    accrual_type TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dah_services (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dictionary_sync (
    one INTEGER PRIMARY KEY CHECK (one = 1),
    synced_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Summary:
    """Counts of the last copy; no names or account numbers.

    Кількості в останній копії; без назв і номерів рахунків.
    """

    apartments: int
    flow_items: int
    services: int
    expected_format: int
    without_account: int
    duplicated_accounts: int


class Dictionaries:
    """The copy in SQLite, next to the payment journal.

    Копія в SQLite поруч із журналом платежів.
    """

    def __init__(self, path: str | Path) -> None:
        """Create the tables if they do not exist.

        Створює таблиці, якщо їх немає.
        """
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=2.0, isolation_level=None)
        try:
            yield connection
        finally:
            connection.close()

    def replace(
        self,
        apartments: list[Apartment],
        flow_items: list[FlowItem],
        services: list[Service],
    ) -> None:
        """Replace the whole copy in one transaction: all of it or nothing.

        Замінює всю копію однією транзакцією: або повністю, або ніяк.
        """
        rows = {
            "apartments": [astuple(item) for item in apartments],
            "flow_items": [astuple(item) for item in flow_items],
            "dah_services": [astuple(item) for item in services],
        }
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # An exception leaves COMMIT out, and closing rolls back.
            # Виняток обминає COMMIT, а закриття з'єднання відкочує зміни.
            for table, values in rows.items():
                connection.execute(f"DELETE FROM {table}")
                if values:
                    marks = ", ".join("?" for _ in values[0])
                    connection.executemany(
                        f"INSERT INTO {table} VALUES ({marks})", values
                    )
            connection.execute(
                "INSERT OR REPLACE INTO dictionary_sync VALUES (1, ?)",
                (datetime.now(UTC).isoformat(timespec="seconds"),),
            )
            connection.execute("COMMIT")

    def _rows(self, sql: str, params: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
        with self._connect() as connection:
            return connection.execute(sql, params).fetchall()

    def synced_at(self) -> datetime | None:
        """Time of the last successful copy, or None if there was none.

        Час останньої успішної копії або None, якщо її не було.
        """
        rows = self._rows("SELECT synced_at FROM dictionary_sync")
        return datetime.fromisoformat(rows[0][0]) if rows else None

    def apartments(self) -> list[Apartment]:
        """Return all premises of the copy.

        Повертає всі приміщення з копії.
        """
        return [Apartment(*r) for r in self._rows("SELECT * FROM apartments")]

    def flow_items(self) -> list[FlowItem]:
        """Return all flow items of the copy.

        Повертає всі статті руху коштів із копії.
        """
        return [FlowItem(*r) for r in self._rows("SELECT * FROM flow_items")]

    def services(self) -> list[Service]:
        """Return all DAH services of the copy.

        Повертає всі послуги ДАХ із копії.
        """
        return [Service(*r) for r in self._rows("SELECT * FROM dah_services")]

    def find_apartment(self, account: str) -> Apartment | None:
        """Find premises by the exact account; None if none or several.

        Шукає приміщення за точним рахунком; None, якщо жодного чи кілька.
        """
        if not account:
            return None
        rows = self._rows("SELECT * FROM apartments WHERE account = ?", (account,))
        return Apartment(*rows[0]) if len(rows) == 1 else None


def sync(client: DahClient, store: Dictionaries) -> Summary:
    """Read all dictionaries from DAH, then replace the copy.

    Читає всі довідники з ДАХ і лише потім замінює копію.
    """
    apartments = client.apartments()
    flow_items = client.flow_items()
    services = client.services()
    # An empty answer must not wipe a working copy.
    # Порожня відповідь не має стерти робочу копію.
    if not apartments or not flow_items:
        raise DahUnavailableError("DAH returned an empty dictionary")
    store.replace(apartments, flow_items, services)
    accounts = Counter(item.account for item in apartments if item.account)
    return Summary(
        apartments=len(apartments),
        flow_items=len(flow_items),
        services=len(services),
        expected_format=sum(
            bool(ACCOUNT_RE.fullmatch(item.account)) for item in apartments
        ),
        without_account=sum(not item.account for item in apartments),
        duplicated_accounts=sum(count > 1 for count in accounts.values()),
    )


def utf8_output() -> None:
    """Write Ukrainian text as UTF-8 also when the output is a pipe or a file.

    Пише український текст у UTF-8 і тоді, коли вивід іде в канал чи файл.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def main() -> int:
    """Copy the dictionaries and print counts and flow items.

    Копіює довідники та виводить кількості й статті руху коштів.
    """
    utf8_output()
    # Imported here: the application will import this module itself.
    # Імпорт тут: застосунок сам імпортуватиме цей модуль.
    from mob_gateway import settings

    store = Dictionaries(settings.db_path)
    client = DahClient(
        settings.dah_api_url, settings.dah_api_token, timeout=SYNC_TIMEOUT
    )
    try:
        summary = sync(client, store)
    except DahAccessError as error:
        print(f"ДАХ не дає доступу ({error}). {access_hint(error)}", file=sys.stderr)
        return 1
    except DahError as error:
        print(f"Довідники не оновлено: {error}", file=sys.stderr)
        return 1
    finally:
        client.close()

    print(f"Приміщень: {summary.apartments}")
    print(f"  з рахунком 160NNN: {summary.expected_format}")
    print(f"  без рахунку: {summary.without_account}")
    print(f"  рахунків, що повторюються: {summary.duplicated_accounts}")
    found = "так" if store.find_apartment("160128") else "ні"
    print(f"  тестовий рахунок 160128 знайдено: {found}")
    print(f"Послуг ДАХ: {summary.services}")
    print(f"Статей руху коштів: {summary.flow_items}")
    for item in store.flow_items():
        print(f"  {item.id}  {item.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
