"""Tests of monobank request parsing and XML responses.

Тести розбору запитів monobank і XML-відповідей.
"""

from datetime import datetime
from decimal import Decimal
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from mob_gateway import (
    RequestError,
    app,
    build_pay_response,
    build_response,
    parse_request,
)

client = TestClient(app, client=("3.123.182.27", 50000))

CHECK = {
    "command": "check",
    "txn_id": "1234567",
    "account": "160128",
    "sum": "10.45",
    "pay_type": "1",
}
PAY = CHECK | {"command": "pay", "txn_date": "20050815120133"}


def tags(body):
    return {child.tag: child.text for child in ElementTree.fromstring(body)}


def test_correct_check():
    request = parse_request(CHECK | {"prv_id": "999", "P1": "extra"})

    assert request.command == "check"
    assert request.txn_id == "1234567"
    assert request.account == "160128"
    assert request.amount == Decimal("10.45")
    assert isinstance(request.amount, Decimal)
    assert request.pay_type == 1
    assert request.txn_date is None


def test_correct_pay():
    request = parse_request(PAY)

    assert request.command == "pay"
    assert request.txn_date == datetime(2005, 8, 15, 12, 1, 33)


@pytest.mark.parametrize(
    "value", ["0.01", "0.99", "1", "1.01", "1.5", "100000", "100000.00"]
)
def test_sum_inside_limits(value):
    assert parse_request(CHECK | {"sum": value}).amount == Decimal(value)


@pytest.mark.parametrize(
    "value",
    ["", "abc", "10,45", "-5", "1e3", "NaN", "Infinity", " 10", "10.455", "١٠"],
)
def test_bad_sum(value):
    with pytest.raises(RequestError) as error:
        parse_request(CHECK | {"sum": value})

    assert error.value.result == 2


@pytest.mark.parametrize("value", ["0", "0.00", "100000.01", "999999999999"])
def test_sum_outside_limits(value):
    with pytest.raises(RequestError) as error:
        parse_request(CHECK | {"sum": value})

    assert error.value.result == 2


@pytest.mark.parametrize(
    "value",
    ["", "2005081512013", "200508151201330", "20051315120133", "20050230120000"],
)
def test_bad_txn_date(value):
    with pytest.raises(RequestError) as error:
        parse_request(PAY | {"txn_date": value})

    assert error.value.result == 2


@pytest.mark.parametrize(
    ("name", "value", "result"),
    [
        ("command", "refund", 2),
        ("command", "", 2),
        ("txn_id", "", 2),
        ("txn_id", "12a", 2),
        ("txn_id", "1" * 21, 2),
        ("pay_type", "", 2),
        ("pay_type", "-1", 2),
        ("pay_type", "123456", 2),
        ("account", "", 5),
        ("account", "1" * 201, 5),
        ("account", "160128\x00", 5),
    ],
)
def test_bad_parameter(name, value, result):
    with pytest.raises(RequestError) as error:
        parse_request(CHECK | {name: value})

    assert error.value.result == result


@pytest.mark.parametrize(
    ("params", "result"),
    [
        (CHECK | {"sum": "abc"}, "2"),
        (CHECK | {"sum": "100000.01"}, "2"),
        (PAY | {"txn_date": "yesterday"}, "2"),
        (CHECK | {"command": "refund"}, "2"),
        (CHECK | {"account": ""}, "5"),
    ],
)
def test_endpoint_answers_errors_with_xml(params, result):
    response = client.get("/monobank/", params=params)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    assert tags(response.content)["result"] == result
    assert tags(response.content)["txn_id"] == "1234567"


def test_endpoint_without_parameters_answers_with_xml():
    response = client.get("/monobank/")

    assert response.status_code == 200
    assert tags(response.content)["result"] == "2"


def test_pay_is_not_accepted_without_a_linked_service():
    response = client.get("/monobank/", params=PAY)

    assert tags(response.content)["result"] == "7"


def test_check_response_fields():
    response = build_response("1234567", 0, "OK")

    assert response.body.startswith(b"<?xml")
    assert tags(response.body) == {"txn_id": "1234567", "result": "0", "comment": "OK"}


def test_pay_response_fields():
    response = build_pay_response(
        txn_id="1234567",
        prv_txn="2016",
        prv_txn_date=datetime(2005, 8, 15, 12, 1, 40),
        amount=Decimal("152"),
        result=0,
        comment="OK",
    )

    assert response.media_type == "application/xml"
    assert list(tags(response.body).items()) == [
        ("txn_id", "1234567"),
        ("prv_txn", "2016"),
        ("prv_txn_date", "2005-08-15 12:01:40"),
        ("sum", "152.00"),
        ("result", "0"),
        ("comment", "OK"),
    ]
