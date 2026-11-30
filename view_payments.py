"""Console view of the payment journal. Not implemented yet.

Консольний перегляд журналу платежів. Ще не реалізовано.
"""

import sys


def main() -> int:
    """Report that there is nothing to show yet.

    Повідомляє, що показувати ще нічого.
    """
    print("Журнал платежів ще не реалізовано.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
