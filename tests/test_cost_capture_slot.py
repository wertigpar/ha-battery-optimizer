"""Realized-cost capture books each tick to the slot that just elapsed.

The capture fires at :00/:15/:30/:45. The tick at 10:15 closes 10:00-10:15
(slot 40), so the energy delta must be indexed, priced and timestamped as
slot 40, not as slot 41 (the slot that is only starting). The 00:00 tick
closes 23:45-24:00 of the previous day and must not be lost to the
midnight re-seed.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import tests

BatteryOptimizerCoordinator = tests.load_coordinator()[0].BatteryOptimizerCoordinator

TZ = ZoneInfo("Europe/Stockholm")


def _coord(start_day) -> BatteryOptimizerCoordinator:
    coord = object.__new__(BatteryOptimizerCoordinator)
    coord.hass = MagicMock()
    coord.hass.async_add_executor_job = AsyncMock()
    coord.async_update_listeners = MagicMock()
    coord._effective_grid_import_sensor = MagicMock(return_value="sensor.imp")
    coord._effective_grid_export_sensor = MagicMock(return_value="sensor.exp")
    coord._get_battery_soc = MagicMock(return_value=50.0)
    coord._cost_history = []
    coord._cost_day = start_day
    coord._cost_import_snap = None
    coord._cost_export_snap = None
    coord._cost_slot_written = None
    coord._cost_prev_soc = None
    # No battery counters: the records carry no savings fields.
    coord._battery_in_sensor = coord._battery_out_sensor = ""
    coord._battery_in_snap = coord._battery_out_snap = None
    coord._resolve_emaldo_entity = lambda key: None
    coord._savings = None
    coord._last_result = None
    # Price of slot i is i (buy) and i / 100 (sell): the record shows which
    # slot's price was used.
    coord._cost_buy_prices = [float(i) for i in range(96)]
    coord._cost_sell_prices = [i / 100 for i in range(96)]
    coord._counters = {"sensor.imp": 0.0, "sensor.exp": 0.0}
    coord._read_counter_kwh = lambda entity_id: coord._counters[entity_id]
    return coord


def _tick(coord, when, import_kwh):
    coord._counters["sensor.imp"] = import_kwh
    asyncio.run(coord._capture_cost_slot(when))


def test_tick_books_the_slot_that_just_elapsed():
    day = datetime(2026, 12, 14, tzinfo=TZ).date()
    coord = _coord(day)
    _tick(coord, datetime(2026, 12, 14, 10, 0, tzinfo=TZ), 100.0)  # seed
    _tick(coord, datetime(2026, 12, 14, 10, 15, tzinfo=TZ), 100.5)

    assert len(coord._cost_history) == 1
    rec = coord._cost_history[0]
    assert rec["slot"] == 40  # 10:00-10:15, not 41
    assert rec["ts"] == "2026-12-14T10:00:00+01:00"
    assert rec["buy"] == 40.0
    assert rec["import_kwh"] == 0.5


def test_midnight_tick_books_last_slot_to_previous_day():
    coord = _coord(datetime(2026, 12, 13, tzinfo=TZ).date())
    _tick(coord, datetime(2026, 12, 13, 23, 45, tzinfo=TZ), 10.0)  # seed
    # 00:00 closes 23:45-24:00 of the 13th, priced with the 13th's vector.
    _tick(coord, datetime(2026, 12, 14, 0, 0, tzinfo=TZ), 10.4)
    # Next day's prices arrive with the 00:01 run.
    coord._cost_buy_prices = [1000.0 + i for i in range(96)]
    coord._cost_sell_prices = [10.0 + i / 100 for i in range(96)]
    # 00:15 closes 00:00-00:15 of the 14th.
    _tick(coord, datetime(2026, 12, 14, 0, 15, tzinfo=TZ), 10.7)

    assert [(r["ts"], r["slot"], r["buy"]) for r in coord._cost_history] == [
        ("2026-12-13T23:45:00+01:00", 95, 95.0),
        ("2026-12-14T00:00:00+01:00", 0, 1000.0),
    ]
    assert round(coord._cost_history[0]["import_kwh"], 4) == 0.4
    assert round(coord._cost_history[1]["import_kwh"], 4) == 0.3


def test_daily_meter_reset_at_midnight_skips_only_that_slot():
    coord = _coord(datetime(2026, 12, 13, tzinfo=TZ).date())
    _tick(coord, datetime(2026, 12, 13, 23, 45, tzinfo=TZ), 25.0)  # seed
    # A daily counter that reset at midnight: the pre-reset part of
    # 23:45-24:00 is unmeasurable, so that slot is skipped ...
    _tick(coord, datetime(2026, 12, 14, 0, 0, tzinfo=TZ), 0.1)
    # ... and the next slot is measured from the post-reset value.
    _tick(coord, datetime(2026, 12, 14, 0, 15, tzinfo=TZ), 0.6)

    assert [(r["slot"], r["import_kwh"]) for r in coord._cost_history] == [(0, 0.5)]


def test_duplicate_tick_is_not_recorded_twice():
    day = datetime(2026, 12, 14, tzinfo=TZ).date()
    coord = _coord(day)
    _tick(coord, datetime(2026, 12, 14, 10, 0, tzinfo=TZ), 100.0)
    _tick(coord, datetime(2026, 12, 14, 10, 15, tzinfo=TZ), 100.5)
    _tick(coord, datetime(2026, 12, 14, 10, 15, 30, tzinfo=TZ), 100.6)

    assert [r["slot"] for r in coord._cost_history] == [40]


def test_spring_dst_tick_books_the_last_winter_slot():
    """03:00 CEST closes 01:45-02:00 CET (02:00-03:00 does not exist)."""
    coord = _coord(datetime(2027, 3, 28, tzinfo=TZ).date())
    _tick(coord, datetime(2027, 3, 28, 1, 45, tzinfo=TZ), 5.0)  # seed
    _tick(coord, datetime(2027, 3, 28, 3, 0, tzinfo=TZ), 5.2)

    assert [(r["ts"], r["slot"]) for r in coord._cost_history] == [
        ("2027-03-28T01:45:00+01:00", 7),
    ]


def test_autumn_dst_tick_books_the_last_summer_slot():
    """02:00 CET (the repeated hour) closes 02:45-03:00 CEST, not 01:45."""
    coord = _coord(datetime(2026, 10, 25, tzinfo=TZ).date())
    _tick(coord, datetime(2026, 10, 25, 2, 45, tzinfo=TZ), 5.0)  # seed, CEST
    _tick(coord, datetime(2026, 10, 25, 2, 0, fold=1, tzinfo=TZ), 5.2)

    assert [(r["ts"], r["slot"]) for r in coord._cost_history] == [
        ("2026-10-25T02:45:00+02:00", 11),
    ]

def test_reset_just_after_midnight_still_records_the_first_slot():
    """#66: the counter resets seconds after 00:00, so the 00:15 tick sees it."""
    coord = _coord(datetime(2026, 12, 13, tzinfo=TZ).date())
    _tick(coord, datetime(2026, 12, 13, 23, 45, tzinfo=TZ), 19.0)  # seed
    # 00:00 still reads yesterday's counter: 23:45-24:00 is a normal slot.
    _tick(coord, datetime(2026, 12, 14, 0, 0, tzinfo=TZ), 19.012)
    # 00:15 reads the counter after its reset: that value is slot 0's energy.
    _tick(coord, datetime(2026, 12, 14, 0, 15, tzinfo=TZ), 0.133)
    _tick(coord, datetime(2026, 12, 14, 0, 30, tzinfo=TZ), 0.2)

    assert [(r["slot"], round(r["import_kwh"], 4)) for r in coord._cost_history] == [
        (95, 0.012),
        (0, 0.133),
        (1, 0.067),
    ]
    assert coord._cost_history[1]["ts"] == "2026-12-14T00:00:00+01:00"


def test_reset_in_any_other_slot_is_still_skipped():
    day = datetime(2026, 12, 14, tzinfo=TZ).date()
    coord = _coord(day)
    _tick(coord, datetime(2026, 12, 14, 10, 0, tzinfo=TZ), 19.0)  # seed
    _tick(coord, datetime(2026, 12, 14, 10, 15, tzinfo=TZ), 0.133)
    _tick(coord, datetime(2026, 12, 14, 10, 30, tzinfo=TZ), 0.2)

    assert [r["slot"] for r in coord._cost_history] == [41]


def test_implausible_value_after_a_midnight_drop_is_not_recorded():
    """A lifetime counter that glitches at midnight is not a daily reset."""
    coord = _coord(datetime(2026, 12, 13, tzinfo=TZ).date())
    _tick(coord, datetime(2026, 12, 13, 23, 45, tzinfo=TZ), 19000.0)  # seed
    _tick(coord, datetime(2026, 12, 14, 0, 0, tzinfo=TZ), 19000.5)
    _tick(coord, datetime(2026, 12, 14, 0, 15, tzinfo=TZ), 150.0)
    _tick(coord, datetime(2026, 12, 14, 0, 30, tzinfo=TZ), 150.2)

    assert [r["slot"] for r in coord._cost_history] == [95, 1]
