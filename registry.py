"""Daily payment registry for monobank. Not implemented yet.

Щоденний реєстр платежів для monobank. Ще не реалізовано.
"""

import sys


def main() -> int:
    """Fail loudly, so that a timer never looks successful without a registry.

    Завершується помилкою, щоб таймер не виглядав успішним без реєстру.
    """
    print("Формування реєстру ще не реалізовано.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
