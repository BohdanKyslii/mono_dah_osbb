"""Client of the open DAH API (https://open.api.dah-online.com, v1-BETA).

For a money document the errors tell what is known about the document:
:class:`DahRejectedError` — refused for good, :class:`DahUnavailableError` — nothing was
created and the request may be repeated, :class:`DahUnknownResultError` — DAH may
have created it, so it must not be sent again.

Клієнт відкритого API ДАХ.

Для документа надходження помилки кажуть, що відомо про документ:
:class:`DahRejectedError` — відмова остаточно, :class:`DahUnavailableError` — нічого не
створено, запит можна повторити, :class:`DahUnknownResultError` — ДАХ міг створити
документ, тому вдруге надсилати не можна.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
from pydantic import SecretStr

from journal import Document

# httpx limits each phase separately; together they stay below monobank's 7 s.
# This is not a hard limit for the whole call.
# httpx обмежує кожну фазу окремо; разом вони менші за 7 с monobank. Це не
# жорстка межа для всього виклику.
DEFAULT_TIMEOUT = httpx.Timeout(connect=1.5, read=3.5, write=0.5, pool=0.2)
# Error codes of DAH look like this; any other text is not repeated by us.
# Так виглядають коди помилок ДАХ; інший текст ми не повторюємо.
ERROR_CODE_RE = re.compile(r"[a-z][a-z_]{2,80}")


class DahError(Exception):
    """Any failure of a DAH call.

    Будь-яка невдача виклику ДАХ.
    """


class DahRejectedError(DahError):
    """DAH refused the request; repeating it will not help.

    ДАХ відхилив запит; повтор не допоможе.
    """


class DahUnavailableError(DahError):
    """Nothing was changed in DAH; the request may be repeated later.

    У ДАХ нічого не змінено; запит можна повторити пізніше.
    """


class DahBusyError(DahUnavailableError):
    """DAH is busy with other documents (409); it asks to repeat the request later.

    ДАХ зайнятий іншими документами (409); просить повторити запит пізніше.
    """


class DahAccessError(DahUnavailableError):
    """No token, or DAH does not accept it; a person has to fix this.

    Токена немає або ДАХ його не приймає; це виправляє людина.
    """


class DahUnknownResultError(DahError):
    """It is unknown whether DAH carried out the request.

    Невідомо, чи виконав ДАХ запит.
    """


@dataclass(frozen=True)
class Apartment:
    """Premises; debtors, residents and counters are deliberately dropped.

    Приміщення; боржники, мешканці та лічильники навмисно відкидаються.
    """

    id: str
    account: str
    name: str
    type: str
    number: str


@dataclass(frozen=True)
class Tenant:
    """A phone of a resident and the premises it belongs to; no name.

    Телефон мешканця та приміщення, до яких він належить; без імені.
    """

    phone: str
    apartment_ids: tuple[str, ...]


@dataclass(frozen=True)
class FlowItem:
    """Cash flow item.

    Стаття руху коштів.
    """

    id: str
    name: str
    accrual_type: str


@dataclass(frozen=True)
class Service:
    """Service of DAH.

    Послуга ДАХ.
    """

    id: str
    name: str


def _text(item: dict[str, Any], key: str) -> str:
    value = item.get(key)
    return "" if value is None else str(value)


def _error_code(response: httpx.Response) -> str:
    try:
        message = response.json()["message"]
    except (ValueError, KeyError, TypeError):
        message = None
    if isinstance(message, str) and ERROR_CODE_RE.fullmatch(message):
        return f"HTTP {response.status_code} {message}"
    return f"HTTP {response.status_code}"


# What to tell a person for each access error; the first match wins.
# Що сказати людині про кожну помилку доступу; діє перший збіг.
ACCESS_HINTS = (
    (
        "access_denied_api_disabled",
        "Відкритий API вимкнено для вашого об'єднання. Увімкніть його в "
        "кабінеті ДАХ або зверніться до підтримки ДАХ.",
    ),
    ("access_denied_by_tariff", "Поточний тариф ДАХ не дозволяє відкритий API."),
    ("invalid_access_token", "Токен недійсний. Перевірте DAH_API_TOKEN у .env."),
    ("missing_access_token", "Токен не передано. Перевірте DAH_API_TOKEN у .env."),
    ("token is not set", "Токен не задано. Впишіть DAH_API_TOKEN у .env."),
    ("access_denied", "Токен не має прав на цей запит."),
)


def access_hint(error: DahAccessError) -> str:
    """Return a hint for a person: what to check after this access error.

    Повертає підказку для людини: що перевірити після цієї помилки доступу.
    """
    text = str(error)
    for marker, hint in ACCESS_HINTS:
        if marker in text:
            return hint
    return "Перевірте токен і доступ до API в ДАХ."


class DahClient:
    """Calls of the open DAH API with a bearer token.

    Виклики відкритого API ДАХ з Bearer-токеном.
    """

    def __init__(
        self,
        base_url: str,
        token: SecretStr,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Prepare the client; nothing is sent yet.

        Готує клієнт; нічого ще не надсилається.
        """
        self.timeout = timeout
        self._token = token
        self._http = httpx.Client(
            base_url=base_url, timeout=timeout, transport=transport
        )

    def close(self) -> None:
        """Close the connections.

        Закриває з'єднання.
        """
        self._http.close()

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        token = self._token.get_secret_value()
        if not token:
            raise DahAccessError("DAH token is not set")
        headers = {"Authorization": f"Bearer {token}"}
        try:
            return self._http.request(method, path, headers=headers, **kwargs)
        # "from None": the original text could quote a header with the token.
        # "from None": початковий текст міг би процитувати заголовок із токеном.
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.UnsupportedProtocol,
            httpx.LocalProtocolError,
        ) as error:
            raise DahUnavailableError(f"not sent: {type(error).__name__}") from None
        except httpx.HTTPError as error:
            raise DahUnknownResultError(f"no answer: {type(error).__name__}") from None

    def create_money_document(self, document: Document, amount: Decimal) -> str:
        """Create a money document and return its id.

        Створює документ «Надходження коштів» і повертає його id.
        """
        response = self._send(
            "POST",
            "/v1/document/money",
            json={
                "number": document.number,
                "date": document.date,
                "comment": document.comment,
                "apartments": [
                    {
                        "apartmentId": document.apartment_id,
                        "flowItemId": document.flow_item_id,
                        "amount": f"{amount:.2f}",
                    }
                ],
            },
        )
        status = response.status_code
        if status == 200:
            try:
                document_id = response.json()["id"]
            except (ValueError, KeyError, TypeError):
                document_id = None
            if isinstance(document_id, str) and document_id:
                return document_id
            raise DahUnknownResultError("HTTP 200 without a document id")
        # Only the statuses of the API description say that nothing was created.
        # Лише статуси з опису API означають, що нічого не створено.
        if status in (400, 406):
            raise DahRejectedError(_error_code(response))
        if status in (401, 403):
            raise DahAccessError(_error_code(response))
        if status == 409:
            raise DahBusyError(_error_code(response))
        raise DahUnknownResultError(_error_code(response))

    def delete_money_document(self, document_id: str) -> None:
        """Delete a money document in DAH.

        The address is built only from a valid UUID.

        Видаляє документ «Надходження коштів» у ДАХ. Адреса будується лише з
        коректного UUID.
        """
        try:
            document_id = str(UUID(document_id))
        except ValueError:
            raise DahRejectedError("not a document id") from None
        response = self._send("DELETE", f"/v1/document/money/{document_id}")
        status = response.status_code
        if status == 200:
            return
        if status in (400, 406):
            raise DahRejectedError(_error_code(response))
        if status in (401, 403):
            raise DahAccessError(_error_code(response))
        raise DahUnknownResultError(_error_code(response))

    def _list(self, path: str, need_id: bool) -> list[dict[str, Any]]:
        """Read a list; any failure means "nothing changed, ask again later".

        Читає список; будь-яка невдача означає «нічого не змінено, спитайте пізніше».
        """
        try:
            response = self._send("GET", path)
        except DahUnknownResultError as error:
            raise DahUnavailableError(str(error)) from None
        if response.status_code in (401, 403):
            raise DahAccessError(_error_code(response))
        if response.status_code != 200:
            raise DahUnavailableError(_error_code(response))
        try:
            items = response.json()
        except ValueError:
            items = None
        if not isinstance(items, list) or not all(
            isinstance(item, dict) and (item.get("id") or not need_id) for item in items
        ):
            raise DahUnavailableError(f"unexpected answer for {path}")
        return items

    def _dictionary(self, name: str) -> list[dict[str, Any]]:
        return self._list(f"/v1/dictionary/{name}", need_id=True)

    def tenants(self) -> list["Tenant"]:
        """Return phones of residents with their premises; names are not offered.

        Повертає телефони мешканців із їхніми приміщеннями; імен API не віддає.
        """
        return [
            Tenant(
                phone=_text(item, "phone"),
                apartment_ids=tuple(
                    str(apartment["apartmentId"])
                    for apartment in item.get("apartments") or []
                    if isinstance(apartment, dict) and apartment.get("apartmentId")
                ),
            )
            for item in self._list("/v1/phone/all", need_id=False)
        ]

    def apartments(self) -> list[Apartment]:
        """Return all premises.

        Повертає всі приміщення.
        """
        result = []
        for item in self._dictionary("apartments"):
            data = item.get("apartmentData") or {}
            result.append(
                Apartment(
                    id=str(item["id"]),
                    account=_text(item, "personalAccountNumber"),
                    name=_text(item, "name"),
                    type=_text(data, "apartmentType"),
                    number=_text(data, "apartmentNumber"),
                )
            )
        return result

    def flow_items(self) -> list[FlowItem]:
        """Return all cash flow items.

        Повертає всі статті руху коштів.
        """
        return [
            FlowItem(str(i["id"]), _text(i, "name"), _text(i, "accrualType"))
            for i in self._dictionary("flowitems")
        ]

    def services(self) -> list[Service]:
        """Return all services of DAH.

        Повертає всі послуги ДАХ.
        """
        return [
            Service(str(i["id"]), _text(i, "name"))
            for i in self._dictionary("services")
        ]
