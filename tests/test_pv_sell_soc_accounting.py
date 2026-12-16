"""The SoC passes behind the PV-sell plan must agree with the main simulation.

``_correct_soc_for_pv_sells`` (the forecast after a sell window) and
``_forward_soc_sim`` (how long selling may go on) keep their own energy
accounting.  It had drifted from ``_simulate_soc_trajectory`` in two places:

* an idle slot credited the battery with ALL solar, not with what is left
  after the house load;
* a discharge slot with a solar surplus subtracted the idle drain twice.
"""
import pytest

from custom_components.battery_optimizer.optimizer import (
    BatteryConfig,
    SlotPlan,
    _correct_soc_for_pv_sells,
    _forward_soc_sim,
    _simulate_soc_trajectory,
)

N = 96
SELL = range(28, 32)     # 07:00-08:00 sold
SUN = range(28, 60)


def _cfg() -> BatteryConfig:
    return BatteryConfig(
        capacity_kwh=15.0,
        max_charge_kw=5.0,
        max_discharge_kw=5.0,
        charge_efficiency=0.9,
        discharge_efficiency=0.9,
        soc_min=10.0,
        soc_max=100.0,
        base_load_kw=0.8,
    )


def _slots(action: str, soc_pct: float = 30.0) -> list[SlotPlan]:
    return [_slot(s, action if s in SUN else "idle", soc_pct) for s in range(N)]


def _slot(index: int, action: str, soc_pct: float) -> SlotPlan:
    return SlotPlan(index=index, action=action, slot_value=0, buy_price=0.1, sell_price=0.05, soc_after=soc_pct)


def _reference(action: str, solar: list[float], cfg: BatteryConfig, pv: list[bool], start: int, soc: float):
    plan = {s: (action if s in SUN else "idle") for s in range(N)}
    net = [cfg.base_load_kw - kw for kw in solar]
    return _simulate_soc_trajectory(
        plan, net, solar, cfg, start_slot=start, initial_soc_kwh=soc, pv_slots=pv,
    )


@pytest.mark.parametrize("action", ["idle", "discharge"])
@pytest.mark.parametrize("solar_kw", [0.5, 0.9, 2.0, 5.5, 7.0])
def test_passes_agree_with_the_main_simulation(action, solar_kw):
    cfg = _cfg()
    solar = [solar_kw if s in SUN else 0.0 for s in range(N)]
    pv = [s not in SELL for s in range(N)]
    start_kwh = cfg.capacity_kwh * 0.30
    want = _reference(action, solar, cfg, pv, SELL.start, start_kwh)

    slots = _slots(action)
    _correct_soc_for_pv_sells(slots, pv, solar, cfg)
    for s in range(SELL.start, N):
        assert slots[s].soc_after == pytest.approx(want[s] / cfg.capacity_kwh * 100.0, abs=0.06), s


@pytest.mark.parametrize("action", ["idle", "discharge"])
@pytest.mark.parametrize("solar_kw", [0.5, 0.9, 2.0, 5.5, 7.0])
def test_forward_sim_agrees_when_nothing_is_sold(action, solar_kw):
    cfg = _cfg()
    solar = [solar_kw if s in SUN else 0.0 for s in range(N)]
    start_kwh = cfg.capacity_kwh * 0.30
    want = _reference(action, solar, cfg, [True] * N, SUN.start, start_kwh)
    got = _forward_soc_sim(
        cfg, _slots(action), solar, start_kwh, SUN.start, SUN.stop, selling_since=N,
    )
    assert got == pytest.approx(want[SUN.stop - 1])
