"""Diagnostic sensors must show what the optimizer uses: entry data plus options.

Values entered in the initial config flow live in ``entry.data`` until the options
dialog has been saved once.  The sensors read ``entry.options`` only, so until then
they showed the locale default (and Solar Balance had no usable band).
"""
from types import SimpleNamespace

import pytest

pytest.importorskip("homeassistant")

from custom_components.battery_optimizer import sensor  # noqa: E402

DATA = {
    "battery_capacity_kwh": 15.0,
    "soc_min": 10,
    "soc_max": 90,
    sensor.CONF_VAT_MULTIPLIER: 1.25,
    sensor.CONF_TRANSFER_FEE_BUY: 0.52,
    sensor.CONF_SALES_COMMISSION: 0.03,
    sensor.CONF_BATTERY_WEAR_COST: 0.15,
}


def _sensor(cls, options=None):
    entry = SimpleNamespace(data=DATA, options=options or {})
    obj = object.__new__(cls)
    obj.coordinator = SimpleNamespace(
        config_entry=entry,
        config={**entry.data, **entry.options},
        _locale=SimpleNamespace(
            vat_multiplier=9.0, transfer_fee_buy=9.0, sales_commission=9.0, battery_wear_cost=9.0,
        ),
        _accuracy_history=[],
        auto_base_load_value=0.5,
    )
    return obj


@pytest.mark.parametrize(
    ("cls", "key"),
    [
        (sensor.VatMultiplierSensor, sensor.CONF_VAT_MULTIPLIER),
        (sensor.GridTransferFeeSensor, sensor.CONF_TRANSFER_FEE_BUY),
        (sensor.FeedInSalesCommissionSensor, sensor.CONF_SALES_COMMISSION),
        (sensor.BatteryWearCostSensor, sensor.CONF_BATTERY_WEAR_COST),
    ],
)
def test_value_from_the_initial_setup_is_shown(cls, key):
    assert _sensor(cls).native_value == DATA[key]
    assert _sensor(cls, {key: 0.7}).native_value == 0.7


def test_solar_balance_gets_the_band_from_the_initial_setup(monkeypatch):
    seen = []
    monkeypatch.setattr(sensor, "solar_balance_report", lambda hist, load, band: seen.append(band))
    assert _sensor(sensor.SolarBalanceSensor)._report is None
    assert seen == [12.0]
