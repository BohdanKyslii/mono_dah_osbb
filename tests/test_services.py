"""Tests of the services of the gateway; no network.

Тести послуг шлюзу; без мережі.
"""

from decimal import Decimal

import pytest

import services
from dah import Apartment, FlowItem
from dictionaries import Dictionaries
from services import ServiceError, Services

NAMES = {
    1: "Внески на утримання будинку (квартплата)",
    2: "Внесок на розвиток ОСББ",
    3: "Додатковий внесок (комірка)",
    4: "Відшкодування витрат на пальне",
    5: "Перерозподіл витрат на СБЖ",
}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "payments.sqlite3"


@pytest.fixture
def store(path):
    return Services(path)


def link_all(store):
    for pay_type in NAMES:
        store.link(pay_type, f"flow-{pay_type}", known={f"flow-{pay_type}"})


def test_five_services_with_official_names(store):
    found = {service.pay_type: service.name for service in store.all()}

    assert found == NAMES


def test_limits_are_the_same_for_all(store):
    assert {(s.min_amount, s.max_amount) for s in store.all()} == {
        (Decimal("0.01"), Decimal("100000"))
    }


def test_new_service_is_not_linked(store):
    assert {service.flow_item_id for service in store.all()} == {None}


@pytest.mark.parametrize("pay_type", [1, 3, 4, 5])
@pytest.mark.parametrize(
    ("account", "valid"),
    [
        ("160128", True),
        ("160001", True),
        ("160999", True),
        ("160000", False),
        ("128", False),
        ("161128", False),
        ("1601288", False),
        ("16012", False),
        (" 160128", False),
        ("160 128", False),
        ("160128\n", False),
        ("١٦٠١٢٨", False),
        ("", False),
        ("160128|160129", False),
    ],
)
def test_account_format(store, pay_type, account, valid):
    link_all(store)

    if valid:
        assert store.resolve(pay_type, account, Decimal("10")).account == account
    else:
        with pytest.raises(ServiceError) as error:
            store.resolve(pay_type, account, Decimal("10"))
        assert error.value.result == 5


@pytest.mark.parametrize(
    ("account", "expected"),
    [("160128", "160128"), ("128", "160128"), ("001", "160001")],
)
def test_development_accepts_three_digits_too(store, account, expected):
    link_all(store)

    assert store.resolve(2, account, Decimal("10")).account == expected


@pytest.mark.parametrize("account", ["000", "12", "1280", "abc"])
def test_development_refuses_bad_short_accounts(store, account):
    link_all(store)

    with pytest.raises(ServiceError) as error:
        store.resolve(2, account, Decimal("10"))

    assert error.value.result == 5


@pytest.mark.parametrize("pay_type", [0, 6, 99, 12345])
def test_unknown_service(store, pay_type):
    link_all(store)

    with pytest.raises(ServiceError) as error:
        store.resolve(pay_type, "160128", Decimal("10"))

    assert error.value.result == 2


@pytest.mark.parametrize("amount", ["0.01", "100000"])
def test_amount_on_the_limits_is_accepted(store, amount):
    link_all(store)

    assert store.resolve(1, "160128", Decimal(amount)).account == "160128"


@pytest.mark.parametrize("amount", ["0.00", "100000.01"])
def test_amount_outside_the_limits(store, amount):
    link_all(store)

    with pytest.raises(ServiceError) as error:
        store.resolve(1, "160128", Decimal(amount))

    assert error.value.result == 2


@pytest.mark.parametrize("amount", ["1", "100000"])
def test_amount_on_the_limits(store, amount):
    link_all(store)

    assert store.resolve(1, "160128", Decimal(amount)).service.flow_item_id


def test_unlinked_service_does_not_accept_payments(store):
    with pytest.raises(ServiceError) as error:
        store.resolve(1, "160128", Decimal("10"))

    assert error.value.result == 7


def test_only_the_linked_service_accepts_payments(store):
    store.link(4, "flow-4", known={"flow-4"})

    assert store.resolve(4, "160128", Decimal("10")).service.flow_item_id == "flow-4"
    with pytest.raises(ServiceError) as error:
        store.resolve(5, "160128", Decimal("10"))
    assert error.value.result == 7


def test_link_needs_a_known_flow_item(store):
    with pytest.raises(ServiceError):
        store.link(1, "unknown", known={"flow-1"})

    assert store.get(1).flow_item_id is None


def test_link_needs_a_known_service(store):
    with pytest.raises(ServiceError):
        store.link(9, "flow-1", known={"flow-1"})


def test_unlink(store):
    link_all(store)

    store.unlink(1)

    assert store.get(1).flow_item_id is None
    assert store.get(2).flow_item_id == "flow-2"


def test_link_survives_a_restart(path):
    Services(path).link(3, "flow-3", known={"flow-3"})

    assert Services(path).get(3).flow_item_id == "flow-3"


def test_restart_refreshes_names_but_keeps_the_link(path):
    import sqlite3

    Services(path).link(3, "flow-3", known={"flow-3"})
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE services SET name = 'old', min_amount = '5'")

    service = Services(path).get(3)

    assert service.name == NAMES[3]
    assert service.min_amount == Decimal("0.01")
    assert service.flow_item_id == "flow-3"


def test_purpose_of_payment(store):
    assert (
        store.get(1).purpose("160128", "128")
        == 'Оплата внесків ОСББ "М16", о/р: 160128'
    )
    assert store.get(2).purpose("160128", "128") == (
        "Разовий внесок на розвиток ОСББ, кв. 128"
    )
    assert store.get(5).purpose("160128", "128") == (
        "Перерозподіл витрат на СБЖ, кв. 128"
    )


def test_command_shows_services(path, monkeypatch, capsys):
    from mob_gateway import settings

    monkeypatch.setattr(settings, "db_path", str(path))

    assert services.main([]) == 0

    output = capsys.readouterr().out
    assert all(name in output for name in NAMES.values())
    assert "не зв'язано" in output


def test_command_links_and_unlinks(path, monkeypatch, capsys):
    from mob_gateway import settings

    monkeypatch.setattr(settings, "db_path", str(path))
    Dictionaries(path).replace(
        [Apartment("a1", "160128", "", "", "128")],
        [FlowItem("flow-id", "Внески", "MAINTENANCE")],
        [],
    )

    assert services.main(["link", "1", "flow-id"]) == 0
    assert Services(path).get(1).flow_item_id == "flow-id"
    assert "Внески" in services_output(capsys)

    assert services.main(["unlink", "1"]) == 0
    assert Services(path).get(1).flow_item_id is None


@pytest.mark.parametrize(
    "argv",
    [
        ["link", "1", "unknown"],
        ["link", "9", "flow-id"],
        ["link", "x", "flow-id"],
        ["link", "1"],
        ["unlink", "x"],
        ["something"],
    ],
)
def test_command_refuses_bad_input(path, monkeypatch, capsys, argv):
    from mob_gateway import settings

    monkeypatch.setattr(settings, "db_path", str(path))
    Dictionaries(path).replace(
        [Apartment("a1", "160128", "", "", "128")],
        [FlowItem("flow-id", "Внески", "MAINTENANCE")],
        [],
    )

    assert services.main(argv) == 1
    assert capsys.readouterr().err


def services_output(capsys):
    services.main([])
    return capsys.readouterr().out
