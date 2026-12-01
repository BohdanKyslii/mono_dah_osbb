"""Tests of the payment journal.

Тести журналу платежів.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from threading import Barrier

import pytest

from journal import Document, Journal, JournalError, State
from mob_gateway import PaymentRequest

PAY = PaymentRequest(
    command="pay",
    txn_id="1234567",
    account="160128",
    amount=Decimal("10.45"),
    pay_type=1,
    txn_date=datetime(2005, 8, 15, 12, 1, 33),
)
DOCUMENT = Document(
    number="1234567",
    date="2005-08-15T12:01",
    comment="test",
    apartment_id="apartment",
    flow_item_id="flow",
)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "payments.sqlite3"


@pytest.fixture
def journal(path):
    return Journal(path)


def sending(journal):
    journal.register(PAY)
    assert journal.start_sending(PAY.txn_id, DOCUMENT)


def test_registered_payment_is_new(journal):
    payment = journal.register(PAY)

    assert payment.state is State.NEW
    assert payment.amount == Decimal("10.45")
    assert isinstance(payment.amount, Decimal)
    assert payment.result is None
    assert 0 < len(payment.prv_txn) <= 20


def test_repeated_registration_returns_the_same_payment(journal):
    first = journal.register(PAY)

    assert journal.register(PAY) == first


@pytest.mark.parametrize(
    "change",
    [{"amount": Decimal("11")}, {"account": "160129"}, {"pay_type": 3}],
)
def test_txn_id_reused_with_other_data_is_refused(journal, change):
    journal.register(PAY)
    other = PaymentRequest(**(PAY.__dict__ | change))

    with pytest.raises(JournalError):
        journal.register(other)


def test_check_cannot_be_registered_as_payment(journal):
    check = PaymentRequest(**(PAY.__dict__ | {"command": "check", "txn_date": None}))

    with pytest.raises(JournalError):
        journal.register(check)


def test_only_one_caller_may_send(journal):
    journal.register(PAY)

    assert journal.start_sending(PAY.txn_id, DOCUMENT) is True
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


def test_concurrent_requests_claim_the_payment_once(path):
    Journal(path)
    workers = 8
    barrier = Barrier(workers)

    def attempt(_):
        # A separate object per thread, like separate processes.
        # Окремий об'єкт на потік, як у різних процесах.
        journal = Journal(path)
        barrier.wait()
        journal.register(PAY)
        return journal.start_sending(PAY.txn_id, DOCUMENT)

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(attempt, range(workers)))

    assert results.count(True) == 1


def test_document_is_stored_before_sending(journal, path):
    sending(journal)

    payment = Journal(path).get(PAY.txn_id)

    assert payment.state is State.SENDING
    assert payment.document == DOCUMENT


def test_done_payment_is_never_sent_again(journal):
    sending(journal)

    journal.mark_done(PAY.txn_id, "dah-id")
    payment = journal.register(PAY)

    assert payment.state is State.DONE
    assert (payment.result, payment.dah_document_id) == (0, "dah-id")
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


def test_unknown_result_has_no_final_answer_and_is_never_sent_again(journal):
    sending(journal)

    journal.mark_unknown(PAY.txn_id)
    payment = journal.register(PAY)

    assert payment.state is State.UNKNOWN
    assert payment.result is None
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


def test_released_payment_may_be_sent_later(journal):
    sending(journal)

    journal.release(PAY.txn_id)

    assert journal.get(PAY.txn_id).result is None
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is True


@pytest.mark.parametrize("was_sent", [False, True])
def test_failed_payment_keeps_the_answer(journal, was_sent):
    journal.register(PAY)
    if was_sent:
        journal.start_sending(PAY.txn_id, DOCUMENT)

    journal.mark_failed(PAY.txn_id, 5, "bad account")
    payment = journal.get(PAY.txn_id)

    assert payment.state is State.FAILED
    assert (payment.result, payment.comment) == (5, "bad account")
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


@pytest.mark.parametrize("result", [0, 1, 90])
def test_success_and_temporary_codes_are_not_a_failure(journal, result):
    sending(journal)

    with pytest.raises(JournalError):
        journal.mark_failed(PAY.txn_id, result, "")

    assert journal.get(PAY.txn_id).state is State.SENDING


@pytest.mark.parametrize("method", ["mark_unknown", "release"])
def test_transition_from_a_wrong_state_is_refused(journal, method):
    journal.register(PAY)

    with pytest.raises(JournalError):
        getattr(journal, method)(PAY.txn_id)


def test_done_requires_sending(journal):
    journal.register(PAY)

    with pytest.raises(JournalError):
        journal.mark_done(PAY.txn_id, "dah-id")


def test_check_does_not_block_pay_with_the_same_txn_id(journal):
    journal.save_check(PAY.txn_id, 0, "OK")

    assert journal.get(PAY.txn_id) is None
    assert journal.register(PAY).state is State.NEW


def test_final_check_answer_is_kept(journal):
    assert journal.save_check("77", 5, "first") is True
    assert journal.save_check("77", 0, "second") is False

    assert journal.get_check("77") == (5, "first")


@pytest.mark.parametrize("result", [1, 90])
def test_temporary_check_answer_is_not_kept(journal, result):
    assert journal.save_check("77", result, "later") is False

    assert journal.get_check("77") is None


def test_queued_payment_is_accepted_and_never_sent_again(journal):
    sending(journal)

    journal.mark_queued(PAY.txn_id)
    payment = journal.get(PAY.txn_id)

    assert payment.state is State.QUEUED
    assert (payment.result, payment.comment) == (0, "OK")
    assert payment.dah_document_id is None
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


def test_new_payment_may_be_queued_directly(journal):
    journal.register(PAY)

    journal.mark_queued(PAY.txn_id)

    assert journal.get(PAY.txn_id).state is State.QUEUED


@pytest.mark.parametrize("finish", ["mark_unknown", "mark_queued"])
def test_unknown_payment_cannot_be_queued_or_changed(journal, finish):
    sending(journal)
    journal.mark_unknown(PAY.txn_id)

    with pytest.raises(JournalError):
        getattr(journal, finish)(PAY.txn_id)

    assert journal.get(PAY.txn_id).state is State.UNKNOWN


def test_test_area_is_separate(path):
    real = Journal(path)
    test = Journal(path, test=True)

    real.register(PAY)

    assert test.get(PAY.txn_id) is None
    test.register(PAY)
    test.accept_test(PAY.txn_id)
    assert test.get(PAY.txn_id).state is State.DONE
    assert real.get(PAY.txn_id).state is State.NEW
    assert real.start_sending(PAY.txn_id, DOCUMENT) is True


def test_test_area_has_its_own_check_answers(path):
    real = Journal(path)
    test = Journal(path, test=True)

    test.save_check("77", 5, "test")

    assert real.get_check("77") is None
    assert real.save_check("77", 0, "real") is True
    assert test.get_check("77") == (5, "test")


def test_only_the_test_area_accepts_without_dah(journal):
    journal.register(PAY)

    with pytest.raises(JournalError):
        journal.accept_test(PAY.txn_id)

    assert journal.get(PAY.txn_id).state is State.NEW


OLD_LAYOUT = """
CREATE TABLE payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL
        CHECK (state IN ('new', 'sending', 'done', 'failed', 'unknown')),
    account TEXT NOT NULL, amount TEXT NOT NULL, pay_type INTEGER NOT NULL,
    txn_date TEXT NOT NULL, number TEXT, date TEXT, comment TEXT,
    apartment_id TEXT, flow_item_id TEXT, dah_document_id TEXT,
    result INTEGER, result_comment TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE checks (
    txn_id TEXT PRIMARY KEY, result INTEGER NOT NULL, comment TEXT NOT NULL,
    created_at TEXT NOT NULL
);
INSERT INTO payments (id, txn_id, state, account, amount, pay_type, txn_date,
    result, result_comment, dah_document_id, created_at, updated_at)
VALUES (7, '555', 'done', '160128', '10.45', 1, '2005-08-15T12:01:33', 0, 'OK',
    'doc', '2026-12-01T10:00:00+00:00', '2026-12-01T10:00:01+00:00');
INSERT INTO checks VALUES ('777', 5, 'old answer', '2026-12-01T10:00:00+00:00');
"""


def test_database_of_the_old_layout_is_upgraded_without_losing_rows(path):
    import sqlite3

    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(OLD_LAYOUT)
    connection.close()

    journal = Journal(path)
    test = Journal(path, test=True)

    old = journal.get("555")
    assert (old.prv_txn, old.state, old.amount) == ("7", State.DONE, Decimal("10.45"))
    assert old.dah_document_id == "doc"
    assert journal.get_check("777") == (5, "old answer")
    assert test.get("555") is None
    assert test.get_check("777") is None
    # New rows go on after the old numbers, and txn_id is unique per area.
    # Нові записи продовжують старі номери, а txn_id унікальний у кожній області.
    assert int(journal.register(PAY).prv_txn) > 7
    assert test.register(PAY).state is State.NEW
    assert Journal(path).get("555") == old


def test_done_payment_may_be_cancelled_and_keeps_its_answer(journal):
    sending(journal)
    journal.mark_done(PAY.txn_id, "dah-id")

    journal.mark_cancelled(PAY.txn_id)
    payment = journal.get(PAY.txn_id)

    assert payment.state is State.CANCELLED
    assert (payment.result, payment.dah_document_id) == (0, "dah-id")
    assert journal.start_sending(PAY.txn_id, DOCUMENT) is False


@pytest.mark.parametrize("prepare", ["new", "sending", "queued", "unknown", "failed"])
def test_only_a_done_payment_can_be_cancelled(journal, prepare):
    journal.register(PAY)
    if prepare != "new":
        journal.start_sending(PAY.txn_id, DOCUMENT)
    if prepare == "queued":
        journal.mark_queued(PAY.txn_id)
    if prepare == "unknown":
        journal.mark_unknown(PAY.txn_id)
    if prepare == "failed":
        journal.mark_failed(PAY.txn_id, 5, "bad")

    with pytest.raises(JournalError):
        journal.mark_cancelled(PAY.txn_id)

    assert journal.get(PAY.txn_id).state is not State.CANCELLED


PREVIOUS_LAYOUT = """
CREATE TABLE payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_id TEXT NOT NULL,
    test INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL
        CHECK (state IN
            ('new', 'sending', 'done', 'queued', 'failed', 'unknown')),
    account TEXT NOT NULL, amount TEXT NOT NULL, pay_type INTEGER NOT NULL,
    txn_date TEXT NOT NULL, number TEXT, date TEXT, comment TEXT,
    apartment_id TEXT, flow_item_id TEXT, dah_document_id TEXT,
    result INTEGER, result_comment TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (txn_id, test)
);
CREATE TABLE checks (
    txn_id TEXT NOT NULL, test INTEGER NOT NULL DEFAULT 0,
    result INTEGER NOT NULL, comment TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (txn_id, test)
);
INSERT INTO payments (id, txn_id, test, state, account, amount, pay_type, txn_date,
    result, result_comment, dah_document_id, created_at, updated_at)
VALUES (3, '900', 0, 'done', '160128', '1.00', 4, '2026-12-01T22:37:10', 0, 'OK',
    'doc', '2026-12-01T20:37:10+00:00', '2026-12-01T20:37:11+00:00'),
    (4, '900', 1, 'done', '160128', '2.00', 4, '2026-12-01T22:40:10', 0, 'OK',
    NULL, '2026-12-01T20:40:10+00:00', '2026-12-01T20:40:11+00:00');
INSERT INTO checks VALUES ('800', 1, 5, 'test answer', '2026-12-01T20:00:00+00:00');
"""


def test_database_without_the_cancelled_state_is_upgraded_keeping_both_areas(path):
    import sqlite3

    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(PREVIOUS_LAYOUT)
    connection.close()

    journal = Journal(path)
    test = Journal(path, test=True)

    real = journal.get("900")
    assert (real.prv_txn, real.state, real.amount) == ("3", State.DONE, Decimal("1.00"))
    assert test.get("900").amount == Decimal("2.00")
    assert test.get_check("800") == (5, "test answer")
    assert journal.get_check("800") is None
    # The new state works, and a second start changes nothing.
    # Новий стан працює, а повторний запуск нічого не змінює.
    journal.mark_cancelled("900")
    assert Journal(path).get("900").state is State.CANCELLED
    assert test.get("900").state is State.DONE
