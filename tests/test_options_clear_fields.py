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


def test_emptied_field_overrides_the_install_value():
    entry = MagicMock()
    entry.data = {key: "old" for key in FIELDS}
    entry.options = {}
    hass = MagicMock()
    hass.data = {}
    # Skip __init__: it reports a deprecation through HA's frame helper.
    flow = object.__new__(config_flow.BatteryOptimizerOptionsFlow)
    flow._config_entry = entry
    flow.hass = hass

    result = asyncio.run(flow.async_step_init({}))

    merged = {**entry.data, **result["data"]}
    assert [merged[key] for key in FIELDS] == [""] * len(FIELDS)
