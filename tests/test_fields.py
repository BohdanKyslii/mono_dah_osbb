"""Tests of the payer fields in the answer to ``check``.

All names are invented.

Тести полів платника у відповіді на ``check``. Усі імена вигадані.
"""

import json
import os
from decimal import Decimal
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from dah import Apartment, FlowItem
from mob_gateway import app, balance_text

MONOBANK = ("3.123.182.27", 50000)
CHECK = {
    "command": "check",
    "txn_id": "1234567",
    "account": "160128",
    "sum": "10.45",
    "pay_type": "1",
}
PAYER = {
    "address": "Під'їзд 1, квартира 128",
    "names": "Іванов І. І., Петренко П.",
    "debts": {"1": "155.48", "2": "0.00", "3": "0.00", "4": "10.5", "5": "0.00"},
}


def client():
    return TestClient(app, client=MONOBANK)


def fill(gateway):
    gateway.dictionaries.replace(
        [
            Apartment("a128", "160128", "кв. 128", "Квартира", "128"),
            Apartment("a129", "160129", "кв. 129", "Квартира", "129"),
        ],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    for pay_type in (1, 2, 3, 4, 5):
        gateway.services.link(pay_type, "flow", known={"flow"})


def publish(gateway, tmp_path, accounts=None):
    """Write the file of the site and point the gateway at it.

    Записує файл сайту й вказує шлюзу на нього.
    """
    path = tmp_path / "accounts.json"
    data = {
        "version": 1,
        "accounts": {"160128": PAYER} if accounts is None else accounts,
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    gateway.payers.path = str(path)
    return path


def parse(response):
    return ElementTree.fromstring(response.content)


def fields_of(response):
    block = parse(response).find("fields")
    if block is None:
        return None
    return [(f.tag, f.get("name"), f.text) for f in block]


@pytest.fixture
def ready(gateway, tmp_path):
    fill(gateway)
    publish(gateway, tmp_path)
    return gateway


@pytest.mark.parametrize("path", ["/monobank/", "/monobank/test/"])
def test_check_carries_the_fields(ready, path):
    response = client().get(path, params=CHECK)

    assert fields_of(response) == [
        ("field1", "PIB", "Іванов І. І., Петренко П."),
        ("field2", "adrs", "Під'їзд 1, квартира 128"),
        ("field3", "balance", "-155.48"),
    ]


def test_tags_come_in_the_order_of_the_protocol(ready):
    response = client().get("/monobank/", params=CHECK)

    assert [child.tag for child in parse(response)] == [
        "txn_id",
        "result",
        "fields",
        "comment",
    ]
    assert parse(response).findtext("result") == "0"


def test_balance_follows_the_chosen_service(ready):
    first = client().get("/monobank/", params=CHECK)
    second = client().get("/monobank/", params=CHECK | {"pay_type": "2", "txn_id": "2"})
    fuel = client().get("/monobank/", params=CHECK | {"pay_type": "4", "txn_id": "3"})

    assert dict((n, v) for _, n, v in fields_of(first))["balance"] == "-155.48"
    assert dict((n, v) for _, n, v in fields_of(second))["balance"] == "0.00"
    assert dict((n, v) for _, n, v in fields_of(fuel))["balance"] == "-10.50"


def test_three_digit_account_of_the_development_service(ready):
    response = client().get(
        "/monobank/", params=CHECK | {"pay_type": "2", "account": "128"}
    )

    assert fields_of(response) is not None
    assert fields_of(response)[1] == ("field2", "adrs", "Під'їзд 1, квартира 128")


def test_account_missing_from_the_file_gets_no_block(ready):
    response = client().get("/monobank/", params=CHECK | {"account": "160129"})

    assert parse(response).findtext("result") == "0"
    assert parse(response).find("fields") is None


def test_empty_names_leave_the_field_out_and_keep_the_numbers(gateway, tmp_path):
    fill(gateway)
    publish(gateway, tmp_path, {"160128": PAYER | {"names": ""}})

    response = client().get("/monobank/", params=CHECK)

    assert fields_of(response) == [
        ("field2", "adrs", "Під'їзд 1, квартира 128"),
        ("field3", "balance", "-155.48"),
    ]


def test_service_unknown_to_the_file_leaves_the_balance_out(gateway, tmp_path):
    fill(gateway)
    publish(gateway, tmp_path, {"160128": PAYER | {"debts": {"2": "1.00"}}})

    response = client().get("/monobank/", params=CHECK)

    assert [name for _, name, _ in fields_of(response)] == ["PIB", "adrs"]


def test_payer_with_nothing_to_say_gets_no_block(gateway, tmp_path):
    fill(gateway)
    publish(gateway, tmp_path, {"160128": {"names": "", "address": "", "debts": {}}})

    assert parse(client().get("/monobank/", params=CHECK)).find("fields") is None


def test_no_file_means_the_old_answer(gateway):
    fill(gateway)

    response = client().get("/monobank/", params=CHECK)

    assert parse(response).findtext("result") == "0"
    assert parse(response).find("fields") is None


def test_broken_file_does_not_break_check(gateway, tmp_path):
    fill(gateway)
    path = publish(gateway, tmp_path)
    path.write_text("{ not json", encoding="utf-8")

    response = client().get("/monobank/", params=CHECK)

    assert parse(response).findtext("result") == "0"
    assert parse(response).find("fields") is None


@pytest.mark.parametrize("account", ["160999", "12345"])
def test_refused_check_has_no_fields(ready, tmp_path, account):
    publish(ready, tmp_path, {account: PAYER})

    response = client().get("/monobank/", params=CHECK | {"account": account})

    assert parse(response).findtext("result") == "5"
    assert parse(response).find("fields") is None


def test_unlinked_service_has_no_fields(gateway, tmp_path):
    fill(gateway)
    gateway.services.unlink(4)
    publish(gateway, tmp_path)

    response = client().get("/monobank/", params=CHECK | {"pay_type": "4"})

    assert parse(response).findtext("result") == "7"
    assert parse(response).find("fields") is None


def test_repeated_txn_id_gets_fresh_fields(ready, tmp_path):
    first = client().get("/monobank/", params=CHECK)
    path = publish(ready, tmp_path, {"160128": PAYER | {"debts": {"1": "20.00"}}})
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))

    second = client().get("/monobank/", params=CHECK)

    assert fields_of(first)[2][2] == "-155.48"
    assert fields_of(second)[2][2] == "-20.00"
    assert parse(second).findtext("result") == "0"


def test_special_characters_are_escaped(gateway, tmp_path):
    fill(gateway)
    publish(gateway, tmp_path, {"160128": PAYER | {"names": 'ТОВ "А&Б" <x>'}})

    response = client().get("/monobank/", params=CHECK)

    assert fields_of(response)[0][2] == 'ТОВ "А&Б" <x>'
    assert "&amp;" in response.text


def test_pay_has_no_fields(ready):
    response = client().get(
        "/monobank/test/",
        params={
            "command": "pay",
            "txn_id": "1234567",
            "txn_date": "20261221191104",
            "account": "160128",
            "sum": "5.00",
            "pay_type": "2",
        },
    )

    assert parse(response).findtext("result") == "0"
    assert parse(response).find("fields") is None


def test_requests_of_the_bank_get_the_extended_answer(ready):
    """The three test requests of monobank, 2026-12-21, on the test endpoint.

    Три тестові запити monobank від 2026-12-21 на тестовій точці.
    """
    base = {"account": "160128", "pay_type": "2"}
    first = client().get(
        "/monobank/test/",
        params=base
        | {"command": "check", "sum": "1.01", "txn_id": "2298060839583308260"},
    )
    second = client().get(
        "/monobank/test/",
        params=base | {"command": "check", "sum": "5.00", "txn_id": "3465022"},
    )
    paid = client().get(
        "/monobank/test/",
        params=base
        | {
            "command": "pay",
            "sum": "5.00",
            "txn_id": "3465022",
            "txn_date": "20261221191104",
        },
    )

    for response in (first, second):
        assert parse(response).findtext("result") == "0"
        assert parse(response).findtext("comment") == "OK"
        assert [name for _, name, _ in fields_of(response)] == [
            "PIB",
            "adrs",
            "balance",
        ]
    assert parse(first).findtext("txn_id") == "2298060839583308260"
    assert parse(paid).findtext("result") == "0"
    assert parse(paid).findtext("sum") == "5.00"
    assert parse(paid).find("fields") is None


@pytest.mark.parametrize(
    ("debt", "text"),
    [
        ("155.48", "-155.48"),
        ("10.5", "-10.50"),
        ("0.01", "-0.01"),
        ("100000", "-100000.00"),
        ("0", "0.00"),
        ("0.00", "0.00"),
        ("0.004", "0.00"),
    ],
)
def test_balance_text(debt, text):
    assert balance_text(Decimal(debt)) == text
