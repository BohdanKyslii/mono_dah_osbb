"""Tests of the payments file for the site.

Тести файла з платежами для сайту.
"""

import json
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest

import site_export
from dah import Apartment, FlowItem
from journal import Document, Journal
from mob_gateway import parse_request

DOCUMENT = Document("1", "2026-12-01T12:00", "c", "a1", "flow")
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def make(gateway, txn_id, finish, account="160128", amount="10.45", pay_type=4):
    journal = gateway.journal
    journal.register(
        parse_request(
            {
                "command": "pay",
                "txn_id": txn_id,
                "txn_date": "20261130152247",
                "account": account,
                "sum": amount,
                "pay_type": str(pay_type),
            }
        )
    )
    if finish == "new":
        return
    journal.start_sending(txn_id, DOCUMENT)
    if finish == "queued":
        journal.mark_queued(txn_id)
    elif finish in ("done", "cancelled"):
        journal.mark_done(txn_id, "doc-" + txn_id)
        if finish == "cancelled":
            journal.mark_cancelled(txn_id)
    elif finish == "unknown":
        journal.mark_unknown(txn_id)
    elif finish == "failed":
        journal.mark_failed(txn_id, 2, "no")


def built(gateway):
    return site_export.build(
        gateway.journal, gateway.dictionaries, gateway.services, NOW
    )


@pytest.fixture
def filled(gateway):
    gateway.dictionaries.replace(
        [Apartment("a128", "160128", "", "", "128")],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    return gateway


def test_the_file_describes_itself(filled):
    content = built(filled)

    assert content["version"] == 1
    assert content["generated_at"] == "2026-12-03T12:00:00+00:00"
    assert content["count"] == 0
    assert content["payments"] == []
    assert [s["pay_type"] for s in content["services"]] == [1, 2, 3, 4, 5]
    assert content["services"][3]["name"] == "Відшкодування витрат на пальне"


def test_a_payment_has_everything_the_site_needs(filled):
    make(filled, "7261201223710", "done")

    [payment] = built(filled)["payments"]

    assert payment == {
        "number": "1",
        "txn_id": "7261201223710",
        "paid_at": "2026-11-30T15:22:47",
        "accepted_at": payment["accepted_at"],
        "account": "160128",
        "flat": "128",
        "pay_type": 4,
        "service": "Відшкодування витрат на пальне",
        "amount": "10.45",
        "status": "in_dah",
        "dah_document": "doc-7261201223710",
    }
    assert payment["accepted_at"].startswith("20")


def test_every_state_has_its_status(filled):
    for txn_id, finish in (
        ("1", "done"),
        ("2", "queued"),
        ("3", "unknown"),
        ("4", "cancelled"),
    ):
        make(filled, txn_id, finish)

    statuses = [p["status"] for p in built(filled)["payments"]]

    assert statuses == ["in_dah", "not_in_dah", "unknown", "cancelled"]


def test_refused_unfinished_and_test_payments_are_not_in_the_file(filled):
    make(filled, "1", "failed")
    make(filled, "2", "new")
    make(filled, "3", "done")
    test = Journal(filled.journal._path, test=True)
    test.register(
        parse_request(
            {
                "command": "pay",
                "txn_id": "9",
                "txn_date": "20261130152247",
                "account": "160128",
                "sum": "9",
                "pay_type": "4",
            }
        )
    )
    test.accept_test("9")

    assert [p["txn_id"] for p in built(filled)["payments"]] == ["3"]


def test_a_payment_stuck_in_sending_is_shown_as_unknown(filled):
    import sqlite3

    make(filled, "1", "new")
    filled.journal.start_sending("1", DOCUMENT)
    assert built(filled)["payments"] == []

    with sqlite3.connect(filled.journal._path) as connection:
        connection.execute(
            "UPDATE payments SET created_at = ?",
            ((NOW - timedelta(hours=2)).isoformat(),),
        )
    connection.close()

    [payment] = built(filled)["payments"]
    assert payment["status"] == "unknown"


def test_the_file_has_no_personal_data(filled):
    make(filled, "1", "done")

    text = json.dumps(built(filled), ensure_ascii=False).lower()

    # "name" is allowed only for the names of the services, not for people.
    # "name" дозволено лише для назв послуг, не для людей.
    for word in ("phone", "tel", "fio", "email", "password", "token", "owner"):
        assert f'"{word}"' not in text, word
    [payment] = built(filled)["payments"]
    assert set(payment) == {
        "number",
        "txn_id",
        "paid_at",
        "accepted_at",
        "account",
        "flat",
        "pay_type",
        "service",
        "amount",
        "status",
        "dah_document",
    }


def test_sums_are_strings_so_that_nothing_is_rounded(filled):
    make(filled, "1", "done", amount="1.10")
    make(filled, "2", "done", amount="99999.99")

    assert [p["amount"] for p in built(filled)["payments"]] == ["1.10", "99999.99"]


def test_payments_are_in_the_order_they_were_accepted(filled):
    for txn_id in ("30", "20", "10"):
        make(filled, txn_id, "done")

    assert [p["txn_id"] for p in built(filled)["payments"]] == ["30", "20", "10"]


def test_write_replaces_the_file_at_once_and_keeps_no_leftovers(tmp_path):
    target = tmp_path / "export" / "payments.json"
    site_export.write(target, {"version": 1, "n": "Платежі"})
    site_export.write(target, {"version": 1, "n": "нове"})

    assert json.loads(target.read_text(encoding="utf-8")) == {"version": 1, "n": "нове"}
    assert "Платежі" not in target.read_text(encoding="utf-8")
    assert [p.name for p in target.parent.iterdir()] == ["payments.json"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_file_is_readable_by_the_group_only(tmp_path):
    target = tmp_path / "payments.json"
    site_export.write(target, {})

    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_a_failed_write_leaves_the_old_file_untouched(tmp_path):
    target = tmp_path / "payments.json"
    site_export.write(target, {"v": "old"})

    with pytest.raises(TypeError):
        site_export.write(target, {"v": object()})

    assert json.loads(target.read_text(encoding="utf-8")) == {"v": "old"}
    assert not list(tmp_path.glob(".payments-*"))


def test_command_writes_the_file(filled, tmp_path, monkeypatch, capsys):
    from mob_gateway import settings

    make(filled, "1", "done")
    target = tmp_path / "out" / "payments.json"
    monkeypatch.setattr(settings, "db_path", str(filled.journal._path))
    monkeypatch.setattr(settings, "site_export_path", str(target))

    assert site_export.main() == 0

    assert json.loads(target.read_text(encoding="utf-8"))["count"] == 1
    assert "Записано платежів: 1" in capsys.readouterr().out


def test_command_reports_a_write_failure(filled, tmp_path, monkeypatch, capsys):
    from mob_gateway import settings

    blocked = tmp_path / "not-a-directory"
    blocked.write_text("x")
    monkeypatch.setattr(settings, "db_path", str(filled.journal._path))
    monkeypatch.setattr(settings, "site_export_path", str(blocked / "payments.json"))

    assert site_export.main() == 1

    assert "не записано" in capsys.readouterr().err
