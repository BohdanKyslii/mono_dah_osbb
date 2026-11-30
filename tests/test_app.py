"""Tests of the skeleton application.

Тести каркаса застосунку.
"""

from xml.etree import ElementTree

from fastapi.testclient import TestClient

import registry
import view_payments
from mob_gateway import app

client = TestClient(app)


def test_health():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_payment_never_accepts_money_yet():
    response = client.get("/payment", params={"command": "pay", "txn_id": "1234567"})

    assert response.headers["content-type"].startswith("application/xml")
    assert response.content.startswith(b"<?xml")
    root = ElementTree.fromstring(response.content)
    assert root.findtext("txn_id") == "1234567"
    assert root.findtext("result") == "1"


def test_too_long_txn_id_is_rejected():
    response = client.get("/payment", params={"txn_id": "1" * 21})

    assert response.status_code == 422


def test_unfinished_commands_fail(capsys):
    assert view_payments.main() == 1
    assert registry.main() == 1
    assert capsys.readouterr().err
