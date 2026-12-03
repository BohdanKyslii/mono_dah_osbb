"""File with the payments for the site: ``payments.json``, version 1.

The gateway writes it every minute; the site mounts the directory read-only and
shows the payments on its own page. One direction only, no network, no names and
no phones: the file holds the account, the premises, the service, the sum and what
happened to the payment. Test payments and refused ones are not in it.

Файл із платежами для сайту: ``payments.json``, версія 1.

Шлюз записує його щохвилини; сайт монтує каталог лише для читання й показує
платежі на власній сторінці. Лише в один бік, без мережі, без імен і телефонів:
у файлі рахунок, приміщення, послуга, сума й що сталося з платежем. Тестових і
відхилених платежів у ньому немає.
"""

import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dictionaries import Dictionaries, utf8_output
from journal import Journal, Payment, State
from mob_gateway import settings
from services import Services

VERSION = 1
# What the site is told about the state of a payment.
# Що сайту кажуть про стан платежу.
STATUS = {
    State.DONE: "in_dah",
    State.QUEUED: "not_in_dah",
    State.UNKNOWN: "unknown",
    State.CANCELLED: "cancelled",
}
# A payment "being sent" this long ago is in doubt, not in flight.
# Платіж, що «надсилається» так довго, під сумнівом, а не в дорозі.
STUCK_AFTER = timedelta(hours=1)


def _flat(payment: Payment, dictionaries: Dictionaries) -> str:
    apartment = dictionaries.find_apartment(payment.account)
    return (apartment.number if apartment else "") or payment.account[3:].lstrip("0")


def build(
    journal: Journal,
    dictionaries: Dictionaries,
    services: Services,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return the content of the file.

    Повертає вміст файла.
    """
    now = now or datetime.now(UTC)
    names = {service.pay_type: service.name for service in services.all()}
    stuck = now - STUCK_AFTER
    chosen = list(journal.payments(*STATUS))
    chosen += [p for p in journal.payments(State.SENDING) if p.created_at < stuck]
    chosen.sort(key=lambda payment: int(payment.prv_txn))
    payments = [
        {
            "number": payment.prv_txn,
            "txn_id": payment.txn_id,
            "paid_at": payment.txn_date.isoformat(timespec="seconds"),
            "accepted_at": payment.created_at.isoformat(timespec="seconds"),
            "account": payment.account,
            "flat": _flat(payment, dictionaries),
            "pay_type": payment.pay_type,
            "service": names.get(payment.pay_type, str(payment.pay_type)),
            "amount": f"{payment.amount:.2f}",
            "status": STATUS.get(payment.state, "unknown"),
            "dah_document": payment.dah_document_id,
        }
        for payment in chosen
    ]
    return {
        "version": VERSION,
        "generated_at": now.isoformat(timespec="seconds"),
        "count": len(payments),
        "services": [
            {"pay_type": pay_type, "name": name} for pay_type, name in names.items()
        ],
        "payments": payments,
    }


def write(path: str | Path, content: dict[str, Any]) -> None:
    """Replace the file at once: a reader sees the old or the new one, never half.

    Заміняє файл одразу: читач бачить старий або новий, ніколи наполовину.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".payments-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(content, stream, ensure_ascii=False, indent=1)
            stream.write("\n")
        os.chmod(temporary, 0o640)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main() -> int:
    """Write the file; exit code 1 if it could not be written.

    Записує файл; код 1, якщо записати не вдалося.
    """
    utf8_output()
    path = settings.db_path
    try:
        content = build(Journal(path), Dictionaries(path), Services(path))
        write(settings.site_export_path, content)
    except OSError as error:
        print(f"Файл для сайту не записано ({type(error).__name__}).", file=sys.stderr)
        return 1
    print(f"Записано платежів: {content['count']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
