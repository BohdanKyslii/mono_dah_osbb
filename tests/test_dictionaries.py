"""Tests of the local copy of DAH dictionaries; no network.

Тести локальної копії довідників ДАХ; без мережі.
"""

import sqlite3

import httpx
import pytest
from pydantic import SecretStr

import dictionaries
from dah import Apartment, DahClient, DahUnavailableError, FlowItem, Service
from dictionaries import Dictionaries, sync

APARTMENTS = [
    {
        "id": "a1",
        "name": "кв. 128",
        "personalAccountNumber": "160128",
        "apartmentData": {"apartmentType": "Квартира", "apartmentNumber": "128"},
    },
    {"id": "a2", "personalAccountNumber": "160129"},
    {"id": "a3", "personalAccountNumber": "160130"},
    {"id": "a4", "personalAccountNumber": "160130"},
    {"id": "a5"},
]
ANSWERS = {
    "apartments": APARTMENTS,
    "flowitems": [{"id": "f1", "name": "Внески", "accrualType": "MAINTENANCE"}],
    "services": [{"id": "s1", "name": "Утримання"}],
}


def client(answers=ANSWERS):
    def handler(request):
        assert request.method == "GET"
        body = answers[request.url.path.rsplit("/", 1)[-1]]
        if body is None:
            return httpx.Response(500)
        return httpx.Response(200, json=body)

    return DahClient(
        "https://dah.invalid", SecretStr("fake"), transport=httpx.MockTransport(handler)
    )


@pytest.fixture
def store(tmp_path):
    return Dictionaries(tmp_path / "data" / "payments.sqlite3")


def test_empty_copy(store):
    assert store.synced_at() is None
    assert store.apartments() == []
    assert store.find_apartment("160128") is None


def test_sync_copies_all_dictionaries(store):
    sync(client(), store)

    assert store.synced_at() is not None
    assert len(store.apartments()) == len(APARTMENTS)
    assert store.flow_items() == [FlowItem("f1", "Внески", "MAINTENANCE")]
    assert store.services() == [Service("s1", "Утримання")]
    assert store.find_apartment("160128") == Apartment(
        "a1", "160128", "кв. 128", "Квартира", "128"
    )


@pytest.mark.parametrize("account", ["", "128", "160999", "160130"])
def test_unknown_or_ambiguous_account_is_not_found(store, account):
    sync(client(), store)

    assert store.find_apartment(account) is None


def test_repeated_sync_does_not_duplicate(store):
    sync(client(), store)
    sync(client(), store)

    assert len(store.apartments()) == len(APARTMENTS)
    assert len(store.flow_items()) == 1
    assert len(store.services()) == 1


def test_removed_record_disappears(store):
    sync(client(), store)

    sync(client(ANSWERS | {"apartments": APARTMENTS[:1]}), store)

    assert [apartment.id for apartment in store.apartments()] == ["a1"]


@pytest.mark.parametrize(
    "broken",
    [
        {"apartments": None},
        {"flowitems": None},
        {"services": None},
        {"apartments": []},
        {"flowitems": []},
        # The same id twice breaks the write in the middle of the transaction.
        # Той самий id двічі зриває запис посеред транзакції.
        {"services": [{"id": "s1"}, {"id": "s1"}]},
    ],
)
def test_failure_keeps_the_previous_copy(store, broken):
    sync(client(), store)
    before = (store.apartments(), store.flow_items(), store.services())

    with pytest.raises((DahUnavailableError, sqlite3.IntegrityError)):
        sync(client(ANSWERS | broken), store)

    assert (store.apartments(), store.flow_items(), store.services()) == before


def test_summary_has_counts_but_no_accounts(store):
    summary = sync(client(), store)

    assert (summary.apartments, summary.flow_items, summary.services) == (5, 1, 1)
    assert summary.expected_format == 4
    assert summary.without_account == 1
    assert summary.duplicated_accounts == 1


def test_command_without_token_fails_and_sends_nothing(tmp_path, monkeypatch, capsys):
    from mob_gateway import settings

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "db.sqlite3"))
    monkeypatch.setattr(settings, "dah_api_token", SecretStr(""))

    assert dictionaries.main() == 1
    assert "DAH_API_TOKEN" in capsys.readouterr().err


def test_command_explains_a_disabled_api(tmp_path, monkeypatch, capsys):
    from mob_gateway import settings

    def refuse(request):
        return httpx.Response(403, json={"message": "access_denied_api_disabled"})

    monkeypatch.setattr(settings, "db_path", str(tmp_path / "db.sqlite3"))
    monkeypatch.setattr(settings, "dah_api_token", SecretStr("fake"))
    monkeypatch.setattr(
        dictionaries,
        "DahClient",
        lambda url, token, timeout: DahClient(
            url, token, timeout=timeout, transport=httpx.MockTransport(refuse)
        ),
    )

    assert dictionaries.main() == 1

    error = capsys.readouterr().err
    assert "access_denied_api_disabled" in error
    assert "вимкнено" in error
    assert "DAH_API_TOKEN" not in error


def test_ukrainian_text_is_utf8_in_a_pipe(monkeypatch):
    import io
    import sys

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))

    dictionaries.utf8_output()
    print("Приміщень")
    sys.stdout.flush()

    assert raw.getvalue().decode("utf-8").strip() == "Приміщень"
