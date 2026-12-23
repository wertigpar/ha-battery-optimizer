"""Changing the currency in the options reloads the entry."""

from types import SimpleNamespace

from . import load_coordinator

coord, const = load_coordinator()


def _coordinator(data, options):
    c = object.__new__(coord.BatteryOptimizerCoordinator)
    c._entry = SimpleNamespace(data=data, options=options)
    c.hass = SimpleNamespace(
        config=SimpleNamespace(currency="EUR", time_zone="Europe/Helsinki", country="FI")
    )
    c._locale = coord.locale_money(
        override="", ha_currency="EUR", time_zone="Europe/Helsinki", country="FI"
    )
    return c


def test_new_currency_is_a_change():
    assert _coordinator({}, {const.CONF_CURRENCY: "SEK"}).currency_override_changed()


def test_same_or_blank_currency_is_not():
    assert not _coordinator({}, {}).currency_override_changed()
    assert not _coordinator({}, {const.CONF_CURRENCY: "EUR"}).currency_override_changed()
    assert not _coordinator({}, {const.CONF_CURRENCY: ""}).currency_override_changed()
