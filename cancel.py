"""Delete the DAH document of one payment by a person's command.

``python cancel.py <txn_id>`` shows what would be deleted; ``--yes`` deletes the
document in DAH and marks the payment ``cancelled``. The gateway never does this
by itself. The answer to monobank for this ``txn_id`` does not change.

Видалення документа ДАХ одного платежу за командою людини.

``python cancel.py <txn_id>`` показує, що було б видалено; ``--yes`` видаляє
документ у ДАХ і позначає платіж ``cancelled``. Сам шлюз цього ніколи не робить.
Відповідь monobank для цього ``txn_id`` не змінюється.
"""

import argparse
import sys

from dah import DahError, DahRejectedError, DahUnavailableError
from dictionaries import utf8_output
from journal import State
from mob_gateway import Gateway, settings


def cancel(gateway: Gateway, txn_id: str, confirmed: bool) -> int:
    """Return the exit code: 0 on success or on a harmless preview.

    Повертає код завершення: 0 при успіху або безпечному перегляді.
    """
    payment = gateway.journal.get(txn_id)
    if payment is None:
        print("Такого платежу немає в журналі.", file=sys.stderr)
        return 1
    if payment.state is not State.DONE or not payment.dah_document_id:
        print(
            f"Скасувати можна лише платіж зі станом done, зараз: {payment.state}.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Платіж {txn_id}: сума {payment.amount}, документ ДАХ "
        f"{payment.dah_document_id}."
    )
    if not confirmed:
        print("Нічого не видалено. Додайте --yes, щоб видалити документ у ДАХ.")
        return 0
    try:
        gateway.dah.delete_money_document(payment.dah_document_id)
    except DahRejectedError as error:
        print(f"ДАХ відмовив ({error}). Нічого не змінено.", file=sys.stderr)
        return 1
    except DahUnavailableError as error:
        print(f"ДАХ недоступний ({error}). Нічого не видалено.", file=sys.stderr)
        return 1
    except DahError as error:
        print(
            f"Результат невідомий ({error}). Перевірте документ у ДАХ вручну, "
            "журнал не змінено.",
            file=sys.stderr,
        )
        return 1
    gateway.journal.mark_cancelled(txn_id)
    print("Документ у ДАХ видалено, платіж позначено cancelled.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run :func:`cancel`.

    Розбирає командний рядок і виконує :func:`cancel`.
    """
    utf8_output()
    parser = argparse.ArgumentParser(description="Видалити документ ДАХ платежу")
    parser.add_argument("txn_id")
    parser.add_argument("--yes", action="store_true", help="справді видалити")
    args = parser.parse_args(argv)
    gateway = Gateway.open(settings.db_path)
    try:
        return cancel(gateway, args.txn_id, args.yes)
    finally:
        gateway.dah.close()


if __name__ == "__main__":
    sys.exit(main())
