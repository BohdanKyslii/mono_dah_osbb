# mob_gateway

Шлюз платежів: monobank приймає гроші, ДАХ веде нарахування та взаєморозрахунки.

**Стан: у розробці.** `check` працює за локальною копією довідників ДАХ, `pay`
створює документ «Надходження коштів» у ДАХ (`/monobank/` і `/monobank/test/`, лише
з адрес monobank). Тестова точка `pay` лише записує в журнал і до ДАХ не звертається.
Реального платежу в ДАХ ще не було.

## Запуск локально

```powershell
uv venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
Copy-Item .env.example .env
.venv\Scripts\pre-commit install
.venv\Scripts\python -m uvicorn mob_gateway:app --port 8010
```

Перевірка: http://127.0.0.1:8010/health

## Довідники ДАХ

Впишіть `DAH_API_TOKEN` у `.env` і виконайте (лише читає з ДАХ):

```powershell
.venv\Scripts\python dictionaries.py
```

Зв'язок послуги зі статтею ДАХ (до зв'язку послуга не приймає гроші):

```powershell
.venv\Scripts\python services.py
.venv\Scripts\python services.py link 1 <id статті з dictionaries.py>
```

Видалення документа платежу в ДАХ (лише вручну, без `--yes` лише показує):

```powershell
.venv\Scripts\python cancel.py <txn_id>
.venv\Scripts\python cancel.py <txn_id> --yes
```

Щоденний лист бухгалтеру (реєстр Excel усіх платежів і файл для тих, яких немає в ДАХ):

```powershell
.venv\Scripts\python registry.py
```

## Перевірки

```powershell
.venv\Scripts\ruff format .
.venv\Scripts\ruff check .
.venv\Scripts\mypy
.venv\Scripts\python -m pytest
```

## Структура

```text
mob_gateway.py     застосунок FastAPI
journal.py         журнал платежів у SQLite
dah.py             клієнт відкритого API ДАХ
dictionaries.py    копія довідників ДАХ у базі
services.py        п'ять послуг і їхній зв'язок зі статтями ДАХ
cancel.py          видалення документа ДАХ одного платежу (лише за командою людини)
view_payments.py   перегляд платежів (ще не реалізовано)
registry.py        щоденний лист бухгалтеру: реєстр Excel і файл dBase
deploy/            systemd, nginx, install.sh (на сервері ще не перевірялися)
scripts/           резервна копія та зовнішня перевірка
docs/              рішення, питання, протокол monobank
```

## Розгортання

`deploy/install.sh` — від root з кореня проєкту. nginx налаштовується вручну:
замініть домен і сертифікати в `deploy/nginx-mob-gateway.conf`. На Raspberry Pi
спершу огляньте, які порти й сайти вже зайняті.

## Правила роботи з агентом

[AGENTS.md](AGENTS.md), [spec.md](spec.md), [docs/questions.md](docs/questions.md).
