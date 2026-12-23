"""PV selling is planned for tomorrow too in a two-day horizon."""

import math

from . import load_optimizer

opt, _const = load_optimizer()


def test_tomorrow_gets_pv_sell_slots():
    solar = [3.0 * math.exp(-(((s % 96) - 48) / 14) ** 2) for s in range(192)]
    # Expensive mornings and evenings, cheap middle of the day.
    day = [0.30 if 24 <= s < 40 or 68 <= s < 88 else 0.05 for s in range(96)]
    cfg = opt.BatteryConfig()

    result = opt.optimize(
        day * 2, day * 2, solar, cfg,
        start_slot=56, initial_soc_pct=50.0,
        enable_pv_strategy=True, total_slots=192,
    )

    assert all(result.thirdparty_pv_slots[:96])
    assert not all(result.thirdparty_pv_slots[96:])
