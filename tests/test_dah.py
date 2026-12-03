"""Tests of the DAH client; no network, answers come from a fake transport.

Тести клієнта ДАХ; без мережі, відповіді дає підставний транспорт.
"""

import json
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from dah import (
    Apartment,
    DahAccessError,
    DahBusyError,
    DahClient,
    DahRejectedError,
    DahUnavailableError,
    DahUnknownResultError,
    FlowItem,
    Service,
    access_hint,
)
from journal import Document

TOKEN = "fake-token-value"
DOCUMENT = Document(
    number="1234567",
    date="2005-08-15T12:01",
    comment="test",
    apartment_id="apartment-id",
    flow_item_id="flow-id",
)


def client(handler, token=TOKEN):
    return DahClient(
        "https://dah.invalid",
        SecretStr(token),
        transport=httpx.MockTransport(handler),
    )


def answering(status, **kwargs):
    return client(lambda request: httpx.Response(status, **kwargs))


def raising(error):
    def handler(request):
        raise error("boom", request=request)

    return client(handler)


def create(dah):
    return dah.create_money_document(DOCUMENT, Decimal("10.45"))


def test_document_is_created():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"id": "document-id"})

    assert create(client(handler)) == "document-id"
    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == "https://dah.invalid/v1/document/money"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "number": "1234567",
        "date": "2005-08-15T12:01",
        "comment": "test",
        "apartments": [
            {"apartmentId": "apartment-id", "flowItemId": "flow-id", "amount": "10.45"}
        ],
    }


@pytest.mark.parametrize("status", [400, 406])
def test_refused_document(status):
    dah = answering(status, json={"message": "open_api_amount_invalid"})

    with pytest.raises(DahRejectedError, match="open_api_amount_invalid"):
        create(dah)


@pytest.mark.parametrize("status", [401, 403])
def test_access_problem_creates_nothing_and_may_be_retried(status):
    dah = answering(status, json={"message": "invalid_access_token"})

    with pytest.raises(DahAccessError) as error:
        create(dah)

    assert isinstance(error.value, DahUnavailableError)


def test_documents_busy_is_retried_later():
    dah = answering(409, json={"message": "open_api_document_in_progress"})

    with pytest.raises(DahBusyError) as error:
        create(dah)

    assert isinstance(error.value, DahUnavailableError)


@pytest.mark.parametrize("status", [302, 404, 429, 500, 502, 504])
def test_undocumented_status_leaves_the_result_unknown(status):
    with pytest.raises(DahUnknownResultError):
        create(answering(status, text="<html>error</html>"))


@pytest.mark.parametrize(
    "kwargs",
    [{"text": "not json"}, {"json": {}}, {"json": {"id": ""}}, {"json": ["id"]}],
)
def test_success_without_document_id_is_unknown(kwargs):
    with pytest.raises(DahUnknownResultError):
        create(answering(200, **kwargs))


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout],
)
def test_failure_before_sending(error):
    with pytest.raises(DahUnavailableError):
        create(raising(error))


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
    ],
)
def test_failure_after_sending_is_unknown(error):
    with pytest.raises(DahUnknownResultError):
        create(raising(error))


def test_without_token_nothing_is_sent():
    def handler(request):
        raise AssertionError("must not be called")

    with pytest.raises(DahAccessError):
        create(client(handler, token=""))


@pytest.mark.parametrize(
    "dah",
    [
        answering(500, text=TOKEN),
        answering(400, json={"message": f"bad token {TOKEN}"}),
        raising(httpx.ReadTimeout),
    ],
)
def test_token_never_appears_in_errors(dah):
    with pytest.raises(Exception) as error:
        create(dah)

    assert TOKEN not in str(error.value)
    assert TOKEN not in repr(dah.__dict__)


def test_timeouts_fit_into_the_answer_to_monobank():
    timeout = client(lambda request: httpx.Response(200)).timeout

    parts = (timeout.connect, timeout.read, timeout.write, timeout.pool)
    assert sum(parts) < 7


def test_apartments_keep_only_what_is_needed():
    body = [
        {
            "id": "a1",
            "name": "кв. 128",
            "personalAccountNumber": "160128",
            "apartmentData": {
                "apartmentType": "Квартира",
                "apartmentNumber": "128",
                "debtor": "так",
                "living": "3",
            },
            "counters": [{"id": "c1"}],
        },
        {"id": "a2"},
    ]

    assert answering(200, json=body).apartments() == [
        Apartment("a1", "160128", "кв. 128", "Квартира", "128"),
        Apartment("a2", "", "", "", ""),
    ]


def test_flow_items_and_services():
    def handler(request):
        if request.url.path == "/v1/dictionary/flowitems":
            body = [{"id": "f1", "name": "Внески", "accrualType": "MAINTENANCE"}]
        else:
            assert request.url.path == "/v1/dictionary/services"
            body = [{"id": "s1", "name": "Утримання"}]
        return httpx.Response(200, json=body)

    dah = client(handler)

    assert dah.flow_items() == [FlowItem("f1", "Внески", "MAINTENANCE")]
    assert dah.services() == [Service("s1", "Утримання")]


@pytest.mark.parametrize(
    "dah",
    [
        answering(500),
        answering(200, text="not json"),
        answering(200, json={"content": []}),
        answering(200, json=[{"name": "no id"}]),
        raising(httpx.ReadTimeout),
    ],
)
def test_broken_dictionary_answer(dah):
    # Reading changes nothing in DAH, so it can always be repeated.
    # Читання нічого не змінює в ДАХ, тому його завжди можна повторити.
    with pytest.raises(DahUnavailableError):
        dah.apartments()


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("access_denied_api_disabled", "вимкнено"),
        ("access_denied_by_tariff", "тариф"),
        ("invalid_access_token", "недійсний"),
        ("missing_access_token", "не передано"),
        ("access_denied", "не має прав"),
        ("something_new", "Перевірте токен"),
    ],
)
def test_access_hint_tells_the_cause(message, expected):
    dah = answering(403, json={"message": message})

    with pytest.raises(DahAccessError) as error:
        dah.apartments()

    assert expected in access_hint(error.value)


def test_access_hint_without_token():
    with pytest.raises(DahAccessError) as error:
        client(lambda request: httpx.Response(200), token="").apartments()

    assert "не задано" in access_hint(error.value)


UUID = "3c0043ec-28b3-4fbf-97b8-0cad75528a6e"


def test_document_is_deleted():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200)

    client(handler).delete_money_document(UUID)

    [request] = requests
    assert request.method == "DELETE"
    assert request.url.path == f"/v1/document/money/{UUID}"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("status", [400, 406])
def test_deletion_refused_for_good(status):
    dah = answering(status, json={"message": "edit_forbidden_period_closed"})

    with pytest.raises(DahRejectedError, match="edit_forbidden_period_closed"):
        dah.delete_money_document(UUID)


@pytest.mark.parametrize("status", [401, 403])
def test_deletion_without_access(status):
    with pytest.raises(DahAccessError):
        answering(status).delete_money_document(UUID)


@pytest.mark.parametrize("status", [404, 409, 500, 502])
def test_deletion_with_an_odd_answer_is_unknown(status):
    with pytest.raises(DahUnknownResultError):
        answering(status).delete_money_document(UUID)


def test_deletion_after_a_timeout_is_unknown():
    with pytest.raises(DahUnknownResultError):
        raising(httpx.ReadTimeout).delete_money_document(UUID)


@pytest.mark.parametrize(
    "bad", ["", "abc", "../v1/dictionary", f"{UUID}/x", f"{UUID}?x"]
)
def test_deletion_builds_the_address_only_from_a_uuid(bad):
    def handler(request):
        raise AssertionError("must not be sent")

    with pytest.raises(DahRejectedError):
        client(handler).delete_money_document(bad)


def test_tenants_keep_only_phones_and_premises_ids():
    body = [
        {
            "phone": "380501234567",
            "apartments": [
                {
                    "apartmentId": "a1",
                    "tenantType": "Користувач",
                    "apartmentFullName": "Під'їзд 2, Квартира 128",
                },
                {"apartmentId": "a2"},
                {"tenantType": "no id"},
            ],
        },
        {"phone": "380671112233", "apartments": []},
        {"phone": "380991112233"},
    ]

    found = answering(200, json=body).tenants()

    assert [(t.phone, t.apartment_ids) for t in found] == [
        ("380501234567", ("a1", "a2")),
        ("380671112233", ()),
        ("380991112233", ()),
    ]


def test_tenants_use_the_phone_book_address():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json=[])

    assert client(handler).tenants() == []
    assert paths == ["/v1/phone/all"]


@pytest.mark.parametrize(
    "dah",
    [
        answering(500),
        answering(403, json={"message": "access_denied"}),
        answering(200, text="not json"),
        answering(200, json={"phone": "1"}),
        raising(httpx.ReadTimeout),
    ],
)
def test_broken_phone_book_answer(dah):
    with pytest.raises(DahUnavailableError):
        dah.tenants()
