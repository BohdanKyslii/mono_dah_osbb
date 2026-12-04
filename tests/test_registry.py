"""Tests of the letter for the accountant; no real mail, no real DAH.

Тести листа бухгалтеру; без справжньої пошти й справжнього ДАХ.
"""

import io
import smtplib
import sqlite3
import struct
from datetime import date, datetime
from decimal import Decimal
from email.message import EmailMessage

import httpx
import pytest
from openpyxl import load_workbook
from pydantic import SecretStr

import registry
from config import Settings
from dah import Apartment, DahClient, FlowItem
from journal import Document, Journal, State
from mob_gateway import parse_request
from registry import Batch, Batches, Line, Row, dbf_bytes, xlsx_bytes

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


def test_the_file_names():
    batch = Batch(7, date(2026, 12, 1), ("1",))

    assert batch.file_name("46613142", "dbf") == "46613142_20261201_7.dbf"
    assert batch.file_name("46613142", "xlsx") == "46613142_20261201_7.xlsx"


# --- Excel ------------------------------------------------------------------


def row(state=State.DONE, amount="10.45", phones="", document="doc"):
    return Row(
        paid_at=datetime(2026, 11, 30, 15, 22, 47),
        txn_id="7261201223710",
        account="160128",
        flat="128",
        service="Відшкодування витрат на пальне",
        amount=Decimal(amount),
        state=state,
        dah_document=document,
        phones=phones,
    )


def sheets(data):
    book = load_workbook(io.BytesIO(data))
    return {name: list(book[name].values) for name in book.sheetnames}


def test_registry_sheet_has_the_agreed_columns_and_values():
    data = sheets(xlsx_bytes([row(phones="380501234567")]))

    header, first = data["Платежі"]
    assert header == (
        "Дата",
        "Час",
        "Номер операції",
        "Особовий рахунок",
        "Квартира",
        "Послуга",
        "Сума, грн",
        "Статус",
        "Документ ДАХ",
        "Телефон",
    )
    assert first == (
        "30.11.2026",
        "15:22:47",
        "7261201223710",
        "160128",
        "128",
        "Відшкодування витрат на пальне",
        10.45,
        "Передано в ДАХ автоматично",
        "doc",
        "380501234567",
    )


def test_every_state_has_its_own_text():
    rows = [row(state) for state in registry.STATUS_TEXT]

    statuses = [values[7] for values in sheets(xlsx_bytes(rows))["Платежі"][1:]]

    assert statuses == list(registry.STATUS_TEXT.values())
    assert len(set(statuses)) == 4


def test_summary_counts_and_adds_by_status():
    rows = [
        row(State.DONE, "10.45"),
        row(State.DONE, "5"),
        row(State.QUEUED, "7.10"),
        row(State.UNKNOWN, "1"),
    ]

    summary = {
        values[0]: values[1:] for values in sheets(xlsx_bytes(rows))["Підсумок"][1:]
    }

    assert summary["Передано в ДАХ автоматично"] == (2, 15.45)
    assert summary["НЕ в ДАХ: завантажте файл"] == (1, 7.10)
    assert summary["Невідомо, чи є в ДАХ: перевірте вручну"] == (1, 1)
    assert summary["Видалено з ДАХ"] == (0, 0)


def test_account_and_number_stay_text_in_excel():
    book = load_workbook(io.BytesIO(xlsx_bytes([row()])))
    sheet = book["Платежі"]

    assert sheet["C2"].data_type == "s"
    assert sheet["D2"].data_type == "s"
    assert sheet["G2"].data_type == "n"
    assert sheet["G2"].number_format == "0.00"


# --- sending ----------------------------------------------------------------


class FakeMail:
    """A mail server that remembers the letters and can fail.

    Поштовий сервер, що запам'ятовує листи й може відмовляти.
    """

    def __init__(self, fail=False):
        """Remember letters, fail on demand. / Запам'ятовує листи."""
        self.messages: list[EmailMessage] = []
        self.logins: list[tuple[str, str]] = []
        self.fail = fail

    def __call__(self, config):
        """Connect to this server. / З'єднується з цим сервером."""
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


def request(txn_id, account="160128", amount="10.45"):
    return parse_request(
        {
            "command": "pay",
            "txn_id": txn_id,
            "txn_date": "20261130152247",
            "account": account,
            "sum": amount,
            "pay_type": "4",
        }
    )


def make(gateway, txn_id, finish="queued", account="160128", amount="10.45"):
    journal = gateway.journal
    journal.register(request(txn_id, account, amount))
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


def go(gateway, mail, today=date(2026, 12, 1), phones=lambda: None, **changes):
    path = gateway.journal._path
    return registry.run(
        gateway.journal,
        gateway.dictionaries,
        gateway.services,
        Batches(path, "export"),
        Batches(path, "report"),
        config(**changes),
        today,
        connect=mail,
        phones=phones,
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


def attachments(message):
    return {
        part.get_filename(): part.get_content() for part in message.iter_attachments()
    }


def dbf_rows(message):
    [content] = [c for n, c in attachments(message).items() if n.endswith(".dbf")]
    return parse(content)["rows"]


def xlsx_rows(message):
    [content] = [c for n, c in attachments(message).items() if n.endswith(".xlsx")]
    return sheets(content)["Платежі"][1:]


def test_a_queued_payment_goes_into_the_registry_and_the_file(filled):
    make(filled, "1")
    mail = FakeMail()

    names = go(filled, mail)

    assert sorted(names) == ["46613142_20261201_1.dbf", "46613142_20261201_1.xlsx"]
    [message] = mail.messages
    assert message["From"] == "from@invalid"
    assert message["To"] == "to@invalid"
    assert "01.12.2026" in message["Subject"]
    [only] = dbf_rows(message)
    assert (only["PAYERIDENT"], only["SUM"], only["SERVICECOD"]) == (
        "160128",
        "10.45",
        "4",
    )
    assert only["FLAT"] == "128"
    [registry_row] = xlsx_rows(message)
    assert registry_row[7] == "НЕ в ДАХ: завантажте файл"
    assert "Файл .dbf містить 1" in message.get_body().get_content()


def test_automatic_payments_are_in_the_registry_only(filled):
    make(filled, "1", "done")
    mail = FakeMail()

    names = go(filled, mail)

    assert names == ["46613142_20261201_1.xlsx"]
    [message] = mail.messages
    [registry_row] = xlsx_rows(message)
    assert registry_row[7] == "Передано в ДАХ автоматично"
    assert registry_row[8] == "doc-1"
    assert "Файл .dbf" not in message.get_body().get_content()


def test_registry_has_everything_and_the_file_only_what_dah_misses(filled):
    make(filled, "1", "done")
    make(filled, "2", "queued", amount="7")
    make(filled, "3", "unknown", amount="3")
    make(filled, "4", "cancelled", amount="2")
    mail = FakeMail()

    go(filled, mail)

    [message] = mail.messages
    states = [values[7] for values in xlsx_rows(message)]
    assert states == [
        "Передано в ДАХ автоматично",
        "НЕ в ДАХ: завантажте файл",
        "Невідомо, чи є в ДАХ: перевірте вручну",
        "Видалено з ДАХ",
    ]
    assert [r["SUM"] for r in dbf_rows(message)] == ["7.00"]


@pytest.mark.parametrize("finish", ["failed", "new"])
def test_refused_and_unfinished_payments_are_not_reported(filled, finish):
    make(filled, "1", finish)
    mail = FakeMail()

    assert go(filled, mail) == []
    assert mail.messages == []


def test_test_payments_are_not_reported(filled):
    test = Journal(filled.journal._path, test=True)
    test.register(request("9", amount="9"))
    test.accept_test("9")
    mail = FakeMail()

    assert go(filled, mail) == []


def test_a_payment_stuck_in_sending_is_reported_as_unknown_but_a_fresh_one_is_not(
    filled,
):
    make(filled, "1", "unknown")
    filled.journal.register(request("2", amount="4"))
    filled.journal.start_sending("2", DOCUMENT)
    mail = FakeMail()

    go(filled, mail)

    assert [values[2] for values in xlsx_rows(mail.messages[0])] == ["1"]

    with sqlite3.connect(filled.journal._path) as connection:
        connection.execute(
            "UPDATE payments SET created_at = '2026-11-01T00:00:00+00:00'"
            " WHERE txn_id = '2'"
        )
    connection.close()
    go(filled, mail, today=date(2026, 12, 2))

    [stuck] = xlsx_rows(mail.messages[1])
    assert stuck[2] == "2"
    assert stuck[7] == "Невідомо, чи є в ДАХ: перевірте вручну"


def test_no_payments_no_letter(filled):
    mail = FakeMail()

    assert go(filled, mail) == []
    assert mail.messages == []


def test_a_payment_is_reported_once(filled):
    make(filled, "1")
    mail = FakeMail()

    go(filled, mail)
    again = go(filled, mail)
    make(filled, "2", "done", amount="7")
    third = go(filled, mail, today=date(2026, 12, 2))

    assert again == []
    assert third == ["46613142_20261202_2.xlsx"]
    assert len(mail.messages) == 2
    assert [v[2] for v in xlsx_rows(mail.messages[1])] == ["2"]


def test_a_failed_letter_is_replaced_by_one_with_old_and_new_payments(filled):
    make(filled, "1")
    with pytest.raises(smtplib.SMTPException):
        go(filled, FakeMail(fail=True))
    make(filled, "2", "done", amount="7")
    make(filled, "3", "queued", amount="5")
    mail = FakeMail()

    names = go(filled, mail, today=date(2026, 12, 2))

    assert len(mail.messages) == 1
    assert sorted(names) == ["46613142_20261202_2.dbf", "46613142_20261202_2.xlsx"]
    [message] = mail.messages
    assert [r["SUM"] for r in dbf_rows(message)] == ["10.45", "5.00"]
    assert [v[6] for v in xlsx_rows(message)] == [10.45, 7, 5]
    assert go(filled, FakeMail(), today=date(2026, 12, 3)) == []


def test_a_failed_letter_alone_is_sent_again_unchanged(filled):
    make(filled, "1")
    with pytest.raises(smtplib.SMTPException):
        go(filled, FakeMail(fail=True))
    mail = FakeMail()

    names = go(filled, mail, today=date(2026, 12, 5))

    assert sorted(names) == ["46613142_20261201_1.dbf", "46613142_20261201_1.xlsx"]
    assert len(mail.messages) == 1


def test_phones_come_from_dah_for_the_premises_of_the_payment(filled):
    make(filled, "1", "done")
    make(filled, "2", "done", account="160277")
    mail = FakeMail()

    go(filled, mail, phones=lambda: {"a128": ["380501234567", "380671112233"]})

    rows = xlsx_rows(mail.messages[0])
    assert rows[0][9] == "380501234567, 380671112233"
    assert rows[1][9] in (None, "")
    assert "недоступні" not in mail.messages[0].get_body().get_content()


def test_unavailable_phones_do_not_stop_the_letter(filled):
    make(filled, "1", "done")
    mail = FakeMail()

    go(filled, mail, phones=lambda: None)

    [message] = mail.messages
    assert xlsx_rows(message)[0][9] in (None, "")
    assert "Телефони з ДАХ зараз недоступні" in message.get_body().get_content()


def test_phones_are_not_asked_when_there_is_nothing_to_report(filled):
    def forbidden():
        raise AssertionError("DAH must not be asked")

    assert go(filled, FakeMail(), phones=forbidden) == []


def test_login_is_used_only_when_a_user_is_set(filled):
    make(filled, "1")
    mail = FakeMail()

    go(filled, mail, smtp_user="user", smtp_password=SecretStr("secret"))
    go(filled, mail)

    assert mail.logins == [("user", "secret")]


def test_flat_is_taken_from_the_account_when_the_apartment_is_unknown(gateway):
    make(gateway, "1", account="160045")
    mail = FakeMail()

    go(gateway, mail)

    assert dbf_rows(mail.messages[0])[0]["FLAT"] == "45"
    assert xlsx_rows(mail.messages[0])[0][4] == "45"


def test_the_service_name_is_in_the_registry(filled):
    make(filled, "1", "done")
    mail = FakeMail()

    go(filled, mail)

    assert xlsx_rows(mail.messages[0])[0][5] == "Відшкодування витрат на пальне"


# --- phones from DAH, settings, command -------------------------------------


def dah_with(handler):
    return DahClient(
        "https://dah.invalid",
        SecretStr("fake"),
        transport=httpx.MockTransport(handler),
    )


def test_phones_are_grouped_by_premises_without_duplicates(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/phone/all"
        return httpx.Response(
            200,
            json=[
                {"phone": "380671112233", "apartments": [{"apartmentId": "a1"}]},
                {
                    "phone": "380501234567",
                    "apartments": [{"apartmentId": "a1"}, {"apartmentId": "a2"}],
                },
                {"phone": "380501234567", "apartments": [{"apartmentId": "a1"}]},
            ],
        )

    monkeypatch.setattr(registry, "DahClient", lambda url, token: dah_with(handler))

    assert registry.fetch_phones(config()) == {
        "a1": ["380501234567", "380671112233"],
        "a2": ["380501234567"],
    }


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(500),
        lambda request: httpx.Response(403, json={"message": "access_denied"}),
        lambda request: httpx.Response(200, text="not json"),
    ],
)
def test_phones_are_none_when_dah_does_not_answer(monkeypatch, handler):
    monkeypatch.setattr(registry, "DahClient", lambda url, token: dah_with(handler))

    assert registry.fetch_phones(config()) is None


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


def test_command_says_so_when_there_is_nothing_to_send(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(registry, "settings", config(db_path=str(tmp_path / "d.db")))

    assert registry.main() == 0

    assert "лист не надсилався" in capsys.readouterr().out


def test_command_reports_a_mail_failure_without_details(tmp_path, monkeypatch, capsys):
    database = tmp_path / "db.sqlite3"
    monkeypatch.setattr(registry, "settings", config(db_path=str(database)))
    monkeypatch.setattr(registry, "fetch_phones", lambda settings: None)
    journal = Journal(database)
    journal.register(request("1", amount="1"))
    journal.start_sending("1", DOCUMENT)
    journal.mark_queued("1")

    def broken(settings):
        raise OSError("secret host details")

    monkeypatch.setattr(registry, "smtp_connection", broken)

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
