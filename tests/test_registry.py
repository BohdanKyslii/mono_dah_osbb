"""Tests of the file of payments for the accountant; no real mail.

Тести файла платежів для бухгалтера; без справжньої пошти.
"""

import smtplib
import struct
from datetime import date, datetime
from decimal import Decimal
from email.message import EmailMessage

import pytest
from pydantic import SecretStr

import registry
from dah import Apartment, FlowItem
from journal import Document, Journal
from mob_gateway import Settings, parse_request
from registry import Exports, Line, dbf_bytes

DOCUMENT = Document("1", "2026-12-01T12:00", "c", "a1", "flow")
SAMPLE_FIELDS = [
    ("PAYERIDENT", "C", 50, 0),
    ("FIO", "C", 50, 0),
    ("STREET", "C", 100, 0),
    ("BUILDING", "C", 10, 0),
    ("FLAT", "C", 10, 0),
    ("SERVICECOD", "C", 15, 0),
    ("SUM", "N", 13, 2),
    ("PAY_DATE", "D", 8, 0),
    ("PAY_TIME", "C", 8, 0),
    ("COMMISSION", "N", 8, 2),
]


def parse(data):
    """Read a dBase file independently of the writer.

    Читає файл dBase незалежно від коду, що його пише.
    """
    version, year, month, day, count, header, record = struct.unpack(
        "<BBBBIHH", data[:12]
    )
    fields, position = [], 32
    while data[position] != 0x0D:
        name = data[position : position + 11].split(b"\0")[0].decode()
        fields.append(
            (name, chr(data[position + 11]), data[position + 16], data[position + 17])
        )
        position += 32
    rows = []
    for index in range(count):
        chunk = data[header + index * record : header + (index + 1) * record]
        offset, row = 1, {"deleted": chunk[0:1] == b"*"}
        for name, _, length, _ in fields:
            row[name] = chunk[offset : offset + length].decode("cp866").strip()
            offset += length
        rows.append(row)
    return {
        "version": version,
        "date": (1900 + year, month, day),
        "count": count,
        "header": header,
        "record": record,
        "fields": fields,
        "rows": rows,
        "tail": data[header + count * record :],
    }


def line(account="160128", amount="1.00", service="4"):
    return Line(
        account=account,
        flat=account[3:].lstrip("0"),
        service_code=service,
        amount=Decimal(amount),
        paid_at=datetime(2026, 11, 30, 15, 22, 47),
    )


def test_file_has_the_structure_of_the_sample():
    data = parse(dbf_bytes([line(), line("160277", "1500")], date(2026, 12, 1)))

    assert data["version"] == 3
    assert data["date"] == (2026, 12, 1)
    assert data["count"] == 2
    assert data["header"] == 353
    assert data["record"] == 273
    assert data["fields"] == SAMPLE_FIELDS
    assert data["tail"] == b"\x1a"


def test_line_content():
    [row] = parse(dbf_bytes([line("160128", "1500", "5")], date(2026, 12, 1)))["rows"]

    assert row["deleted"] is False
    assert row["PAYERIDENT"] == "160128"
    assert row["FIO"] == ""
    assert row["STREET"] == "вул. Милославська"
    assert row["BUILDING"] == "16"
    assert row["FLAT"] == "128"
    assert row["SERVICECOD"] == "5"
    assert row["SUM"] == "1500.00"
    assert row["PAY_DATE"] == "20261130"
    assert row["PAY_TIME"] == "15:22:47"
    assert row["COMMISSION"] == "0.00"


def test_numbers_are_right_aligned_and_text_is_left_aligned():
    data = dbf_bytes([line(amount="2.5")], date(2026, 12, 1))
    record = data[353 : 353 + 273]

    assert record[0:1] == b" "
    assert record[1:7] == b"160128"
    assert record[1:51].endswith(b" ")
    assert record[236:249] == b"         2.50"
    assert record[265:273] == b"    0.00"


def test_an_empty_file_is_still_a_valid_file():
    data = parse(dbf_bytes([], date(2026, 12, 1)))

    assert (data["count"], data["rows"], data["tail"]) == (0, [], b"\x1a")


def test_too_big_a_sum_is_refused_instead_of_cut():
    with pytest.raises(ValueError):
        dbf_bytes([line(amount="12345678901.00")], date(2026, 12, 1))


def test_the_file_name():
    export = Exports.__new__(Exports)  # only the name is needed
    del export
    from registry import Export

    name = Export(7, date(2026, 12, 1), ("1",), sent=False).file_name("46613142")

    assert name == "46613142_20261201_7.dbf"


# --- sending ---------------------------------------------------------------


class FakeMail:
    """A mail server that remembers the messages and can fail.

    Поштовий сервер, що запам'ятовує листи й може відмовляти.
    """

    def __init__(self, fail=False):
        """Remember letters. / Запам'ятовує листи."""
        self.messages: list[EmailMessage] = []
        self.logins: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, config):
        """Connect: always to this server. / З'єднання: завжди з цим сервером."""
        return self

    def __enter__(self):
        """Enter the connection. / Вхід у з'єднання."""
        return self

    def __exit__(self, *args):
        """Leave the connection. / Вихід із з'єднання."""
        return False

    def login(self, user, password):
        """Remember the login. / Запам'ятовує вхід."""
        self.logins.append((user, password))

    def send_message(self, message):
        """Remember the letter or fail. / Запам'ятовує лист або відмовляє."""
        if self.fail:
            raise smtplib.SMTPServerDisconnected("down")
        self.messages.append(message)


def config(**changes):
    values = {
        "smtp_host": "mail.invalid",
        "registry_from": "from@invalid",
        "registry_to": "to@invalid",
        "registry_edrpou": "46613142",
    }
    return Settings(**(values | changes))


def make_queued(gateway, txn_id, account="160128", amount="10.45", pay_type=4):
    request = parse_request(
        {
            "command": "pay",
            "txn_id": txn_id,
            "txn_date": "20261130152247",
            "account": account,
            "sum": amount,
            "pay_type": str(pay_type),
        }
    )
    gateway.journal.register(request)
    gateway.journal.start_sending(txn_id, DOCUMENT)
    gateway.journal.mark_queued(txn_id)


def go(gateway, mail, today=date(2026, 12, 1), **changes):
    return registry.run(
        gateway.journal,
        gateway.dictionaries,
        Exports(gateway.journal._path),
        config(**changes),
        today,
        connect=mail,
    )


@pytest.fixture
def filled(gateway):
    gateway.dictionaries.replace(
        [
            Apartment("a128", "160128", "", "", "128"),
            Apartment("a277", "160277", "", "", "277"),
        ],
        [FlowItem("flow", "Внески", "MAINTENANCE")],
        [],
    )
    return gateway


def attachment(message):
    [part] = list(message.iter_attachments())
    return part.get_filename(), part.get_content()


def test_a_queued_payment_is_sent_in_a_file(filled):
    make_queued(filled, "1")
    mail = FakeMail()

    names = go(filled, mail)

    assert names == ["46613142_20261201_1.dbf"]
    [message] = mail.messages
    assert message["From"] == "from@invalid"
    assert message["To"] == "to@invalid"
    name, content = attachment(message)
    assert name == "46613142_20261201_1.dbf"
    [row] = parse(content)["rows"]
    assert (row["PAYERIDENT"], row["SUM"], row["SERVICECOD"]) == (
        "160128",
        "10.45",
        "4",
    )
    assert row["FLAT"] == "128"
    assert "Платежів: 1" in message.get_body().get_content()


def test_only_queued_payments_of_the_real_area_go_into_the_file(filled):
    make_queued(filled, "1")
    for txn_id, finish in (("2", "done"), ("3", "failed"), ("4", "unknown")):
        request = parse_request(
            {
                "command": "pay",
                "txn_id": txn_id,
                "txn_date": "20261130152247",
                "account": "160128",
                "sum": "5",
                "pay_type": "1",
            }
        )
        filled.journal.register(request)
        filled.journal.start_sending(txn_id, DOCUMENT)
        if finish == "done":
            filled.journal.mark_done(txn_id, "doc")
        elif finish == "failed":
            filled.journal.mark_failed(txn_id, 2, "no")
        else:
            filled.journal.mark_unknown(txn_id)
    test = Journal(filled.journal._path, test=True)
    test.register(
        parse_request(
            {
                "command": "pay",
                "txn_id": "5",
                "txn_date": "20261130152247",
                "account": "160128",
                "sum": "9",
                "pay_type": "1",
            }
        )
    )
    mail = FakeMail()

    go(filled, mail)

    [message] = mail.messages
    rows = parse(attachment(message)[1])["rows"]
    assert [row["SUM"] for row in rows] == ["10.45"]


def test_no_payments_no_mail(filled):
    mail = FakeMail()

    assert go(filled, mail) == []
    assert mail.messages == []


def test_a_payment_goes_into_one_file_only(filled):
    make_queued(filled, "1")
    mail = FakeMail()

    go(filled, mail)
    again = go(filled, mail)
    make_queued(filled, "2", amount="7")
    third = go(filled, mail, today=date(2026, 12, 2))

    assert again == []
    assert third == ["46613142_20261202_2.dbf"]
    assert [row["SUM"] for row in parse(attachment(mail.messages[1])[1])["rows"]] == [
        "7.00"
    ]


def test_a_failed_send_is_repeated_with_the_same_name_and_content(filled):
    make_queued(filled, "1")
    broken = FakeMail(fail=True)
    with pytest.raises(smtplib.SMTPException):
        go(filled, broken)
    make_queued(filled, "2", amount="7")
    mail = FakeMail()

    names = go(filled, mail, today=date(2026, 12, 5))

    assert names == ["46613142_20261201_1.dbf", "46613142_20261205_2.dbf"]
    first = parse(attachment(mail.messages[0])[1])["rows"]
    assert [row["SUM"] for row in first] == ["10.45"]
    assert [row["SUM"] for row in parse(attachment(mail.messages[1])[1])["rows"]] == [
        "7.00"
    ]
    assert go(filled, FakeMail(), today=date(2026, 12, 6)) == []


def test_login_is_used_only_when_a_user_is_set(filled):
    make_queued(filled, "1")
    mail = FakeMail()

    go(filled, mail, smtp_user="user", smtp_password=SecretStr("secret"))

    assert mail.logins == [("user", "secret")]


def test_without_a_user_there_is_no_login(filled):
    make_queued(filled, "1")
    mail = FakeMail()

    go(filled, mail)

    assert mail.logins == []


def test_flat_is_taken_from_the_account_when_the_apartment_is_unknown(gateway):
    make_queued(gateway, "1", account="160045")
    mail = FakeMail()

    go(gateway, mail)

    assert parse(attachment(mail.messages[0])[1])["rows"][0]["FLAT"] == "45"


def test_missing_settings_are_named():
    assert registry.missing_settings(Settings()) == [
        "SMTP_HOST",
        "REGISTRY_FROM",
        "REGISTRY_TO",
        "REGISTRY_EDRPOU",
    ]
    assert registry.missing_settings(config()) == []
    assert registry.missing_settings(config(registry_to="  ")) == ["REGISTRY_TO"]


def test_command_without_settings_fails_and_names_them(capsys):
    assert registry.main() == 1

    error = capsys.readouterr().err
    assert "REGISTRY_EDRPOU" in error
    assert "SMTP_PASSWORD" not in error


def test_command_reports_a_mail_failure_without_details(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(registry, "settings", config(smtp_host="mail.invalid"))
    monkeypatch.setattr(registry.settings, "db_path", str(tmp_path / "db.sqlite3"))
    journal = Journal(tmp_path / "db.sqlite3")
    journal.register(
        parse_request(
            {
                "command": "pay",
                "txn_id": "1",
                "txn_date": "20261130152247",
                "account": "160128",
                "sum": "1",
                "pay_type": "4",
            }
        )
    )
    journal.start_sending("1", DOCUMENT)
    journal.mark_queued("1")

    def broken(settings):
        raise OSError("secret host details")

    monkeypatch.setattr(registry, "smtp_connection", broken)
    monkeypatch.setattr(registry.run, "__defaults__", (broken,))

    assert registry.main() == 1

    error = capsys.readouterr().err
    assert "OSError" in error
    assert "secret host details" not in error


def test_smtp_connection_uses_tls(monkeypatch):
    calls = []

    class Plain:
        def __init__(self, host, port, timeout):
            calls.append(("plain", host, port))

        def starttls(self):
            calls.append(("starttls",))

    class Secure:
        def __init__(self, host, port, timeout):
            calls.append(("ssl", host, port))

    monkeypatch.setattr(smtplib, "SMTP", Plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Secure)

    registry.smtp_connection(config(smtp_port=587))
    registry.smtp_connection(config(smtp_port=465))

    assert calls == [
        ("plain", "mail.invalid", 587),
        ("starttls",),
        ("ssl", "mail.invalid", 465),
    ]
