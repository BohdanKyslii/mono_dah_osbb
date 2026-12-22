"""Tests for reading the payer data written by the site.

All names are invented.

Тести читання даних платників від сайту. Усі імена вигадані.
"""

import json
import logging
import os
from decimal import Decimal

import pytest

from payers import MAX_FILE_BYTES, Payers

GOOD = {
    "version": 1,
    "generated_at": "2026-12-22T10:00:00+00:00",
    "report_date": "2026-12-20",
    "accounts": {
        "160128": {
            "address": "Під'їзд 1, квартира 128",
            "names": "Іванов І. І., Петренко П.",
            "debts": {"1": "155.48", "2": "0.00", "4": "10.00"},
        }
    },
}


def write(path, data):
    path.write_text(
        data if isinstance(data, str) else json.dumps(data, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_payer_is_read(tmp_path):
    payer = Payers(write(tmp_path / "a.json", GOOD)).get("160128")
    assert payer is not None
    assert payer.names == "Іванов І. І., Петренко П."
    assert payer.address == "Під'їзд 1, квартира 128"
    assert payer.debt(1) == Decimal("155.48")
    assert payer.debt(2) == Decimal("0.00")


def test_unknown_account_has_no_data(tmp_path):
    assert Payers(write(tmp_path / "a.json", GOOD)).get("160999") is None


def test_service_missing_from_the_file_is_unknown_not_zero(tmp_path):
    payer = Payers(write(tmp_path / "a.json", GOOD)).get("160128")
    assert payer is not None
    assert payer.debt(3) is None


def test_empty_path_switches_off(tmp_path):
    assert Payers("").get("160128") is None


def test_missing_file_means_no_data_and_is_reported_once(tmp_path, caplog):
    payers = Payers(tmp_path / "none.json")
    with caplog.at_level(logging.WARNING, logger="mob_gateway"):
        assert payers.get("160128") is None
        assert payers.get("160128") is None
    assert len([r for r in caplog.records if "not available" in r.message]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '"text"',
        json.dumps({"version": 2, "accounts": {}}),
        json.dumps({"accounts": {}}),
        json.dumps({"version": 1}),
        json.dumps({"version": 1, "accounts": []}),
    ],
)
def test_unusable_file_means_no_data(tmp_path, text):
    assert Payers(write(tmp_path / "a.json", text)).get("160128") is None


def test_broken_file_is_logged_without_its_content(tmp_path, caplog):
    path = write(tmp_path / "a.json", "секрет Іванов {")
    with caplog.at_level(logging.WARNING, logger="mob_gateway"):
        Payers(path).get("160128")
    assert "Іванов" not in caplog.text
    assert "секрет" not in caplog.text
    assert "JSONDecodeError" in caplog.text


def test_binary_garbage_does_not_raise(tmp_path):
    path = tmp_path / "a.json"
    path.write_bytes(b"\xff\xfe\x00\x01")
    assert Payers(path).get("160128") is None


def test_oversized_file_is_ignored(tmp_path):
    path = write(tmp_path / "a.json", GOOD)
    with path.open("ab") as handle:
        handle.write(b" " * MAX_FILE_BYTES)
    assert Payers(path).get("160128") is None


def test_bad_entries_are_skipped_good_ones_stay(tmp_path):
    data = {
        "version": 1,
        "accounts": {
            "160001": "oops",
            "160002": {"names": 5, "address": None, "debts": []},
            "160003": GOOD["accounts"]["160128"],
        },
    }
    payers = Payers(write(tmp_path / "a.json", data))
    assert payers.get("160001") is None
    assert payers.get("160003") is not None
    odd = payers.get("160002")
    assert odd is not None
    assert (odd.names, odd.address, odd.debts) == ("", "", {})


@pytest.mark.parametrize("value", ["abc", "-5.00", "NaN", "Infinity", 7, None, ""])
def test_bad_debt_is_dropped_not_guessed(tmp_path, value):
    data = {"version": 1, "accounts": {"160001": {"debts": {"1": value, "2": "3.00"}}}}
    payer = Payers(write(tmp_path / "a.json", data)).get("160001")
    assert payer is not None
    assert payer.debt(1) is None
    assert payer.debt(2) == Decimal("3.00")


def test_bad_service_key_is_dropped(tmp_path):
    data = {"version": 1, "accounts": {"160001": {"debts": {"x": "1.00", "1": "2.00"}}}}
    payer = Payers(write(tmp_path / "a.json", data)).get("160001")
    assert payer is not None
    assert payer.debts == {1: Decimal("2.00")}


def test_spaces_in_text_are_collapsed(tmp_path):
    data = {
        "version": 1,
        "accounts": {"160001": {"names": "  А   Б. ", "address": " х  у "}},
    }
    payer = Payers(write(tmp_path / "a.json", data)).get("160001")
    assert payer is not None
    assert (payer.names, payer.address) == ("А Б.", "х у")


def test_changed_file_is_read_again(tmp_path):
    path = write(tmp_path / "a.json", GOOD)
    payers = Payers(path)
    first = payers.get("160128")
    assert first is not None and first.debt(1) == Decimal("155.48")
    changed = json.loads(json.dumps(GOOD))
    changed["accounts"]["160128"]["debts"]["1"] = "20.00"
    write(path, changed)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    second = payers.get("160128")
    assert second is not None and second.debt(1) == Decimal("20.00")


def test_file_that_appears_later_is_picked_up(tmp_path):
    path = tmp_path / "a.json"
    payers = Payers(path)
    assert payers.get("160128") is None
    write(path, GOOD)
    assert payers.get("160128") is not None


def test_file_that_breaks_later_means_no_data(tmp_path):
    path = write(tmp_path / "a.json", GOOD)
    payers = Payers(path)
    assert payers.get("160128") is not None
    write(path, "broken")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    assert payers.get("160128") is None
