"""A text field emptied in the options stays empty."""

import asyncio
from unittest.mock import MagicMock

import pytest

pytest.importorskip("homeassistant")

from custom_components.battery_optimizer import config_flow, const  # noqa: E402
from custom_components.battery_optimizer.money import locale_money  # noqa: E402

FIELDS = (
    const.CONF_CURRENCY,
    const.CONF_LOAD_ENERGY_SENSOR,
    const.CONF_SOLAR_ACTUAL_SENSOR,
    const.CONF_GRID_IMPORT_SENSOR,
    const.CONF_GRID_EXPORT_SENSOR,
    const.CONF_BATTERY_IN_SENSOR,
    const.CONF_BATTERY_OUT_SENSOR,
    const.CONF_GRID_REWARDS_SENSOR,
)


def test_emptied_field_is_not_refilled_by_the_schema():
    money = locale_money(
        override="", ha_currency="EUR", time_zone="Europe/Helsinki", country="FI"
    )
    schema = config_flow._build_schema(
        {key: "old" for key in FIELDS}, emaldo_options={"entry_1": "Power Store"}, money=money
    )
    validated = schema({})
    assert not [key for key in FIELDS if key in validated]


def _flow(data):
    """An options flow as HA hands it out: handler is the entry id."""
    entry = MagicMock()
    entry.data = data
    entry.options = {}
    # Skip __init__: it reports a deprecation through HA's frame helper.
    flow = object.__new__(config_flow.BatteryOptimizerOptionsFlow)
    flow._config_entry = entry
    flow.handler = "entry_1"
    flow.hass = MagicMock()
    flow.hass.data = {}
    flow.hass.config_entries.async_get_known_entry.return_value = entry
    return flow


def test_emptied_field_overrides_the_install_value():
    data = {key: "old" for key in FIELDS}

    result = asyncio.run(_flow(data).async_step_init({}))

    merged = {**data, **result["data"]}
    assert [merged[key] for key in FIELDS] == [""] * len(FIELDS)


def test_emptied_number_overrides_the_install_value():
    data = {const.CONF_BATTERY_INVESTMENT: 5000.0}

    result = asyncio.run(_flow(data).async_step_init({}))

    assert {**data, **result["data"]}[const.CONF_BATTERY_INVESTMENT] is None
    assert const.CONF_PRECHARGE_PUBLISH_HOUR not in result["data"]
