"""Payment gateway between monobank and DAH.

Skeleton: payments are not processed yet, every request is answered with the
temporary error code, so no money can be accepted by mistake.

Шлюз платежів між monobank і ДАХ. Каркас: платежі ще не обробляються, на кожен
запит повертається код тимчасової помилки, тож прийняти гроші помилково
неможливо.
"""

import os
from xml.etree import ElementTree

from fastapi import FastAPI, Query, Response
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# monobank result code: temporary error, repeat the request later.
# Код monobank: тимчасова помилка, повторити запит пізніше.
RESULT_TEMPORARY_ERROR = 1


class Settings(BaseSettings):
    """Settings from environment variables and ``.env``.

    ``MOB_GATEWAY_ENV_FILE`` names another file; an empty value reads none.

    Налаштування зі змінних середовища та ``.env``. ``MOB_GATEWAY_ENV_FILE``
    задає інший файл; порожнє значення вимикає читання файлу.
    """

    model_config = SettingsConfigDict(
        env_file=os.environ.get("MOB_GATEWAY_ENV_FILE", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dah_api_url: str = "https://open.api.dah-online.com"
    dah_api_token: SecretStr = SecretStr("")
    # pay_type of monobank -> id of the DAH cash flow item, as JSON.
    # pay_type monobank -> id статті руху коштів ДАХ, у форматі JSON.
    flow_items: dict[str, str] = {}
    db_path: str = "data/payments.sqlite3"


settings = Settings()
# No interactive docs: the service has a single machine client.
# Без інтерактивної документації: у сервісу один машинний клієнт.
app = FastAPI(title="mob_gateway", docs_url=None, redoc_url=None, openapi_url=None)


def build_response(txn_id: str, result: int, comment: str) -> Response:
    """Build the XML answer that monobank expects.

    Формує XML-відповідь, яку очікує monobank.
    """
    root = ElementTree.Element("response")
    for tag, value in (("txn_id", txn_id), ("result", result), ("comment", comment)):
        ElementTree.SubElement(root, tag).text = str(value)
    body = ElementTree.tostring(root, encoding="UTF-8", xml_declaration=True)
    return Response(content=body, media_type="application/xml")


@app.get("/health")
def health() -> dict[str, str]:
    """Tell that the process is alive.

    Повідомляє, що процес працює.
    """
    return {"status": "ok"}


@app.get("/payment")
def payment(txn_id: str = Query(default="", max_length=20)) -> Response:
    """Answer ``check`` and ``pay``; not implemented yet.

    Відповідає на ``check`` і ``pay``; ще не реалізовано.
    """
    return build_response(txn_id, RESULT_TEMPORARY_ERROR, "Сервіс ще не працює")
