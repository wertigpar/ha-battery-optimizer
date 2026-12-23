"""A plan restored after a restart is indexed by slot of day."""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

from . import load_coordinator

coord, _const = load_coordinator()


def test_restored_plan_is_indexed_by_slot_of_day(monkeypatch):
    now = datetime(2026, 1, 10, 12, 0)
    data = {
        "last_run_slot": 40,
        "last_run_initial_soc": 55.0,
        "last_run_scale": 1.0,
        "last_run": now.isoformat(),
        "snapshot": {},
        "plan_slots": [[i, "discharge" if i == 48 else "idle", 50.0, 0.0] for i in range(40, 96)],
    }
    monkeypatch.setattr(coord.dt_util, "now", lambda *a, **k: now)
    monkeypatch.setattr(coord.dt_util, "parse_datetime", datetime.fromisoformat, raising=False)
    c = object.__new__(coord.BatteryOptimizerCoordinator)
    c._runtime_state_restored = False
    c._last_push_ok_at = None
    c.hass = MagicMock()
    c.hass.async_add_executor_job = AsyncMock(return_value=data)

    asyncio.run(c._restore_runtime_state())

    slots = c._last_result.slots
    assert [sp.index for sp in slots] == list(range(96))
    assert slots[48].action == "discharge"
    assert slots[10].action == "none"
    assert c._last_known_soc == 50.0
