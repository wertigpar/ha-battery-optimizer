"""Battery savings: the counterfactual cost without the battery, per slot.

``battery_saving`` answers "what would this slot's grid energy have cost if
the battery had not moved?". The capture books it per slot from the battery
counters (an AC meter, or the Emaldo DC counters converted with the
efficiencies), and ``payback`` compares the running total plus grid rewards
with the investment.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

import tests
from custom_components.battery_optimizer.cost_history import (
    battery_saving,
    savings_over_days,
)

coordinator_module = tests.load_coordinator()[0]
BatteryOptimizerCoordinator = coordinator_module.BatteryOptimizerCoordinator

TZ = ZoneInfo("Europe/Stockholm")


# ── battery_saving ──────────────────────────────────────────────────


def test_discharge_replaces_import():
    # Battery supplied 1 kWh to the house: without it, 1 kWh more is bought.
    r = battery_saving(0.2, 0.0, 0.0, 1.0, buy=2.0, sell=0.5)
    assert r["import_cf"] == 1.2
    assert r["export_cf"] == 0.0
    assert r["saving"] == pytest.approx(2.0)


def test_discharge_to_grid_only_removes_the_export():
    # Battery sold 1 kWh: without it the export is gone, nothing is bought.
    r = battery_saving(0.0, 1.5, 0.0, 1.0, buy=2.0, sell=0.5)
    assert r["export_cf"] == 0.5
    assert r["import_cf"] == 0.0
    assert r["saving"] == pytest.approx(0.5)


def test_grid_charge_costs_money_now():
    # Battery bought 1 kWh from the grid: the slot alone shows a loss.
    r = battery_saving(1.3, 0.0, 1.0, 0.0, buy=0.4, sell=0.1)
    assert r["import_cf"] == pytest.approx(0.3)
    assert r["saving"] == pytest.approx(-0.4)


def test_solar_charge_costs_the_lost_export():
    # Battery stored 1 kWh of solar surplus: without it, it would be sold.
    r = battery_saving(0.0, 0.2, 1.0, 0.0, buy=2.0, sell=0.5)
    assert r["export_cf"] == pytest.approx(1.2)
    assert r["saving"] == pytest.approx(-0.5)


def test_idle_battery_saves_nothing():
    r = battery_saving(0.5, 0.1, 0.0, 0.0, buy=2.0, sell=0.5)
    assert r["saving"] == 0.0
    assert r["cost_cf"] == pytest.approx(0.5 * 2.0 - 0.1 * 0.5)


# ── savings_over_days ───────────────────────────────────────────────


def test_savings_over_days_counts_only_records_with_saving():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=TZ)
    history = [
        {"ts": (now - timedelta(days=40)).isoformat(), "saving": 100.0},  # too old
        {"ts": (now - timedelta(days=10)).isoformat(), "saving": 3.0},
        {"ts": (now - timedelta(days=5)).isoformat()},  # no battery data
        {"ts": (now - timedelta(days=1)).isoformat(), "saving": -1.0},
    ]
    total, span = savings_over_days(history, now, 30)
    assert total == 2.0
    assert span == 10.0


def test_savings_over_days_empty():
    now = datetime(2026, 12, 18, tzinfo=TZ)
    assert savings_over_days([], now, 30) == (0.0, 0.0)
    assert savings_over_days([{"ts": now.isoformat()}], now, 30) == (0.0, 0.0)


# ── capture with battery counters ───────────────────────────────────


def _coord(battery_in_sensor="", battery_out_sensor="", config=None):
    coord = object.__new__(BatteryOptimizerCoordinator)
    coord.hass = MagicMock()
    coord.hass.async_add_executor_job = AsyncMock()
    coord.async_update_listeners = MagicMock()
    coord._entry = SimpleNamespace(data=config or {}, options={})
    coord._effective_grid_import_sensor = MagicMock(return_value="sensor.imp")
    coord._effective_grid_export_sensor = MagicMock(return_value="sensor.exp")
    coord._resolve_emaldo_entity = lambda key: {
        "battery_charged_today": "sensor.dc_in",
        "battery_discharged_today": "sensor.dc_out",
    }.get(key)
    coord._get_battery_soc = MagicMock(return_value=50.0)
    coord._battery_in_sensor = battery_in_sensor
    coord._battery_out_sensor = battery_out_sensor
    coord._battery_in_snap = None
    coord._battery_out_snap = None
    coord._savings = {"total": 0.0, "since": None, "slots": 0}
    coord._cost_history = []
    coord._cost_day = datetime(2026, 12, 18, tzinfo=TZ).date()
    coord._cost_import_snap = None
    coord._cost_export_snap = None
    coord._cost_slot_written = None
    coord._cost_prev_soc = None
    coord._last_result = None
    coord._cost_buy_prices = [2.0] * 96
    coord._cost_sell_prices = [0.5] * 96
    coord._counters = {
        "sensor.imp": 0.0,
        "sensor.exp": 0.0,
        "sensor.dc_in": 0.0,
        "sensor.dc_out": 0.0,
        "sensor.ac_in": 0.0,
        "sensor.ac_out": 0.0,
    }
    coord._read_counter_kwh = lambda entity_id: coord._counters.get(entity_id)
    return coord


def _tick(coord, hour, minute, **counters):
    coord._counters.update(counters)
    when = datetime(2026, 12, 18, hour, minute, tzinfo=TZ)
    asyncio.run(coord._capture_cost_slot(when))


def test_emaldo_dc_counters_are_converted_to_ac():
    coord = _coord(config={"charge_efficiency": 0.9, "discharge_efficiency": 0.9})
    _tick(coord, 10, 0)  # seed
    _tick(coord, 10, 15, **{"sensor.imp": 0.1, "sensor.dc_out": 1.0})

    rec = coord._cost_history[0]
    assert rec["battery_out_kwh"] == pytest.approx(0.9)
    assert rec["battery_in_kwh"] == 0.0
    # Without the battery 0.1 + 0.9 kWh would have been bought at 2.0.
    assert rec["saving"] == pytest.approx(1.8)
    assert coord._savings["total"] == pytest.approx(1.8)
    assert coord._savings["slots"] == 1
    assert coord._savings["since"] == "2026-12-18T10:00:00+01:00"


def test_ac_meter_is_used_as_is():
    coord = _coord("sensor.ac_in", "sensor.ac_out", {"charge_efficiency": 0.5})
    _tick(coord, 10, 0)
    _tick(coord, 10, 15, **{"sensor.imp": 1.0, "sensor.ac_in": 1.0})

    rec = coord._cost_history[0]
    assert rec["battery_in_kwh"] == 1.0
    assert rec["saving"] == pytest.approx(-2.0)


def test_battery_counter_reset_leaves_the_slot_out_of_the_savings():
    coord = _coord()
    _tick(coord, 10, 0, **{"sensor.dc_out": 5.0})
    _tick(coord, 10, 15, **{"sensor.imp": 0.2, "sensor.dc_out": 0.1})

    rec = coord._cost_history[0]
    assert "saving" not in rec
    assert coord._savings["slots"] == 0
    # The next slot is measured from the new counter value.
    _tick(coord, 10, 30, **{"sensor.imp": 0.4, "sensor.dc_out": 0.1})
    assert coord._cost_history[1]["saving"] == 0.0
    assert coord._savings["slots"] == 1


def test_first_slot_of_the_day_keeps_its_saving_across_the_reset():
    """#66: both daily counters reset just after midnight."""
    coord = _coord(config={"charge_efficiency": 0.9, "discharge_efficiency": 0.9})
    _tick(coord, 0, 0, **{"sensor.imp": 19.0, "sensor.dc_out": 5.0})  # seed
    _tick(coord, 0, 15, **{"sensor.imp": 0.1, "sensor.dc_out": 1.0})

    rec = coord._cost_history[0]
    assert rec["slot"] == 0
    assert rec["import_kwh"] == pytest.approx(0.1)
    assert rec["battery_out_kwh"] == pytest.approx(0.9)
    assert rec["saving"] == pytest.approx(1.8)
    assert coord._savings["slots"] == 1


def test_no_battery_counters_keeps_the_old_record():
    coord = _coord()
    coord._resolve_emaldo_entity = lambda key: None
    _tick(coord, 10, 0)
    _tick(coord, 10, 15, **{"sensor.imp": 0.2})
    assert "saving" not in coord._cost_history[0]
    assert coord._cost_history[0]["import_kwh"] == 0.2


# ── payback ─────────────────────────────────────────────────────────


def _payback_coord(investment, savings_total, rewards_state, history=None):
    coord = object.__new__(BatteryOptimizerCoordinator)
    coord._entry = SimpleNamespace(data={"battery_investment": investment}, options={})
    coord._savings = {"total": savings_total, "since": "2026-01-01", "slots": 10}
    coord._cost_history = history or []
    coord._resolve_emaldo_entity = lambda key: "sensor.rewards"
    coord.hass = MagicMock()
    coord.hass.states.get = lambda entity_id: (
        SimpleNamespace(state=rewards_state) if rewards_state is not None else None
    )
    return coord


def test_payback_none_without_investment():
    assert _payback_coord(0, 100.0, "50").payback is None
    assert _payback_coord(None, 100.0, "50").payback is None


def test_payback_adds_savings_and_grid_rewards():
    p = _payback_coord(1000, 150.0, "100").payback
    assert p["earned"] == 250.0
    assert p["percent"] == 25.0
    assert p["remaining"] == 750.0
    assert p["grid_rewards"] == 100.0
    # No recent slot savings: no rate, no date.
    assert p["rate_per_day"] is None
    assert p["estimated_paid_off"] is None


def test_payback_date_from_the_savings_rate(monkeypatch):
    now = datetime(2026, 12, 18, 12, 0, tzinfo=TZ)
    monkeypatch.setattr(coordinator_module.dt_util, "now", lambda *a, **k: now)
    history = [
        {"ts": (now - timedelta(days=10)).isoformat(), "saving": 50.0},
        {"ts": (now - timedelta(days=1)).isoformat(), "saving": 50.0},
    ]
    p = _payback_coord(1000, 0.0, None, history).payback
    assert p["grid_rewards"] is None
    assert p["rate_per_day"] == pytest.approx(10.0, rel=0.01)
    expected = (now.date() + timedelta(days=100)).isoformat()
    assert p["estimated_paid_off"] == expected


def test_payback_paid_off():
    p = _payback_coord(100, 80.0, "40").payback
    assert p["remaining"] == 0.0
    assert p["percent"] == 120.0
    assert p["estimated_paid_off"] is not None
