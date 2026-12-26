"""Tests of the ``pay`` command; DAH is always a fake, never the real one.

Тести команди ``pay``; ДАХ завжди підставний, ніколи справжній.
"""

import dataclasses
import sqlite3
import threading
import time
from xml.etree import ElementTree

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dah import Apartment, DahClient, FlowItem
from journal import Document, State
from mob_gateway import Gateway, app, get_gateway

MONOBANK = ("3.123.182.27", 50000)
PAY = {
    "command": "pay",
    "txn_id": "1234567",
    "txn_date": "20050815120133",
    "account": "160128",
    "sum": "10.45",
    "pay_type": "1",
}


class FakeDah:
    """A DAH that answers as told and remembers every call.

    ДАХ, що відповідає як сказано й пам'ятає кожен виклик.
    """

    def __init__(self, handler=None, delay=0.0):
        """Answer with ``handler`` (success by default) after ``delay`` seconds.

        Відповідає через ``handler`` (типово успіх) із затримкою ``delay`` секунд.
        """
        self.calls = []
        self._lock = threading.Lock()
        self._handler = handler or (
            lambda request: httpx.Response(200, json={"id": "doc"})
        )
        self._delay = delay
        self.client = DahClient(
            "https://dah.invalid",
            SecretStr("fake"),
            transport=httpx.MockTransport(self._answer),
        )

    def _answer(self, request):
        with self._lock:
            self.calls.append(request)
        time.sleep(self._delay)
        return self._handler(request)


def status(code, message=""):
    return FakeDah(lambda request: httpx.Response(code, json={"message": message}))


def failing(error):
    def handler(request):
        raise error("boom", request=request)

    return FakeDah(handler)


def use(gateway, dah):
    """Put the fake DAH into the application and return the new gateway.

    Ставить підставний ДАХ у застосунок і повертає новий шлюз.
    """
    database = dataclasses.replace(gateway, dah=dah.client)
    app.dependency_overrides[get_gateway] = lambda: database
    return database


def client(address=MONOBANK):
    return TestClient(app, client=address)


def pay(params=None, path="/monobank/", address=MONOBANK):
    return client(address).get(path, params=PAY | (params or {}))


def tags(response):
    return {child.tag: child.text for child in ElementTree.fromstring(response.content)}


def result(response):
    return tags(response)["result"]


def fill(gateway, link=(1, 2, 3, 4, 5)):
    gateway.dictionaries.replace(
        [
            Apartment("a128", "160128", "кв. 128", "Квартира", "128"),
            Apartment("a129", "160129", "кв. 129", "Квартира", "129"),
        ],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    for pay_type in link:
        gateway.services.link(pay_type, "flow", known={"flow"})


@pytest.fixture
def dah(gateway):
    fill(gateway)
    fake = FakeDah()
    use(gateway, fake)
    return fake


def test_smallest_payment_creates_a_document(gateway, dah):
    response = pay({"sum": "0.01"})

    assert result(response) == "0"
    assert tags(response)["sum"] == "0.01"
    [call] = dah.calls
    body = __import__("json").loads(call.content)
    assert body["apartments"][0]["amount"] == "0.01"


def test_success_creates_one_document(gateway, dah):
    response = pay()

    assert response.status_code == 200
    fields = tags(response)
    assert fields["result"] == "0"
    assert fields["txn_id"] == "1234567"
    assert fields["sum"] == "10.45"
    assert 0 < len(fields["prv_txn"]) <= 20
    assert len(fields["prv_txn_date"]) == 19
    [call] = dah.calls
    assert call.method == "POST"
    assert call.url.path == "/v1/document/money"
    body = __import__("json").loads(call.content)
    assert body == {
        "number": "1234567",
        "date": "2005-08-15T12:01",
        "comment": 'Оплата внесків ОСББ "М16", о/р: 160128',
        "apartments": [
            {"apartmentId": "a128", "flowItemId": "flow", "amount": "10.45"}
        ],
    }
    payment = gateway.journal.get("1234567")
    assert payment.state is State.DONE
    assert payment.dah_document_id == "doc"
    # ``pay`` does not leave an answer to ``check`` behind.
    # ``pay`` не лишає після себе відповіді на ``check``.
    assert gateway.journal.get_check("1234567") is None


@pytest.mark.parametrize(
    ("pay_type", "account", "comment"),
    [
        ("2", "128", "Разовий внесок на розвиток ОСББ, кв. 128"),
        ("3", "160128", "Додатковий внесок (комірка), кв. 128"),
        ("4", "160128", "Відшкодування витрат на пальне, кв. 128"),
        ("5", "160128", "Перерозподіл витрат на СБЖ, кв. 128"),
    ],
)
def test_comment_follows_the_service(gateway, dah, pay_type, account, comment):
    pay({"pay_type": pay_type, "account": account})

    assert __import__("json").loads(dah.calls[0].content)["comment"] == comment


def test_repeated_txn_id_is_never_sent_twice(gateway, dah):
    first = pay()
    again = pay()
    third = pay()

    assert result(first) == result(again) == result(third) == "0"
    assert tags(first)["prv_txn"] == tags(again)["prv_txn"]
    assert tags(first)["prv_txn_date"] == tags(again)["prv_txn_date"]
    assert len(dah.calls) == 1


@pytest.mark.parametrize(
    "change",
    [{"sum": "11.00"}, {"account": "160129"}, {"pay_type": "3"}],
)
def test_txn_id_with_other_data_is_refused(gateway, dah, change):
    pay()

    response = pay(change)

    assert result(response) == "2"
    assert len(dah.calls) == 1
    assert gateway.journal.get("1234567").state is State.DONE


@pytest.mark.parametrize(
    "fake",
    [
        status(401, "invalid_access_token"),
        status(403, "access_denied_api_disabled"),
        status(403, "access_denied_by_tariff"),
        failing(httpx.ConnectError),
        failing(httpx.ConnectTimeout),
    ],
)
def test_when_dah_certainly_created_nothing_the_payment_is_queued(gateway, fake):
    fill(gateway)
    use(gateway, fake)

    first = pay()
    again = pay()

    assert result(first) == result(again) == "0"
    assert gateway.journal.get("1234567").state is State.QUEUED
    # One attempt only: the payment is not pushed to DAH later by itself.
    # Лише одна спроба: платіж потім сам у ДАХ не надсилається.
    assert len(fake.calls) == 1


def test_busy_dah_is_asked_again_and_the_payment_is_not_queued(gateway):
    fill(gateway)
    answers = iter(
        [
            httpx.Response(409, json={"message": "open_api_document_in_progress"}),
            httpx.Response(200, json={"id": "doc"}),
        ]
    )
    fake = FakeDah(lambda request: next(answers))
    use(gateway, fake)

    busy = pay()

    assert result(busy) == "1"
    assert gateway.journal.get("1234567").state is State.NEW
    assert len(fake.calls) == 1

    retry = pay()
    after = pay()

    assert result(retry) == result(after) == "0"
    assert gateway.journal.get("1234567").state is State.DONE
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    "fake",
    [
        status(400, "open_api_flow_item_id_invalid"),
        status(406, "argument_type_mismatch"),
    ],
)
def test_refusal_of_dah_is_final(gateway, fake):
    fill(gateway)
    use(gateway, fake)

    first = pay()
    again = pay()

    assert result(first) == result(again) == "2"
    assert gateway.journal.get("1234567").state is State.FAILED
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "fake",
    [
        failing(httpx.ReadTimeout),
        failing(httpx.WriteTimeout),
        failing(httpx.RemoteProtocolError),
        status(500),
        status(502),
        status(404),
        FakeDah(lambda request: httpx.Response(200, text="not json")),
        FakeDah(lambda request: httpx.Response(200, json={})),
    ],
)
def test_unknown_result_is_never_sent_again(gateway, fake):
    fill(gateway)
    use(gateway, fake)

    first = pay()
    again = pay()
    third = pay()

    assert result(first) == result(again) == result(third) == "90"
    assert gateway.journal.get("1234567").state is State.UNKNOWN
    assert len(fake.calls) == 1


def test_a_bug_in_the_client_leaves_the_result_unknown(gateway):
    fill(gateway)

    def broken(request):
        raise RuntimeError("bug")

    use(gateway, FakeDah(broken))

    assert result(pay()) == "90"
    assert gateway.journal.get("1234567").state is State.UNKNOWN


def test_restart_during_sending_does_not_send_again(gateway, tmp_path):
    fill(gateway)
    gateway.journal.register(
        __import__("mob_gateway").parse_request(PAY),
    )
    gateway.journal.start_sending(
        "1234567", Document("1234567", "2005-08-15T12:01", "c", "a128", "flow")
    )
    fake = FakeDah()
    # A new process opens the same database file.
    # Новий процес відкриває той самий файл бази.
    restarted = Gateway.open(tmp_path / "payments.sqlite3", dah=fake.client)
    app.dependency_overrides[get_gateway] = lambda: restarted

    first = pay()
    again = pay()

    assert result(first) == result(again) == "90"
    assert fake.calls == []
    assert restarted.journal.get("1234567").state is State.SENDING


def test_parallel_requests_send_one_document(gateway):
    fill(gateway)
    fake = FakeDah(delay=0.3)
    use(gateway, fake)
    workers = 8
    barrier = threading.Barrier(workers)
    answers = []

    def attempt():
        barrier.wait()
        answers.append(result(pay()))

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(fake.calls) == 1
    assert set(answers) <= {"0", "90"}
    assert "0" in answers
    assert result(pay()) == "0"
    assert len(fake.calls) == 1


def test_database_failure_after_sending_is_pending(gateway, monkeypatch):
    fill(gateway)
    fake = FakeDah()
    database = use(gateway, fake)

    def broken(txn_id, document_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(database.journal, "mark_done", broken)

    first = pay()
    monkeypatch.undo()
    again = pay()

    assert result(first) == "90"
    assert result(again) == "90"
    assert len(fake.calls) == 1
    assert gateway.journal.get("1234567").state is State.SENDING


def test_database_failure_before_sending_is_pending(gateway, monkeypatch):
    fill(gateway)
    fake = FakeDah()
    database = use(gateway, fake)

    def broken(txn_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(database.journal, "get", broken)

    assert result(pay()) == "90"
    assert fake.calls == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"account": "160999"}, "5"),
        ({"account": "12345"}, "5"),
        ({"pay_type": "9"}, "2"),
        ({"sum": "0.00"}, "2"),
        ({"sum": "100000.01"}, "2"),
        ({"txn_date": "bad"}, "2"),
    ],
)
def test_refused_payments_never_reach_dah(gateway, dah, change, expected):
    response = pay(change)

    assert result(response) == expected
    assert dah.calls == []


def test_unknown_apartment_is_remembered_as_a_failure(gateway, dah):
    first = pay({"account": "160999"})
    again = pay({"account": "160999"})

    assert result(first) == result(again) == "5"
    assert gateway.journal.get("1234567").state is State.FAILED
    assert dah.calls == []


def test_unlinked_service_does_not_accept_money(gateway):
    fill(gateway, link=(1,))
    fake = FakeDah()
    use(gateway, fake)

    assert result(pay({"pay_type": "4"})) == "7"
    assert fake.calls == []


def test_empty_dictionaries_are_temporary_and_not_remembered(gateway):
    gateway.services.link(1, "flow", known={"flow"})
    fake = FakeDah()
    use(gateway, fake)

    assert result(pay()) == "1"
    assert gateway.journal.get("1234567") is None
    assert fake.calls == []


def test_the_sum_is_returned_with_two_decimals(gateway, dah):
    assert tags(pay({"sum": "152"}))["sum"] == "152.00"
    assert (
        __import__("json").loads(dah.calls[0].content)["apartments"][0]["amount"]
        == "152.00"
    )


@pytest.mark.parametrize("address", [("8.8.8.8", 1), ("127.0.0.1", 1)])
def test_other_addresses_cannot_pay(gateway, dah, address):
    for path in ("/monobank/", "/monobank/test/"):
        assert pay(path=path, address=address).status_code == 403

    assert dah.calls == []
    assert gateway.journal.get("1234567") is None


def test_test_point_records_but_never_reaches_dah(gateway, dah):
    first = pay(path="/monobank/test/")
    again = pay(path="/monobank/test/")

    assert result(first) == result(again) == "0"
    assert dah.calls == []
    assert gateway.journal.get("1234567") is None
    assert gateway.test_journal.get("1234567").state is State.DONE


def test_test_point_validates_like_the_real_one(gateway, dah):
    assert result(pay({"account": "160999"}, path="/monobank/test/")) == "5"
    assert result(pay({"sum": "0.0"}, path="/monobank/test/")) == "2"
    assert dah.calls == []


def test_same_txn_id_on_both_points_is_independent(gateway, dah):
    pay(path="/monobank/test/")

    real = pay()

    assert result(real) == "0"
    assert len(dah.calls) == 1
    assert gateway.journal.get("1234567").state is State.DONE
    assert gateway.test_journal.get("1234567").state is State.DONE


def test_errors_use_the_short_answer(gateway, dah):
    fields = tags(pay({"account": "160999"}))

    assert set(fields) == {"txn_id", "result", "comment"}
