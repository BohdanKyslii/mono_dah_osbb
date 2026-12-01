"""Tests of the ``check`` command and of the access to the endpoints.

Тести команди ``check`` і доступу до точок.
"""

from datetime import UTC, datetime
from xml.etree import ElementTree

import httpx
import pytest
from fastapi.testclient import TestClient

from dah import Apartment, FlowItem
from mob_gateway import app

MONOBANK = ("3.123.182.27", 50000)
CHECK = {
    "command": "check",
    "txn_id": "1234567",
    "account": "160128",
    "sum": "10.45",
    "pay_type": "1",
}


def client(address=MONOBANK):
    return TestClient(app, client=address)


def answer(response):
    root = ElementTree.fromstring(response.content)
    return root.findtext("result"), root.findtext("comment")


def fill(gateway, link=(1, 2, 3, 4, 5)):
    gateway.dictionaries.replace(
        [
            Apartment("a128", "160128", "кв. 128", "Квартира", "128"),
            Apartment("a129", "160129", "кв. 129", "Квартира", "129"),
            Apartment("b1", "160130", "", "", "130"),
            Apartment("b2", "160130", "", "", "130"),
        ],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    for pay_type in link:
        gateway.services.link(pay_type, "flow", known={"flow"})


@pytest.mark.parametrize("path", ["/monobank/", "/monobank/test/"])
def test_known_apartment_is_accepted(gateway, path):
    fill(gateway)

    response = client().get(path, params=CHECK)

    assert response.status_code == 200
    assert answer(response)[0] == "0"
    assert ElementTree.fromstring(response.content).findtext("txn_id") == "1234567"


@pytest.mark.parametrize("pay_type", ["1", "2", "3", "4", "5"])
def test_every_service_accepts_a_known_apartment(gateway, pay_type):
    fill(gateway)

    response = client().get("/monobank/", params=CHECK | {"pay_type": pay_type})

    assert answer(response)[0] == "0"


def test_development_accepts_three_digits(gateway):
    fill(gateway)

    response = client().get(
        "/monobank/", params=CHECK | {"pay_type": "2", "account": "128"}
    )

    assert answer(response)[0] == "0"


@pytest.mark.parametrize("account", ["160999", "160130", "160001"])
def test_unknown_or_ambiguous_apartment(gateway, account):
    fill(gateway)

    response = client().get("/monobank/", params=CHECK | {"account": account})

    assert answer(response)[0] == "5"


def test_bad_account_format_and_unknown_service(gateway):
    fill(gateway)

    bad_account = client().get("/monobank/", params=CHECK | {"account": "12345"})
    # Another txn_id: the answer to a repeated one is the stored first answer.
    # Інший txn_id: на повторний повертається збережена перша відповідь.
    bad_service = client().get(
        "/monobank/", params=CHECK | {"pay_type": "9", "txn_id": "7654321"}
    )

    assert answer(bad_account)[0] == "5"
    assert answer(bad_service)[0] == "2"


def test_unlinked_service_is_forbidden(gateway):
    fill(gateway, link=(1,))

    response = client().get("/monobank/", params=CHECK | {"pay_type": "4"})

    assert answer(response)[0] == "7"


def test_empty_dictionaries_are_a_temporary_error_and_are_not_remembered(gateway):
    gateway.services.link(1, "flow", known={"flow"})

    first = client().get("/monobank/", params=CHECK)
    fill(gateway)
    second = client().get("/monobank/", params=CHECK)

    assert answer(first)[0] == "1"
    assert answer(second)[0] == "0"


def test_repeated_txn_id_gets_the_first_answer(gateway):
    fill(gateway)

    first = client().get("/monobank/", params=CHECK)
    again = client().get("/monobank/", params=CHECK | {"account": "160999"})

    assert answer(first) == answer(again) == ("0", "OK")


def test_unknown_apartment_answer_is_remembered(gateway):
    fill(gateway)
    wrong = CHECK | {"account": "160999"}

    first = client().get("/monobank/", params=wrong)
    gateway.dictionaries.replace(
        [Apartment("new", "160999", "", "", "999")],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    again = client().get("/monobank/", params=wrong)

    assert answer(first)[0] == answer(again)[0] == "5"


def test_check_does_not_touch_the_network_or_make_a_payment(gateway, monkeypatch):
    fill(gateway)

    def refuse(*args, **kwargs):
        raise AssertionError("the network must not be used")

    # The test client does not use these; a call to DAH would.
    # Тестовий клієнт ними не користується; виклик ДАХ користувався б.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)

    started = datetime.now(UTC)
    response = client().get("/monobank/", params=CHECK)

    assert answer(response)[0] == "0"
    assert (datetime.now(UTC) - started).total_seconds() < 7
    assert gateway.journal.get(CHECK["txn_id"]) is None


def test_pay_is_still_not_accepted(gateway):
    fill(gateway)
    pay = CHECK | {"command": "pay", "txn_date": "20050815120133"}

    response = client().get("/monobank/", params=pay)

    assert answer(response)[0] == "1"
    assert gateway.journal.get_check(CHECK["txn_id"]) is None


def test_database_failure_is_a_temporary_error(gateway, monkeypatch):
    import sqlite3

    fill(gateway)

    def broken(txn_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gateway.journal, "get_check", broken)

    response = client().get("/monobank/", params=CHECK)

    assert response.status_code == 200
    assert answer(response)[0] == "1"


@pytest.mark.parametrize("address", [("8.8.8.8", 1), ("127.0.0.1", 1), ("", 1)])
def test_other_addresses_are_refused(gateway, address):
    fill(gateway)

    for path in ("/monobank/", "/monobank/test/"):
        response = client(address).get(path, params=CHECK)

        assert response.status_code == 403
        assert b"result" not in response.content


@pytest.mark.parametrize("address", ["3.123.182.27", "63.180.143.70"])
def test_both_monobank_addresses_are_accepted(gateway, address):
    fill(gateway)

    response = client((address, 1)).get("/monobank/", params=CHECK)

    assert answer(response)[0] == "0"


def test_address_behind_the_proxy_is_taken_from_cloudflare(gateway):
    fill(gateway)

    allowed = client(("127.0.0.1", 1)).get(
        "/monobank/", params=CHECK, headers={"CF-Connecting-IP": "63.180.143.70"}
    )
    foreign = client(("127.0.0.1", 1)).get(
        "/monobank/", params=CHECK, headers={"CF-Connecting-IP": "8.8.8.8"}
    )

    assert allowed.status_code == 200
    assert foreign.status_code == 403


def test_headers_of_an_untrusted_peer_are_ignored(gateway):
    fill(gateway)
    headers = {
        "CF-Connecting-IP": "3.123.182.27",
        "X-Forwarded-For": "3.123.182.27",
        "X-Real-IP": "3.123.182.27",
    }

    response = client(("8.8.8.8", 1)).get("/monobank/", params=CHECK, headers=headers)

    assert response.status_code == 403


def test_forwarded_for_is_not_trusted_even_from_the_proxy(gateway):
    fill(gateway)

    response = client(("127.0.0.1", 1)).get(
        "/monobank/", params=CHECK, headers={"X-Forwarded-For": "3.123.182.27"}
    )

    assert response.status_code == 403


def test_health_stays_open(gateway):
    assert client(("8.8.8.8", 1)).get("/health").status_code == 200


def test_old_address_is_gone(gateway):
    assert client().get("/payment", params=CHECK).status_code == 404
