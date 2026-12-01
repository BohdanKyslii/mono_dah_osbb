"""Tests of the command that deletes the DAH document of one payment.

Тести команди, що видаляє документ ДАХ одного платежу.
"""

import dataclasses

import httpx
import pytest
from pydantic import SecretStr

import cancel
from dah import DahClient
from journal import Document, State
from mob_gateway import parse_request

UUID = "3c0043ec-28b3-4fbf-97b8-0cad75528a6e"
PAY = {
    "command": "pay",
    "txn_id": "1234567",
    "txn_date": "20050815120133",
    "account": "160128",
    "sum": "1.00",
    "pay_type": "4",
}
DOCUMENT = Document("1234567", "2005-08-15T12:01", "c", "a128", "flow")


def dah(handler):
    calls = []

    def answer(request):
        calls.append(request)
        return handler(request)

    client = DahClient(
        "https://dah.invalid", SecretStr("fake"), transport=httpx.MockTransport(answer)
    )
    return client, calls


def prepared(gateway, handler=lambda request: httpx.Response(200), state="done"):
    """Return a gateway whose journal holds a payment in the given state.

    Повертає шлюз, журнал якого містить платіж у заданому стані.
    """
    client, calls = dah(handler)
    database = dataclasses.replace(gateway, dah=client)
    journal = database.journal
    journal.register(parse_request(PAY))
    if state != "new":
        journal.start_sending("1234567", DOCUMENT)
    if state == "done":
        journal.mark_done("1234567", UUID)
    if state == "queued":
        journal.mark_queued("1234567")
    return database, calls


def test_without_confirmation_nothing_is_deleted(gateway, capsys):
    database, calls = prepared(gateway)

    assert cancel.cancel(database, "1234567", confirmed=False) == 0

    assert calls == []
    assert database.journal.get("1234567").state is State.DONE
    assert "--yes" in capsys.readouterr().out


def test_confirmed_deletion_deletes_the_document_and_marks_the_payment(gateway):
    database, calls = prepared(gateway)

    assert cancel.cancel(database, "1234567", confirmed=True) == 0

    [call] = calls
    assert (call.method, call.url.path) == ("DELETE", f"/v1/document/money/{UUID}")
    payment = database.journal.get("1234567")
    assert payment.state is State.CANCELLED
    assert payment.result == 0


@pytest.mark.parametrize("state", ["new", "sending", "queued"])
def test_only_a_done_payment_can_be_deleted(gateway, state, capsys):
    database, calls = prepared(gateway, state=state)

    assert cancel.cancel(database, "1234567", confirmed=True) == 1

    assert calls == []
    assert state in capsys.readouterr().err


def test_unknown_payment(gateway, capsys):
    database, calls = prepared(gateway)

    assert cancel.cancel(database, "999", confirmed=True) == 1

    assert calls == []
    assert "немає" in capsys.readouterr().err


def test_second_run_does_not_delete_again(gateway):
    database, calls = prepared(gateway)
    cancel.cancel(database, "1234567", confirmed=True)

    assert cancel.cancel(database, "1234567", confirmed=True) == 1

    assert len(calls) == 1


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(
            400, json={"message": "open_api_document_id_invalid"}
        ),
        lambda request: httpx.Response(403, json={"message": "access_denied"}),
        lambda request: httpx.Response(500),
    ],
)
def test_failed_deletion_leaves_the_journal_alone(gateway, handler, capsys):
    database, calls = prepared(gateway, handler)

    assert cancel.cancel(database, "1234567", confirmed=True) == 1

    assert len(calls) == 1
    assert database.journal.get("1234567").state is State.DONE
    assert capsys.readouterr().err


def test_cancelled_payment_keeps_the_answer_to_monobank(gateway):
    from fastapi.testclient import TestClient

    from dictionaries import Dictionaries  # noqa: F401
    from mob_gateway import app, get_gateway

    database, calls = prepared(gateway)
    gateway.dictionaries.replace([], [], [])  # nothing is looked up for a known payment
    cancel.cancel(database, "1234567", confirmed=True)
    app.dependency_overrides[get_gateway] = lambda: database

    response = TestClient(app, client=("3.123.182.27", 1)).get("/monobank/", params=PAY)

    assert b"<result>0</result>" in response.content
    assert b"<prv_txn>" in response.content
    assert len(calls) == 1


def test_command_without_a_payment_exits_with_an_error(tmp_path, monkeypatch, capsys):
    from mob_gateway import settings

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "db.sqlite3"))

    assert cancel.main(["12345"]) == 1
    assert capsys.readouterr().err
