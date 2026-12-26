# mob_gateway

Шлюз платежів: monobank і Portmone приймають гроші, ДАХ веде нарахування та
взаєморозрахунки.

**Стан: у розробці.** `check` працює за локальною копією довідників ДАХ, `pay`
створює документ «Надходження коштів» у ДАХ (`/monobank/` і `/monobank/test/`, лише
з адрес monobank). Тестова точка `pay` лише записує в журнал і до ДАХ не звертається.
Реального платежу в ДАХ ще не було.

## Платіжні системи

Шлюз працює з двома платіжними системами. Вони розділені кодом і таблицями БД: зміна
під одну не повинна ламати іншу (`docs/decisions.md`, рішення 16).

| Система | Стан | Модулі | Таблиці журналу |
|---|---|---|---|
| monobank | працює (`/monobank/`, `/monobank/test/`) | `mob_gateway.py`, `journal.py` | `payments`, `checks` |
| Portmone | заплановано; чекаємо опис повідомлень від Portmone | `portmone_*.py` | `portmone_*` |

Спільне: `config.py` (налаштування), `dah.py`, `services.py`, `dictionaries.py`.
Змінні `.env` для Portmone з'являться разом із відповідним кодом і будуть у
`.env.example`; зараз нових змінних немає.

## Запуск локально

```powershell
uv venv
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
Copy-Item .env.example .env
.venv\Scripts\pre-commit install
.venv\Scripts\python -m uvicorn mob_gateway:app --port 8010 --no-access-log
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
mob_gateway.py     точка прийому monobank (FastAPI)
config.py          налаштування з `.env`, спільні для всіх систем
journal.py         журнал платежів у SQLite
dah.py             клієнт відкритого API ДАХ
dictionaries.py    копія довідників ДАХ у базі
services.py        п'ять послуг і їхній зв'язок зі статтями ДАХ
cancel.py          видалення документа ДАХ одного платежу (лише за командою людини)
site_export.py     файл payments.json для сторінки «Надходження monobank» на сайті
view_payments.py   перегляд платежів (ще не реалізовано)
registry.py        щоденний лист бухгалтеру: реєстр Excel і файл dBase
deploy/            systemd-юніти, правило тунелю, install.sh (на сервері ще не перевірялися)
scripts/           резервна копія журналу, зовнішня перевірка, перевірки комітів
docs/              рішення й питання (протокол monobank лише локально, не в Git)
```

## Розгортання

Нічого з цього на сервері ще не запускалося й не перевірялося. Шлюз слухає лише
`127.0.0.1:8010` без журналу запитів; назовні його виставляє наявний тунель Cloudflare
(`https://pay.m16.kyiv.ua`), nginx не використовується. На Raspberry Pi порти 8001,
8002 і 8080 зайняті іншими сайтами; перед початком огляньте їх і наявні сервіси.

1. `sudo sh deploy/install.sh` з кореня проєкту: копіює файли й юніти, створює
   віртуальне середовище; **нічого не вмикає** і не чіпає інші сервіси.
2. Створіть `/opt/mob_gateway/.env` за `.env.example` (власник `root`, група
   `mobgateway`, права `640`): токен ДАХ, пошта, `REGISTRY_EDRPOU`.
3. Заповніть `/etc/default/mob-gateway-backup`: `BACKUP_MOUNT` (де змонтована
   флешка) і `BACKUP_DIR` (каталог на ній). Без цього копія не робиться: шлюз ніколи
   не складе її на SD-картку.
4. `sudo systemctl enable --now mob-gateway`, потім
   `curl http://127.0.0.1:8010/health`.
5. Тунель: додайте правило з `deploy/cloudflared-ingress.example.yml` у
   `/etc/cloudflared/config.yml` **перед** останнім загальним правилом і перезапустіть
   `cloudflared`. Запис для `pay.m16.kyiv.ua` у DNS Cloudflare створює тунель.
6. У Cloudflare (Security → WAF → Custom rules) заблокуйте все для хоста
   `pay.m16.kyiv.ua`, крім адрес `3.123.182.27` і `63.180.143.70`. Шлюз сам теж
   приймає лише ці адреси, правило в Cloudflare додатковий рубіж.
   Якщо monobank змінить адреси: оновіть `MONOBANK_IPS` у `.env` (через кому),
   перезапустіть `mob-gateway` і змініть те саме правило в Cloudflare; код не
   редагується.
7. `sudo systemctl enable --now mob-gateway-backup.timer mob-gateway-registry.timer`:
   копія щодня о 04:10 (після копій інших проєктів о 03:30 і 03:50), лист бухгалтеру щодня о 10:00 (за Києвом).
8. З іншого комп'ютера: `sh scripts/check_external.sh https://pay.m16.kyiv.ua`
   (очікується 200 для `/health`, 403 для обох точок, 403 або 404 для `/payment`).

## Правила роботи з агентом

[AGENTS.md](AGENTS.md), [spec.md](spec.md), [docs/questions.md](docs/questions.md).
