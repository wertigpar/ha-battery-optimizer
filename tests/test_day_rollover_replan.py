"""Issue #64: the first checkpoint after midnight builds the new day's plan."""

from datetime import datetime, timedelta
from types import SimpleNamespace

from . import load_coordinator

coord, _const = load_coordinator()


def _coordinator(monkeypatch, now, last_run):
    """A coordinator following its plan exactly: SoC on plan, nothing idle-gapped."""
    monkeypatch.setattr(coord.dt_util, "now", lambda *a, **k: now)
    c = object.__new__(coord.BatteryOptimizerCoordinator)
    c._last_result = SimpleNamespace(
        slots=[
            SimpleNamespace(
                index=i, action="none", soc_after=50.0,
                buy_price=0.0, load_kw=0.0, solar_kw=0.0,
            )
            for i in range(96)
        ]
    )
    c._last_run = last_run
    c._last_idle_gap_rerun = None
    return c


CFG = SimpleNamespace(wear_cost_per_kwh=0.02, soc_min=20.0)


def test_plan_from_yesterday_is_replanned_after_midnight(monkeypatch):
    now = datetime(2026, 12, 23, 0, 1)
    c = _coordinator(monkeypatch, now, last_run=now - timedelta(minutes=16))

    assert c._should_reoptimize(50.0, CFG)


def test_plan_from_today_is_kept_while_followed(monkeypatch):
    now = datetime(2026, 12, 23, 0, 16)
    c = _coordinator(monkeypatch, now, last_run=now - timedelta(minutes=15))

    assert not c._should_reoptimize(50.0, CFG)
