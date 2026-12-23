"""A run does nothing once the coordinator has been shut down."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from . import load_coordinator

coord, _const = load_coordinator()


def test_run_after_shutdown_does_nothing():
    c = object.__new__(coord.BatteryOptimizerCoordinator)
    c._shut_down = True
    c._maybe_sweep_expired_rules = AsyncMock()
    c._push_schedule = AsyncMock()

    assert asyncio.run(c.run_optimizer(reason="checkpoint", force=True)) is None
    c._maybe_sweep_expired_rules.assert_not_awaited()
    c._push_schedule.assert_not_awaited()


def test_shutdown_marks_the_coordinator():
    c = object.__new__(coord.BatteryOptimizerCoordinator)
    c._unsub_pv_transitions = []
    c._unsub_listeners = []
    c._unsub_guard = c._unsub_ha_started = c._unsub_startup = None
    c._sell_back_to_grid_saved = False
    c.hass = MagicMock()

    c.async_shutdown()

    assert c._shut_down
