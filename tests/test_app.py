"""Tests of the skeleton application.

Тести каркаса застосунку.
"""

from xml.etree import ElementTree

from fastapi.testclient import TestClient

import registry
import view_payments
from mob_gateway import app

MONOBANK = ("3.123.182.27", 50000)
client = TestClient(app, client=MONOBANK)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_payment_never_accepts_money_yet():
    params = {
        "command": "pay",
        "txn_id": "1234567",
        "txn_date": "20050815120133",
        "account": "160128",
        "sum": "10.45",
        "pay_type": "1",
    }
    response = client.get("/monobank/", params=params)

    assert response.headers["content-type"].startswith("application/xml")
    assert response.content.startswith(b"<?xml")
    root = ElementTree.fromstring(response.content)
    assert root.findtext("txn_id") == "1234567"
    # Nothing is set up, so no service is linked: money is not accepted.
    # Нічого не налаштовано, тож жодна послуга не зв'язана: гроші не приймаються.
    assert root.findtext("result") == "7"


def test_too_long_txn_id_is_rejected():
    response = client.get("/monobank/", params={"txn_id": "1" * 21})

    # monobank expects XML even for a rejected request.
    # monobank очікує XML навіть для відхиленого запиту.
    assert response.status_code == 200
    root = ElementTree.fromstring(response.content)
    assert root.findtext("result") == "2"
    assert not root.findtext("txn_id")


def test_unfinished_commands_fail(capsys):
    assert view_payments.main() == 1
    assert registry.main() == 1
    assert capsys.readouterr().err
