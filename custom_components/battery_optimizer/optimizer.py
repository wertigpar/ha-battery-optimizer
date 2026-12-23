"""Greedy battery optimizer.

Produces a 96-slot charge/discharge schedule that maximises savings
from self-consumption (avoiding grid purchases) and round-trip
arbitrage, accounting for solar, battery wear, and efficiency losses.

The Emaldo battery load-matches during discharge — it covers household
load only and does not export to grid.  Discharge value therefore
equals the grid buy price avoided, not the sell/export price.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field, replace

from .const import (
    SLOT_NO_OVERRIDE,
    SLOT_IDLE,
    SLOTS_PER_DAY,
    SLOT_DURATION_HOURS,
    PUBLISH_CUTOFF_SLOT,
    DEFAULT_VAT_MULTIPLIER,
    DEFAULT_TRANSFER_FEE_BUY,
    DEFAULT_MAX_CHARGE_KW,
    DEFAULT_MAX_DISCHARGE_KW,
    DEFAULT_GRID_CHARGE_SOLAR_AWARE,
)

_LOGGER = logging.getLogger(__name__)

# Energy the forced-sell planner deliberately keeps in the battery on top of
# ``soc_min``: the sale never aims at the floor itself, it stops one
# reserve-length short of it so the window cannot strand the house with an
# empty battery.  Absolute kWh, not a percentage, so it does not rescale with
# capacity.
_FORCED_SELL_RESERVE_KWH = 1.0

# Deepest un-fixable floor violation seen in the current episode.  Module
# state survives across optimizer runs so repeated runs don't re-log the
# same condition; only a deeper dip re-logs.  Reset when a run finds the
# day clean, so the next episode logs fresh.
_soc_floor_warn_depth: float = 0.0


@dataclass
class BatteryConfig:
    """Battery and fee parameters."""

    capacity_kwh: float = 5.0
    # Inverter maximum charge/discharge CAPABILITY in kW, as configured by
    # the user — what the hardware can deliver, never a requested level.
    # Emaldo exposes no other power control and runs the inverter at full
    # power when grid charging or grid discharging, so these kW values also
    # fix the per-slot energy (kW x 0.25 h) — see ``max_charge_per_slot_kwh``
    # / ``max_discharge_per_slot_kwh``.  Under-sizing is safe but leaves
    # headroom unsold; over-sizing plans sell energy the inverter cannot.
    # Assumption: Emaldo's grid power limit is NOT set.  With a limit in
    # place the inverter would move less than this per slot and both
    # per-slot figures would overstate what is actually available.
    max_charge_kw: float = DEFAULT_MAX_CHARGE_KW
    max_discharge_kw: float = DEFAULT_MAX_DISCHARGE_KW
    charge_efficiency: float = 0.95
    discharge_efficiency: float = 0.95
    soc_min: float = 20.0      # percent
    soc_max: float = 100.0     # percent

    vat_multiplier: float = DEFAULT_VAT_MULTIPLIER
    transfer_fee_buy: float = DEFAULT_TRANSFER_FEE_BUY   # €/kWh
    sales_commission: float = 0.002    # €/kWh

    base_load_kw: float = 0.5

    wear_cost_per_kwh: float = 0.03  # € per kWh cycled (default 3 snt/kWh)
    idle_power_kw: float = 0.1       # battery unit idle consumption (kW)
    pv_sell_solar_margin: float = 0.95  # required solar fraction to allow PV selling
    pv_sell_min_price_spread: float = 0.0  # min sell price (€/kWh) to activate PV selling
    pv_sell_margin: float = 1.0  # multiplier on the stored-value sell threshold
    # Confidence factor on forecast solar when crediting discharge-assigned
    # surplus absorption (over-forecast safety — never plan around solar that
    # may not arrive).  1.0 = trust the forecast fully.
    solar_forecast_margin: float = 0.85
    # 0.0 = legacy sizing. 1.0 = fund only the headroom the solar projection
    # leaves, scaled by its own p10/p50 confidence ratio (issue #26). Blends
    # linearly in between.
    grid_charge_solar_aware: float = DEFAULT_GRID_CHARGE_SOLAR_AWARE

    # SoC floor safeguard — keep-alive charging that prevents the battery
    # idle drain from pulling SoC below soc_min on cloudy/no-arbitrage days.
    enable_soc_safeguard: bool = True
    soc_recovery_buffer_pct: float = 5.0  # charge target = soc_min + buffer

    # Plateau-aware overnight drain — when the day starts above the plateau
    # edge (dead stored energy the day plan cannot monetize), discharge the
    # excess overnight to cover the load instead of buying grid power.
    enable_night_drain: bool = True

    # Manual forced-sell arbitrage (battery-only; PV surplus export is
    # handled exclusively by the 3rd-party PV strategy).
    forced_sell_enabled: bool = False
    forced_sell_max_kwh_pd: float = 0.0   # daily kWh cap, 0 = unlimited
    forced_sell_min_profit: float = 0.02  # €/kWh after wear + round-trip
    forced_sell_min_price: float = 0.0    # absolute sell-price floor (€/kWh)

    @property
    def soc_floor_target_pct(self) -> float:
        """Keep-alive charge target: soc_min plus a small recovery buffer."""
        return min(self.soc_min + self.soc_recovery_buffer_pct, self.soc_max)

    @property
    def usable_kwh(self) -> float:
        """Usable energy range in kWh."""
        return self.capacity_kwh * (self.soc_max - self.soc_min) / 100.0

    @property
    def round_trip_factor(self) -> float:
        """Energy kept after one charge-discharge cycle."""
        return self.charge_efficiency * self.discharge_efficiency

    @property
    def max_charge_per_slot_kwh(self) -> float:
        return self.max_charge_kw * SLOT_DURATION_HOURS

    @property
    def max_discharge_per_slot_kwh(self) -> float:
        return self.max_discharge_kw * SLOT_DURATION_HOURS

    @property
    def idle_drain_per_slot_kwh(self) -> float:
        """Energy drained per slot by battery unit idle consumption."""
        return self.idle_power_kw * SLOT_DURATION_HOURS


@dataclass
class SlotPlan:
    """Plan for a single 15-minute slot."""

    index: int
    action: str          # "charge", "discharge", "idle", "none"
    slot_value: int      # emaldo override byte (0-255)
    buy_price: float     # effective €/kWh
    sell_price: float    # effective €/kWh
    solar_kw: float = 0.0
    load_kw: float = 0.0
    soc_after: float = 0.0
    profit: float = 0.0  # estimated slot profit/cost in €
    export_kwh: float = 0.0  # solar exported to grid this slot (kWh)
    sell_kwh: float = 0.0      # kWh force-sold this slot (battery or PV)
    sell_source: str = ""      # "battery" always (PV tier removed)
    grid_import_kwh: float = 0.0       # actual grid import this slot (kWh)
    grid_export_kwh: float = 0.0       # actual grid export this slot (kWh)
    import_energy_cost: float = 0.0    # import energy cost this slot (€)
    import_transfer_cost: float = 0.0  # import transfer cost this slot (€)
    import_tax_cost: float = 0.0       # import tax cost this slot (€)
    import_commission_cost: float = 0.0  # import commission this slot (€)
    export_energy_revenue: float = 0.0   # export energy revenue this slot (€)
    export_commission_cost: float = 0.0  # export commission this slot (€)
    baseline_cost: float = 0.0        # baseline (buy-only) cost this slot (€)
    cycled_kwh: float = 0.0           # battery energy cycled this slot (kWh)


@dataclass
class OptimizationResult:
    """Result of an optimization run."""

    slots: list[SlotPlan] = field(default_factory=list)
    total_profit: float = 0.0
    baseline_cost: float = 0.0  # estimated daily cost without battery (€)
    emaldo_cost: float = 0.0   # estimated daily cost if Emaldo plan followed (€)
    emaldo_modes: list[int] = field(default_factory=list)  # Emaldo AI modes per slot
    emaldo_grid_cost: float = 0.0   # grid cost under Emaldo plan, wear excluded (€)
    emaldo_wear_total: float = 0.0  # wear cost of Emaldo-plan cycles (€)
    emaldo_cycled_kwh: float = 0.0  # battery-internal kWh discharged under Emaldo plan
    charge_slots: int = 0
    discharge_slots: int = 0
    idle_slots: int = 0
    reason: str = ""
    # Slots where the SoC floor safeguard inserted a keep-alive charge.
    safeguard_slots: list[int] = field(default_factory=list)
    # Parallel per-slot PV switch plan (F2 — PV sell strategy).
    # True = third-party PV enabled (battery charges from solar).
    # False = third-party PV disabled (solar sells to grid at spot price).
    # Defaults to all-True (no change in behaviour until _plan_pv_sell_slots fills it).
    thirdparty_pv_slots: list[bool] = field(default_factory=lambda: [True] * 96)
    # Battery cycles and wear accounting (F1 — net savings reporting).
    cycled_kwh: float = 0.0        # battery-internal kWh discharged this plan
    wear_cost_total: float = 0.0   # € of wear from those cycles
    net_profit: float = 0.0        # total_profit minus wear_cost_total
    # Cost decomposition (F1 breakdown attributes).
    remaining_slots: int = 0
    # Baseline (no battery): grid import = full base load, export = solar surplus.
    baseline_import_kwh: float = 0.0
    baseline_export_kwh: float = 0.0
    baseline_import_cost: float = 0.0      # gross grid purchase cost (€)
    baseline_export_revenue: float = 0.0   # net export revenue (€)
    baseline_import_energy: float = 0.0
    baseline_import_transfer: float = 0.0
    baseline_import_tax: float = 0.0
    baseline_import_commission: float = 0.0
    baseline_export_energy: float = 0.0
    baseline_export_commission: float = 0.0
    # Optimizer plan grid decomposition.
    grid_import_kwh: float = 0.0
    grid_export_kwh: float = 0.0
    grid_energy: float = 0.0
    grid_transfer: float = 0.0
    grid_tax: float = 0.0
    grid_commission: float = 0.0
    grid_export_energy: float = 0.0
    grid_export_commission: float = 0.0
    # Emaldo plan grid decomposition.
    emaldo_import_kwh: float = 0.0
    emaldo_export_kwh: float = 0.0
    emaldo_import_energy: float = 0.0
    emaldo_import_transfer: float = 0.0
    emaldo_import_tax: float = 0.0
    emaldo_import_commission: float = 0.0
    emaldo_export_energy: float = 0.0
    emaldo_export_commission: float = 0.0
    trace: dict | None = None   # decision trace — populated on main runs only
    # Manual forced-sell (battery-only arbitrage) report.
    sell_slots: list[int] = field(default_factory=list)
    sell_target_kwh: float = 0.0   # battery kWh reserved for the sell window
    sell_revenue: float = 0.0      # gross sell € (battery + PV surpl.)
    sell_profit: float = 0.0       # net € after wear + round-trip + c_ref
    # Day-boundary snapshot (issue #25): totals for slots [0, SLOTS_PER_DAY)
    # only, captured inside optimize() when the horizon crosses the day
    # boundary.  Day 2 = continuous total - this snapshot.  Keys are
    # OptimizationResult field names for the scalars that accumulate per slot.
    # None on single-day (96-slot) runs, which never cross the boundary.
    day1_totals: dict | None = None

    @property
    def slot_values(self) -> list[int]:
        """96 emaldo override byte values."""
        return [s.slot_value for s in self.slots]


def optimizer_plan_cost_breakdown(result: OptimizationResult) -> dict[str, float]:
    """Subcosts forming the optimizer plan cost (baseline_cost - net_profit).

    grid_cost + wear_cost == the sensor state value.  grid_cost is the grid
    purchase cost under the plan (baseline minus gross savings); wear_cost is
    battery wear.  Money attrs 4 dp, cycled 3 dp (mirrors the savings sensor).
    """
    return {
        "grid_cost": round(result.baseline_cost - result.total_profit, 4),
        "wear_cost": round(result.wear_cost_total, 4),
        "cycled_kwh": round(result.cycled_kwh, 3),
        "grid_import_kwh": round(result.grid_import_kwh, 3),
        "grid_export_kwh": round(result.grid_export_kwh, 3),
        "grid_energy": round(result.grid_energy, 4),
        "grid_transfer": round(result.grid_transfer, 4),
        "grid_tax": round(result.grid_tax, 4),
        "grid_commission": round(result.grid_commission, 4),
        "grid_export_energy": round(result.grid_export_energy, 4),
        "grid_export_commission": round(result.grid_export_commission, 4),
    }


def emaldo_plan_cost_breakdown(result: OptimizationResult) -> dict[str, float]:
    """Subcosts forming the Emaldo plan cost (grid cost plus wear).

    emaldo_grid_cost + emaldo_wear_cost == the sensor state value
    (``emaldo_cost``).  Money attrs 4 dp, cycled 3 dp.
    """
    return {
        "emaldo_grid_cost": round(result.emaldo_grid_cost, 4),
        "emaldo_wear_cost": round(result.emaldo_wear_total, 4),
        "emaldo_cycled_kwh": round(result.emaldo_cycled_kwh, 3),
        "emaldo_import_kwh": round(result.emaldo_import_kwh, 3),
        "emaldo_export_kwh": round(result.emaldo_export_kwh, 3),
        "emaldo_energy": round(result.emaldo_import_energy, 4),
        "emaldo_transfer": round(result.emaldo_import_transfer, 4),
        "emaldo_tax": round(result.emaldo_import_tax, 4),
        "emaldo_commission": round(result.emaldo_import_commission, 4),
        "emaldo_export_energy": round(result.emaldo_export_energy, 4),
        "emaldo_export_commission": round(result.emaldo_export_commission, 4),
    }


def baseline_cost_breakdown(result: OptimizationResult) -> dict[str, float]:
    """Subcosts forming the baseline cost (no-battery scenario).

    baseline_import_cost - baseline_export_revenue == the sensor state value.
    Import cost = energy + transfer + tax + commission; export revenue =
    export energy minus commission.  Money attrs 4 dp, kWh 3 dp.
    """
    return {
        "import_cost": round(result.baseline_import_cost, 4),
        "export_revenue": round(result.baseline_export_revenue, 4),
        "import_kwh": round(result.baseline_import_kwh, 3),
        "export_kwh": round(result.baseline_export_kwh, 3),
        "import_energy": round(result.baseline_import_energy, 4),
        "import_transfer": round(result.baseline_import_transfer, 4),
        "import_tax": round(result.baseline_import_tax, 4),
        "import_commission": round(result.baseline_import_commission, 4),
        "export_energy": round(result.baseline_export_energy, 4),
        "export_commission": round(result.baseline_export_commission, 4),
        "remaining_slots": result.remaining_slots,
    }


def _decompose_buy(price: float, cfg: BatteryConfig) -> tuple[float, float, float, float]:
    """Decompose buy_price into (energy, transfer, tax, commission) per kWh.

    Finnish household pricing: buy = spot × VAT + transfer + commission.
    Import tax (VAT on energy) is zero when the energy price is negative.
    Sum of components == buy_price.
    """
    spot = (price - cfg.transfer_fee_buy - cfg.sales_commission) / cfg.vat_multiplier
    transfer = cfg.transfer_fee_buy
    tax = max(0.0, spot) * (cfg.vat_multiplier - 1.0)
    energy = price - transfer - tax - cfg.sales_commission
    return (energy, transfer, tax, cfg.sales_commission)


def _decompose_sell(price: float, cfg: BatteryConfig) -> tuple[float, float, float]:
    """Decompose sell_price into (energy, tax, commission) per kWh.

    No export tax for Finnish household customers; sell = spot − commission.
    Export revenue = energy − commission.
    """
    spot = price + cfg.sales_commission
    return (spot, 0.0, cfg.sales_commission)


def compute_prices(
    spot_prices: list[float],
    cfg: BatteryConfig,
) -> tuple[list[float], list[float]]:
    """Convert spot prices to 96 x 15-min buy/sell prices (€/kWh).

    Args:
        spot_prices: Spot prices in €/kWh.  Can be:
            - 96 values (already 15-minute resolution)
            - 24 values (hourly, each expanded to 4 slots)
        cfg: Battery/fee configuration.

    Returns:
        (buy_prices, sell_prices) each 96 floats.
    """
    buy: list[float] = []
    sell: list[float] = []

    if len(spot_prices) >= SLOTS_PER_DAY:
        # Already 15-minute resolution
        for spot in spot_prices[:SLOTS_PER_DAY]:
            vat = cfg.vat_multiplier if spot >= 0.0 else 1.0  # no VAT amplification on negative spot
            buy.append(spot * vat + cfg.transfer_fee_buy)
            sell.append(spot - cfg.sales_commission)
    else:
        # Hourly — expand each to 4 slots
        for spot in spot_prices[:24]:
            vat = cfg.vat_multiplier if spot >= 0.0 else 1.0  # no VAT amplification on negative spot
            b = spot * vat + cfg.transfer_fee_buy
            s = spot - cfg.sales_commission
            for _ in range(4):
                buy.append(b)
                sell.append(s)

    # Pad to 96 if input was shorter
    while len(buy) < SLOTS_PER_DAY:
        buy.append(buy[-1] if buy else 0.0)
        sell.append(sell[-1] if sell else 0.0)
    return buy[:SLOTS_PER_DAY], sell[:SLOTS_PER_DAY]


def interpolate_solar_to_15min(slots_30min: list[float]) -> list[float]:
    """Expand 48 x 30-min kW values to 96 x 15-min values (flat)."""
    result: list[float] = []
    for kw in slots_30min:
        result.append(kw)
        result.append(kw)
    while len(result) < SLOTS_PER_DAY:
        result.append(0.0)
    return result[:SLOTS_PER_DAY]


def compute_solar_confidence_ratio(detailed: list[dict] | None) -> float | None:
    """p10/p50 energy ratio of a Solcast ``detailedForecast``.

    Returns None when the forecast is absent, when p50 energy is zero, or when
    **no slot reports ``pv_estimate10`` at all** — in every such case no
    confidence information exists and the caller must fall back to legacy
    sizing.  The middle case used to substitute p50 for a missing p10, which
    reported *perfect* confidence and collapsed the overnight charge to zero;
    that is the unsafe direction and contradicts the module rule "when
    uncertain, charge more".

    A partially populated payload is answered from the slots that do report
    p10.  Both totals are then restricted to those slots so the result stays a
    true p10/p50 ratio; dividing a partial p10 by the *whole-day* p50 would
    deflate it purely by the un-covered slots, i.e. bias confidence downward.

    The ratio is energy-weighted, so one large low-p10 slot dominates, which
    is the behaviour we want.  The ``_solar_scale`` multiplier is deliberately
    excluded: it is a constant on both series and would cancel anyway.
    """
    if not detailed or not isinstance(detailed, list):
        return None
    p10 = 0.0
    p50 = 0.0
    covered = False
    for slot in detailed:
        # `is None` (rather than falsy) so a reported 0.0 counts as coverage.
        raw10 = slot.get("pv_estimate10")
        if raw10 is None:
            continue
        covered = True
        p10 += float(raw10 or 0.0)
        p50 += float(slot.get("pv_estimate", 0.0) or 0.0)
    if not covered or p50 <= 0.0:
        return None
    return max(0.0, min(1.0, p10 / p50))


def _soc_to_charge_target(soc_max: float) -> int:
    """Convert a SoC max % to an emaldo charge slot value.

    Emaldo slot values 1-100 mean 'charge until battery reaches N%'.
    """
    return min(int(soc_max), 100)


def _soc_to_discharge_target(soc_min: float) -> int:
    """Convert a SoC min % to an emaldo discharge slot value.

    Values 129-255: discharge down to (256-value)%.
    """
    target = max(int(soc_min), 0)
    return (256 - target) & 0xFF


def _case_b_grid_charge(
    cfg: BatteryConfig,
    soc_max_kwh: float,
    current_soc_kwh: float,
    available_soc: float,
    solar_confidence_ratio: float | None,
    *,
    hedge_net_cost: float | None = None,
    hedge_net_benefit: float | None = None,
    hedge_value_kwh: float | None = None,
) -> float:
    """How much grid charging may fund toward soc_max (Case B round trip).

    At solar-aware blend weight 0.0 this returns the legacy value
    ``max(0.0, soc_max_kwh - current_soc_kwh)`` exactly, so the default
    configuration is byte-identical.

    Above 0.0 the amount blends toward what solar will *not* fill.  The
    ceiling uses a pessimistic SoC scaled by the forecast's own p10/p50
    ratio, so a day whose forecast disagrees with itself keeps a large
    ceiling and still charges, while a confident clear day charges nothing.

    The ceiling is clamped to ``full``: soc_max minus current SoC is the most
    energy that can physically be charged, so no solar estimate or ratio may
    raise the allowance above it.  The clamp is also what makes an unconfident
    day degrade back to the legacy headroom for any ``current_soc_kwh >= 0``.

    Args:
        available_soc: battery-internal SoC after solar-only charging, kWh
            (post ``charge_efficiency``, the same unit as ``current_soc_kwh``).
        current_soc_kwh: true current battery-internal SoC, kWh; may be slightly
            negative.
        solar_confidence_ratio: forecast p10/p50 ratio.  ``None`` means no
            disagreement information was available, which is treated as
            *legacy sizing* rather than as full confidence: an unknown ratio
            must not read as a confident forecast.
    """
    full = max(0.0, soc_max_kwh - current_soc_kwh)
    # `or 0.0` absorbs a None weight (corrupted config) the same way the
    # isfinite check below absorbs NaN/inf: fall back to legacy sizing instead
    # of raising TypeError and aborting the whole coordinator update.
    w = float(cfg.grid_charge_solar_aware or 0.0)
    # Non-finite weights (a corrupted config value; vol.Range does not reject
    # NaN) must fall back to legacy sizing, never read as "fully on".
    if not math.isfinite(w) or w <= 0.0:
        return full
    w = min(1.0, w)
    if solar_confidence_ratio is None:
        # No p10/p50 dispersion information at all. Blending toward a
        # "solar will definitely fill it" ceiling of zero would leave the
        # battery empty into the morning peak — the exact waste this sizing
        # exists to prevent. Without a ratio there is no evidence solar fills
        # it, so behave exactly like legacy.
        return full
    ratio = max(0.0, min(1.0, float(solar_confidence_ratio)))
    pessimistic_soc = available_soc * ratio
    solar_ceiling = min(full, max(0.0, soc_max_kwh - pessimistic_soc))
    # Value gate (issue #32): the hedge is the energy above what the *median*
    # forecast leaves unfilled.  If the median holds, that energy displaces PV
    # that would have been exported (cost); if the pessimistic forecast holds,
    # it avoids a pricier evening buy (benefit).  Keep the hedge only when the
    # benefit per kWh beats the cost; otherwise trust the median forecast.
    # Both inputs None (no price information) keeps the pre-gate behaviour.
    #
    # ``hedge_value_kwh`` (issue #32, proportional form): the battery-internal
    # energy of the discharge slots whose own benefit beats the cost.  The
    # hedge is then kept for exactly that much above the median ceiling -
    # the cheap-to-insure evening slots - instead of all or nothing on the
    # average price.  Takes precedence over the binary gate when given.
    if hedge_value_kwh is not None:
        median_ceiling = min(full, max(0.0, soc_max_kwh - available_soc))
        solar_ceiling = min(
            solar_ceiling, median_ceiling + max(0.0, float(hedge_value_kwh))
        )
    elif (
        hedge_net_cost is not None
        and hedge_net_benefit is not None
        and hedge_net_benefit <= hedge_net_cost
    ):
        median_ceiling = min(full, max(0.0, soc_max_kwh - available_soc))
        solar_ceiling = min(solar_ceiling, median_ceiling)
    return full * (1.0 - w) + solar_ceiling * w


def speculative_precharge_slots(
    buy_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    current_soc_pct: float,
    *,
    now_slot: int,
    tomorrow_available: bool,
    horizon_days: int,
    safety_soc_frac: float,
    price_ceiling: float,
    max_kwh_frac: float,
    low_solar_frac: float,
    require_low_solar: bool,
    regime_engaged: bool = False,
    publish_cutoff_slot: int = PUBLISH_CUTOFF_SLOT,
    tomorrow_end_soc_pct: float | None = None,
) -> set[int]:
    """Select today's slots to speculatively grid-charge for safety.

    Pure / side-effect-free: returns slot indices to force-charge.  The
    coordinator merges the result into the optimizer plan *after* optimize(),
    mirroring how user rules override actions.

    Two modes:

    Pre-publish (tomorrow unknown) — fire conditions (all must hold):
      1. SoC below the safety target.
      2. Weak-solar signal (unless require_low_solar is off) — low forecast
         OR the durable solar_regime detector is engaged.
      3. Cheap slots (effective buy <= ceiling) exist today.
      4. horizon_days == 1  -> the cheap window closes *before* the
         next-day price publish (max cheap slot < publish_cutoff_slot).
         Otherwise the post-publish optimizer handles it (Case 2, no waste).
         horizon_days == 2  -> fire whenever tomorrow is unknown, regardless
         of when the cheap window closes (charge ahead of a possible day+2
         spike).

    Day+2 hedge (tomorrow known, horizon_days >= 2) — hedge a likely day+2
    price spike.  Tomorrow's optimized plan already exists (the coordinator
    passes its projected end-SoC as `tomorrow_end_soc_pct`); if that plan would
    leave the battery low — because tomorrow is cheap so the optimizer does no
    grid top-up and self-consumption drains it — top up gently tonight using
    cheap grid energy, entering the unknown day+2 with a safety buffer.
    Fire conditions (all must hold):
      1. SoC below the safety target (T0).
      2. tomorrow_end_soc_pct is known and below the safety target (drain risk).
      3. Cheap slots exist tonight (no publish cutoff — we hedge day+2).

    Selected slots are the cheapest `n`, where `n` is sized so cumulative
    charge reaches the smaller of: energy-to-safety, headroom to Max SoC, and
    max_kwh_frac of the usable band.
    """
    band_kwh = cfg.capacity_kwh * (cfg.soc_max - cfg.soc_min) / 100.0
    safety_target = cfg.soc_min + safety_soc_frac * (cfg.soc_max - cfg.soc_min)

    if current_soc_pct >= safety_target:
        return set()

    if tomorrow_available:
        # Tomorrow's prices are known, so the optimizer already plans tomorrow.
        # With horizon_days < 2 there is nothing to speculate: the normal
        # optimizer handles tomorrow.  With horizon_days >= 2 we additionally
        # hedge a day+2 spike when tomorrow's own plan would leave us low.
        if horizon_days < 2:
            return set()
        if tomorrow_end_soc_pct is None:
            return set()
        if tomorrow_end_soc_pct >= safety_target:
            return set()
        candidates = _cheap_slots(buy_prices, now_slot, price_ceiling)
        if not candidates:
            return set()
        return _size_charge(
            candidates, buy_prices, cfg, current_soc_pct,
            safety_target, band_kwh, max_kwh_frac,
        )

    # ---- Pre-publish (tomorrow unknown) ----
    solar_sum = sum(solar_15min[:SLOTS_PER_DAY])
    weak_solar = (solar_sum < band_kwh * low_solar_frac) or regime_engaged
    if require_low_solar and not weak_solar:
        return set()

    candidates = _cheap_slots(buy_prices, now_slot, price_ceiling)
    if not candidates:
        return set()

    if horizon_days <= 1 and max(candidates) >= publish_cutoff_slot:
        # Cheap window extends past publish → let the post-publish optimizer
        # decide (Case 2).  Avoids buying now then topping up again later.
        return set()

    return _size_charge(
        candidates, buy_prices, cfg, current_soc_pct,
        safety_target, band_kwh, max_kwh_frac,
    )


def cheap_charge_slots(
    buy_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    current_soc_pct: float,
    *,
    now_slot: int,
    tomorrow_available: bool,
    only_when_tomorrow_unknown: bool,
    price_threshold: float,
    plan_actions: dict[int, str] | None = None,
    min_need_kwh: float = 0.05,
) -> set[int]:
    """Today's slots to grid-charge because the energy is nearly free (#31).

    Pure / side-effect-free; the coordinator merges the result after
    optimize() the same way it merges the speculative pre-charge.

    Before the next-day prices are published the plan ends at midnight and
    stored energy has no value past it, so the optimizer buys nothing for an
    unknown tomorrow even at a zero price.  This rule fills that gap: every
    remaining slot of today whose effective buy price is at or below
    ``price_threshold`` is charged, cheapest first, until the headroom that
    today's own PV surplus would not fill anyway is used up - so the charge
    never displaces solar (the #26/#32 lesson).  Slots the plan already
    charges count toward the need; slots it discharges are left alone.

    Returns the empty set when the rule is restricted to unknown-tomorrow
    days and tomorrow is known, when no slot is cheap enough, or when PV
    alone fills the battery.
    """
    if only_when_tomorrow_unknown and tomorrow_available:
        return set()
    n_today = min(SLOTS_PER_DAY, len(buy_prices))
    candidates = [
        s for s in range(max(0, now_slot), n_today)
        if buy_prices[s] <= price_threshold
    ]
    if not candidates:
        return set()
    soc_kwh = cfg.capacity_kwh * current_soc_pct / 100.0
    soc_max_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0
    headroom = max(0.0, soc_max_kwh - soc_kwh)
    pv_fill = 0.0
    for s in range(max(0, now_slot), n_today):
        solar_kw = solar_15min[s] if s < len(solar_15min) else 0.0
        surplus_kw = solar_kw - cfg.base_load_kw
        if surplus_kw > 0:
            pv_fill += (
                min(surplus_kw, cfg.max_charge_kw)
                * SLOT_DURATION_HOURS
                * cfg.charge_efficiency
            )
    pv_fill *= cfg.solar_forecast_margin
    need = headroom - pv_fill
    if need < min_need_kwh:
        return set()
    per_slot = cfg.max_charge_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
    if per_slot <= 0:
        return set()
    chosen: set[int] = set()
    acc = 0.0
    for s in sorted(candidates, key=lambda s: (buy_prices[s], s)):
        action = plan_actions.get(s) if plan_actions else None
        if action in ("charge", "charge_floor"):
            acc += per_slot   # already charging: counts, not re-selected
        elif action == "discharge":
            continue          # a user rule or the plan needs this slot
        else:
            chosen.add(s)
            acc += per_slot
        if acc >= need:
            break
    return chosen


def _cheap_slots(
    buy_prices: list[float], now_slot: int, price_ceiling: float
) -> list[int]:
    """Slot indices from now until end of day where effective buy <= ceiling."""
    return [
        s
        for s in range(max(now_slot, 0), SLOTS_PER_DAY)
        if s < len(buy_prices) and buy_prices[s] <= price_ceiling
    ]


def _size_charge(
    candidates: list[int],
    buy_prices: list[float],
    cfg: BatteryConfig,
    current_soc_pct: float,
    safety_target: float,
    band_kwh: float,
    max_kwh_frac: float,
) -> set[int]:
    """Size the charge to safety (capped) and return the cheapest slots."""
    needed_kwh = (safety_target - current_soc_pct) / 100.0 * cfg.capacity_kwh
    headroom_kwh = (cfg.soc_max - current_soc_pct) / 100.0 * cfg.capacity_kwh
    needed_kwh = min(needed_kwh, headroom_kwh, max_kwh_frac * band_kwh)
    if needed_kwh <= 0:
        return set()
    per_slot_kwh = cfg.max_charge_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
    if per_slot_kwh <= 0:
        return set()
    n_slots = max(1, math.ceil(needed_kwh / per_slot_kwh))
    cheapest = sorted(candidates, key=lambda s: (buy_prices[s], s))
    return set(cheapest[:n_slots])


def _simulate_soc_trajectory(
    plan_actions: dict[int, str],
    net_loads: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    *,
    start_slot: int,
    initial_soc_kwh: float,
    charge_targets: dict[int, int] | None = None,
    discharge_targets: dict[int, int] | None = None,
    pv_slots: list[bool] | None = None,
    total_slots: int = SLOTS_PER_DAY,
) -> list[float]:
    """Forward-simulate the true (unclamped) SoC trajectory in kWh.

    Unlike the result-building pass, the lower bound is the physical 0 kWh,
    NOT soc_min — so the trajectory reveals slots where idle drain pulls
    the battery below the configured floor.  Used by the SoC safeguard.

    Returns one SoC value (kWh) after each slot in the requested horizon.
    """
    n = total_slots
    soc_max_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0
    floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
    idle_drain = cfg.idle_drain_per_slot_kwh
    soc = initial_soc_kwh
    out: list[float] = []

    for s in range(n):
        if s < start_slot:
            out.append(soc)
            continue
        action = plan_actions.get(s)
        if action == "charge":
            target_kwh = cfg.capacity_kwh * (charge_targets or {}).get(s, int(cfg.soc_max)) / 100.0
            charge_kwh = cfg.max_charge_per_slot_kwh * cfg.charge_efficiency
            # Physically a "charge to N%" byte is a no-op when the battery
            # is already above N% — it never discharges down to its target.
            # Idle drain still applies.
            soc = max(
                soc - idle_drain,
                min(soc + charge_kwh - idle_drain, target_kwh),
            )
        elif action == "charge_floor":
            # Keep-alive charge: battery charges only up to the floor target
            # ("charge to N%" byte stops at N%).
            add = min(
                cfg.max_charge_per_slot_kwh * cfg.charge_efficiency,
                max(0.0, floor_target_kwh - soc),
            )
            soc = min(soc + add - idle_drain, soc_max_kwh)
        elif action == "discharge":
            if net_loads[s] > 0:
                load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
                floor_pct = (discharge_targets or {}).get(s, int(cfg.soc_min))
                floor_kwh = cfg.capacity_kwh * floor_pct / 100.0
                # The firmware stops discharging at the slot's SoC marker
                # (user floor N for masked slots, else soc_min) — model that.
                battery_draw = min(
                    load_kwh / cfg.discharge_efficiency,
                    max(0.0, soc - floor_kwh),
                )
                soc = soc - battery_draw - idle_drain
            else:
                # Solar surplus during discharge: only charges the battery when
                # PV is enabled.  Sold solar (pv_slots[s] is False) goes to the
                # grid, so it must not raise the battery SoC forecast.
                pv_on = pv_slots[s] if (pv_slots and s < len(pv_slots)) else True
                if pv_on:
                    surplus_kw = min(-net_loads[s], cfg.max_charge_kw)
                    solar_kwh = surplus_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
                    soc = min(soc + solar_kwh - idle_drain, soc_max_kwh)
                else:
                    soc = soc - idle_drain
        else:
            # idle / none — absorbs solar surplus only when PV is enabled;
            # sold solar goes to the grid, not the battery.
            pv_on = pv_slots[s] if (pv_slots and s < len(pv_slots)) else True
            if pv_on and net_loads[s] < 0:
                charge_kwh = min(-net_loads[s], cfg.max_charge_kw) * SLOT_DURATION_HOURS * cfg.charge_efficiency
                soc = min(soc + charge_kwh - idle_drain, soc_max_kwh)
            else:
                soc = soc - idle_drain
        soc = max(soc, 0.0)
        out.append(soc)

    return out


def _find_rescue_slot(
    plan_actions: dict[int, str],
    buy_prices: list[float],
    start_slot: int,
    violation_slot: int,
) -> int | None:
    """Pick a committed discharge slot to flip into a floor-charge slot.

    When the safeguard finds no free slot before a violation, the dip usually
    comes from a planned discharge run ending at the floor: idle drain pushes
    the trajectory slightly below soc_min right after the run.  Instead of
    giving up (and logging the episode), flip the cheapest committed discharge
    slot inside the violated window into ``charge_floor`` — that slot re-buys
    what the run discharged, lifting the whole trajectory after it back above
    the floor.  The reserve (A) prevents most of these; the rescue is the
    fallback for committed plans that predate the reserve or exceed it.

    Cost minimisation: the cheapest discharge slot (by buy price, then closest
    to the violation on ties) is sacrificed; the expensive slots still run.
    Returns None when the window contains no discharge slot to sacrifice.
    """
    rescues = [
        s for s in range(start_slot, violation_slot + 1)
        if plan_actions.get(s) == "discharge"
    ]
    if not rescues:
        return None
    return min(rescues, key=lambda s: (round(buy_prices[s], 4), -s))


def _apply_soc_safeguard(
    plan_actions: dict[int, str],
    buy_prices: list[float],
    net_loads: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    *,
    start_slot: int,
    initial_soc_kwh: float,
    total_slots: int = SLOTS_PER_DAY,
    charge_targets: dict[int, int] | None = None,
) -> list[int]:
    """Insert keep-alive charge slots so SoC never falls below soc_min.

    The battery unit's idle consumption (~0.1 kW) drains SoC continuously.
    On cloudy days with no profitable arbitrage, the greedy pass plans zero
    charge slots and the battery self-discharges below soc_min for days.

    This pass is a CONSTRAINT, not a trade: no profitability test is applied,
    but cost is minimised — charging happens at the cheapest available
    buy-price slot before each projected violation, and only up to
    ``soc_floor_target_pct`` (soc_min + small buffer), so the energy bought
    is just a few hundred Wh.  When no free slot exists, the cheapest
    committed discharge slot in the violated window is flipped into a
    floor-charge slot instead (the rescue) — the one trade this pass makes,
    and only the cheapest slot is sacrificed.

    Mutates plan_actions in place (adds "charge_floor" entries).
    Returns the list of inserted slot indices.
    """
    # Module-level dedup state: read AND written here, so it must be
    # declared global — otherwise the assignments below shadow it and the
    # first read raises UnboundLocalError.
    global _soc_floor_warn_depth

    if not cfg.enable_soc_safeguard:
        return []

    soc_min_kwh = cfg.capacity_kwh * cfg.soc_min / 100.0
    # Small tolerance so a trajectory grazing the floor doesn't trigger.
    tolerance_kwh = cfg.capacity_kwh * 0.005

    inserted: list[int] = []
    max_iterations = 24 + max(0, total_slots - SLOTS_PER_DAY)
    search_from = start_slot  # advanced past violations that cannot be fixed

    for _ in range(max_iterations):
        traj = _simulate_soc_trajectory(
            plan_actions, net_loads, solar_15min, cfg,
            start_slot=start_slot, initial_soc_kwh=initial_soc_kwh,
            total_slots=total_slots,
            charge_targets=charge_targets,
        )
        violation_slot = next(
            (
                s for s in range(search_from, total_slots)
                if traj[s] < soc_min_kwh - tolerance_kwh
            ),
            None,
        )
        if violation_slot is None:
            # Day is clean — forget the previous episode's max depth so a
            # future un-fixable violation logs again instead of being
            # silenced by the stale max.
            _soc_floor_warn_depth = 0.0
            break

        # Charge must happen at or before the violation.  Candidates are
        # slots not already committed to charge/discharge.
        floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
        candidates = [
            s for s in range(start_slot, violation_slot + 1)
            if plan_actions.get(s) not in ("charge", "charge_floor", "discharge")
        ]

        # Deficit filter: only insert a keep-alive charge when the battery
        # is genuinely below the floor target at that slot.  A charge when
        # soc_before already sits at/above the floor target is a no-op: it
        # adds energy but the trajectory above the floor is fine either way,
        # and on a flat day it manufactures uneconomical grid top-ups.
        # Simulate the SoC entering each candidate slot from the trajectory.
        def _soc_before(slot: int) -> float:
            if slot == start_slot:
                return initial_soc_kwh
            return traj[slot - 1]

        deficit_candidates = [
            s for s in candidates if _soc_before(s) < floor_target_kwh
        ]
        if deficit_candidates:
            # Cheapest buy price wins; on (near-)equal prices prefer the slot
            # closest to the violation — charging right before the dip yields
            # maximum idle-drain headroom per top-up, whereas charging early
            # is partially wasted (battery may already be near the floor target).
            cheapest = min(deficit_candidates, key=lambda s: (round(buy_prices[s], 4), -s))
            plan_actions[cheapest] = "charge_floor"
            inserted.append(cheapest)
            continue

        # Rescue re-buy path: flip the cheapest committed discharge slot in
        # the window into a floor-charge slot, but only when that slot starts
        # below the floor target.  A discharge that begins above the floor
        # must not be cancelled to top up a floor that is not violated.
        rescue_slot = next(
            (
                s for s in sorted(
                    range(start_slot, violation_slot + 1),
                    key=lambda s: (round(buy_prices[s], 4), -s),
                )
                if plan_actions.get(s) == "discharge"
                and _soc_before(s) < floor_target_kwh
            ),
            None,
        )
        if rescue_slot is not None:
            plan_actions[rescue_slot] = "charge_floor"
            inserted.append(rescue_slot)
            # No search_from advance: re-simulate so any downstream
            # violations (post-rescue) still get checked.  A deep dip
            # flips multiple discharge slots over successive iterations.
            continue

        # Neither a free deficit slot nor a deficit discharge slot: skip
        # past it and look for later, fixable violations instead of giving
        # up entirely.
        depth_pct = (soc_min_kwh - traj[violation_slot]) / cfg.capacity_kwh * 100.0
        if depth_pct > _soc_floor_warn_depth:
            _soc_floor_warn_depth = depth_pct
            # INFO for routine shallow dips (<3%): expected on cloudy /
            # no-arbitrage days, self-resolves.  WARNING only for deep
            # dips that may warrant attention.
            log = _LOGGER.warning if depth_pct >= 3.0 else _LOGGER.info
            log(
                "SoC safeguard: floor violation at slot %d (%.1f%% below floor) "
                "has no free or rescueable slot for a keep-alive charge — skipping",
                violation_slot, depth_pct,
            )
        search_from = violation_slot + 1
        continue

    if inserted:
        _LOGGER.info(
            "SoC safeguard: inserted %d keep-alive charge slot(s) at %s "
            "(target %.0f%%) to hold SoC above %.0f%%",
            len(inserted), sorted(inserted),
            cfg.soc_floor_target_pct, cfg.soc_min,
        )
    return inserted


def _plan_pv_sell_slots(
    cfg: BatteryConfig,
    slots: list[SlotPlan],
    solar_15min: list[float],
    buy_prices: list[float],
    sell_prices: list[float],
    *,
    start_slot: int = 0,
    initial_soc_kwh: float | None = None,
    total_slots: int = SLOTS_PER_DAY,
) -> list[bool]:
    """Plan which solar slots should sell to grid vs charge the battery.

    Strategy: sell expensive morning solar, then let the battery charge to
    100% uninterrupted from a single cutover point onward.

    A single cutover slot T divides the day:
      [start_slot, T)  — PV off: sell to grid (if sell price beats storage)
      [T, end)         — PV on:  solar charges battery (default)

    T is the LATEST moment we can start charging and still reach soc_max
    from solar alone.  By default T ≤ noon (slot 48); it is moved earlier
    only when post-noon solar is insufficient to fill the battery.

    If total available solar cannot fill the battery, no selling happens.

    Grid-charge slots (action == "charge") are never overridden.

    Returns:
        list[bool] of length total_slots.
        True  = third-party PV enabled  (solar charges battery — default).
        False = third-party PV disabled (solar exported to grid at spot price).
    """
    n = total_slots
    pv_slots = [True] * n

    _MIN_SOLAR_KW = 0.1
    # Selling is capped at noon by default.  Morning is when prices are
    # elevated; afternoon/midday is when the battery should charge.
    NOON_SLOT = 48  # slot 48 × 15 min = 12:00 local time

    soc_max_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0

    slot_map: dict[int, SlotPlan] = {sp.index: sp for sp in slots}

    # Current SoC at the start of the plan window.  Prefer the explicit
    # initial value — the per-slot soc_after is a *post-slot* value and was
    # historically clamped at soc_min, overstating real SoC on low days.
    if initial_soc_kwh is not None:
        current_soc_kwh = initial_soc_kwh
    else:
        first_sp = slot_map.get(start_slot)
        current_soc_kwh = (first_sp.soc_after * cfg.capacity_kwh / 100.0) if first_sp else cfg.capacity_kwh * cfg.soc_min / 100.0

    # How much net solar the battery still needs to reach soc_max.
    needed_kwh = max(0.0, soc_max_kwh - current_soc_kwh)

    if needed_kwh < 0.01:
        # Battery is already full — hardware exports excess automatically.
        return pv_slots

    # Compute cumulative net-solar available from each slot onward.
    # Only count slots where solar genuinely charges the battery
    # (net surplus after base load, not grid-charge slots).
    remaining_solar: list[float] = [0.0] * (n + 1)
    for s in range(n - 1, -1, -1):
        sp = slot_map.get(s)
        charge_kwh = 0.0
        if solar_15min[s] >= _MIN_SOLAR_KW and (sp is None or sp.action not in ("charge", "charge_floor")):
            net_kw = solar_15min[s] - cfg.base_load_kw
            if net_kw > 0.0:
                charge_kw = min(net_kw, cfg.max_charge_kw)
                charge_kwh = charge_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
        remaining_solar[s] = remaining_solar[s + 1] + charge_kwh

    # If total solar (from start_slot onward) cannot fill the battery,
    # selling would only make things worse — skip.
    if remaining_solar[start_slot] < needed_kwh * cfg.pv_sell_solar_margin:
        return pv_slots

    # Floor recovery determines when selling may start: below the SoC floor
    # the first solar must recharge the battery to soc_min + buffer BEFORE
    # any selling (deep-low dwell is the worst case for LFP longevity).
    effective_noon = min(NOON_SLOT, n)
    sell_from = start_slot
    floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
    if current_soc_kwh < floor_target_kwh:
        soc_sim = current_soc_kwh
        recovery_slot: int | None = None
        for s in range(start_slot, effective_noon):
            sp = slot_map.get(s)
            charge_kwh = 0.0
            if solar_15min[s] >= _MIN_SOLAR_KW and (sp is None or sp.action not in ("charge", "charge_floor")):
                net_kw = solar_15min[s] - cfg.base_load_kw
                if net_kw > 0.0:
                    charge_kwh = min(net_kw, cfg.max_charge_kw) * SLOT_DURATION_HOURS * cfg.charge_efficiency
            soc_sim = max(soc_sim + charge_kwh - cfg.idle_drain_per_slot_kwh, 0.0)
            if soc_sim >= floor_target_kwh:
                recovery_slot = s + 1
                break
        if recovery_slot is None:
            # Floor cannot be reached before the cutover — keep all solar.
            _LOGGER.info(
                "PV sell strategy: SoC %.1f%% below floor %.1f%% and solar "
                "before cutover cannot recover it — selling skipped",
                current_soc_kwh / cfg.capacity_kwh * 100.0,
                cfg.soc_floor_target_pct,
            )
            return pv_slots
        sell_from = recovery_slot
        _LOGGER.info(
            "PV sell strategy: SoC below floor — solar charges battery to "
            "%.0f%% first, selling starts at slot %d (%02d:%02d)",
            cfg.soc_floor_target_pct, sell_from,
            (sell_from * 15) // 60, (sell_from * 15) % 60,
        )

    # Iterate to the true needed_kwh.  The plan-start SoC understates the
    # battery gap: during the sell window the battery misses surplus-solar
    # absorption and still covers base-load where solar < base.  Simulate
    # the SoC entering the cutover and re-scan T until the pair stabilises.
    needed_kwh = max(0.0, soc_max_kwh - current_soc_kwh)
    if needed_kwh < 0.01:
        return pv_slots

    T_cutover = effective_noon
    for _ in range(6):
        sim_soc = _forward_soc_sim(
            cfg, slots, solar_15min, current_soc_kwh, start_slot, T_cutover,
            selling_since=sell_from,
        )
        need = max(0.0, soc_max_kwh - sim_soc)
        if need < 0.01:
            T_cutover = start_slot
            break
        if remaining_solar[effective_noon] >= need / cfg.pv_sell_solar_margin:
            new_T = effective_noon  # sell everything up to noon
        else:
            # Post-noon solar not enough — scan backward from noon to find the
            # latest T from which cumulative solar covers the true need.
            new_T = start_slot  # fallback: no selling
            for T in range(effective_noon, start_slot - 1, -1):
                if remaining_solar[T] >= need / cfg.pv_sell_solar_margin:
                    new_T = T
                    break
        prev_need = needed_kwh
        needed_kwh = need
        if new_T == T_cutover or abs(need - prev_need) < 0.1:
            break
        T_cutover = new_T

    # No pre-cutover window to sell (e.g. already past noon).
    if T_cutover <= start_slot:
        return pv_slots

    # Final safety: never sell unless the solar after the cutover really
    # covers the (re-simulated) true need — guards forecast-error margin.
    final_sim = _forward_soc_sim(
        cfg, slots, solar_15min, current_soc_kwh, start_slot, T_cutover,
        selling_since=sell_from,
    )
    final_need = max(0.0, soc_max_kwh - final_sim)
    if remaining_solar[T_cutover] < final_need * cfg.pv_sell_solar_margin:
        _LOGGER.info(
            "PV sell strategy: %d sell slots would starve the battery "
            "(need %.2f kWh, only %.2f kWh after cutover) — selling skipped",
            T_cutover - sell_from, final_need, remaining_solar[T_cutover],
        )
        return pv_slots
    needed_kwh = final_need

    # Mark all solar slots in [sell_from, T_cutover) as sell (if profitable).
    # Economic gate: a stored solar kWh displaces the BEST alternative use of
    # that energy — either a future grid BUY (a planned discharge slot) or, on
    # high-solar days when the battery fills from free solar, a future solar
    # EXPORT (the post-cutover solar the battery would otherwise absorb).
    #   - With discharge slots: stored value = min(discharge buy) × round-trip.
    #   - Without discharge:    stored value = min(sell price) over the
    #     post-cutover solar window (the cheapest export we'd displace).
    # Export only when the slot's sell price clears that stored value (AND the
    # config floor).  The old same-slot sell > buy check is dropped: buy always
    # includes VAT + transfer fees, so it can never open on a normal tariff and
    # left the PV-sell strategy dead precisely on the sunny days it targets.
    # pv_sell_min_price_spread remains the absolute floor; pv_sell_margin
    # scales the threshold (e.g. 1.05 requires the export price to clear the
    # stored value by 5%).
    # Note: selling PV directly to grid incurs zero battery wear, so no
    # wear-cost term is applied here (only the round-trip discount above).
    discharge_slots = [sp.index for sp in slots if sp.action == "discharge"]
    if discharge_slots:
        sell_threshold = (
            min(
                (buy_prices[f] for f in discharge_slots if f < len(buy_prices)),
                default=0.0,
            )
            * cfg.round_trip_factor
            * cfg.pv_sell_margin
        )
    else:
        # No grid buy to displace: stored solar only offsets later solar
        # export.  Reference the cheapest remaining sell price in the
        # post-cutover window — selling now beats storing when this slot's
        # sell price exceeds that (× margin), capturing the morning-vs-midday
        # spread instead of never selling.
        later_sell = [
            sell_prices[t]
            for t in range(T_cutover, n)
            if t < len(sell_prices) and solar_15min[t] >= _MIN_SOLAR_KW
        ]
        sell_threshold = min(later_sell) * cfg.pv_sell_margin if later_sell else None
    for s in range(sell_from, T_cutover):
        sp = slot_map.get(s)
        if solar_15min[s] < _MIN_SOLAR_KW:
            continue
        if sp is not None and sp.action in ("charge", "charge_floor"):
            continue
        if sell_prices[s] <= cfg.pv_sell_min_price_spread:
            continue
        if sell_threshold is not None:
            above_threshold = sell_prices[s] > sell_threshold
        else:
            above_threshold = sell_prices[s] > buy_prices[s]
        if above_threshold:
            pv_slots[s] = False

    cutover_h = (T_cutover * 15) // 60
    cutover_m = (T_cutover * 15) % 60
    n_sell = pv_slots.count(False)
    if n_sell:
        _LOGGER.info(
            "PV sell strategy: %d sell slots before %02d:%02d, "
            "battery needs %.2f kWh from solar (%.2f kWh available after cutover)",
            n_sell, cutover_h, cutover_m, needed_kwh, remaining_solar[T_cutover],
        )
    else:
        _LOGGER.debug(
            "PV sell strategy: no sell slots found "
            "(start=%d, T_cutover=%d, needed=%.2f kWh, remaining@noon=%.2f kWh)",
            start_slot, T_cutover, needed_kwh, remaining_solar[min(NOON_SLOT, n)],
        )
    return pv_slots


def _plan_pv_sell_days(
    cfg: BatteryConfig,
    slots: list[SlotPlan],
    solar_15min: list[float],
    buy_prices: list[float],
    sell_prices: list[float],
    start_slot: int,
    initial_soc_kwh: float,
) -> list[bool]:
    """Run _plan_pv_sell_slots() once per day of the horizon.

    The strategy is a per-day one (selling stops by noon, and the same day's
    solar has to refill the battery), so a two-day horizon is planned as two
    days. Each later day starts from the SoC the day before ends at.
    """
    pv_flags: list[bool] = []
    soc_kwh = initial_soc_kwh
    for offset in range(0, len(slots), SLOTS_PER_DAY):
        end = offset + SLOTS_PER_DAY
        day = [replace(sp, index=sp.index - offset) for sp in slots[offset:end]]
        solar = solar_15min[offset:end]
        day_flags = _plan_pv_sell_slots(
            cfg, day, solar, buy_prices[offset:end], sell_prices[offset:end],
            start_slot=max(start_slot - offset, 0),
            initial_soc_kwh=soc_kwh,
            total_slots=len(day),
        )
        pv_flags += day_flags
        _correct_soc_for_pv_sells(day, day_flags, solar, cfg)
        soc_kwh = day[-1].soc_after * cfg.capacity_kwh / 100.0
    return pv_flags


def _correct_soc_for_pv_sells(
    slots: list[SlotPlan],
    pv_slots: list[bool],
    solar_15min: list[float],
    cfg: BatteryConfig,
) -> None:
    """Recompute soc_after for slots affected by PV sell decisions.

    The optimizer builds soc_after assuming all solar charges the battery.
    When _plan_pv_sell_slots() marks a slot as pv_sell=True (PV off), that
    slot's solar energy goes to the grid instead.  The SoC trajectory must
    be corrected forward from the first sell slot so the dashboard chart
    doesn't show phantom battery charging during sell windows.

    Mutates SlotPlan.soc_after in-place.
    """
    soc_max_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0
    soc_min_kwh = cfg.capacity_kwh * cfg.soc_min / 100.0
    floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
    cap = cfg.capacity_kwh

    # Find the first sell slot — no work needed before it.
    sell_indices = [sp.index for sp in slots if not pv_slots[sp.index]]
    if not sell_indices:
        return
    first_sell = min(sell_indices)

    # Build a mutable SoC map from the existing (pre-correction) values.
    # We'll do a forward pass from the slot before the first sell slot.
    slot_list = sorted(slots, key=lambda sp: sp.index)
    soc_map: dict[int, float] = {sp.index: sp.soc_after * cap / 100.0 for sp in slot_list}

    # Find the SoC entering the first sell slot (= soc_after of the previous slot).
    prev_idx = first_sell - 1
    if prev_idx in soc_map:
        soc = soc_map[prev_idx]
    else:
        # first_sell is the very first slot — use the raw value before correction
        # (soc_after already correct since no prior adjustments).
        # Recover the entering SoC by reversing the original slot's contribution.
        first_sp = next(sp for sp in slot_list if sp.index == first_sell)
        surplus_kw = min(max(0.0, solar_15min[first_sell] - cfg.base_load_kw), cfg.max_charge_kw)
        surplus_kwh = surplus_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
        soc = first_sp.soc_after * cap / 100.0 - surplus_kwh  # approximate entering SoC

    # Forward pass: recompute soc_after for every slot from first_sell onward.
    slot_map: dict[int, SlotPlan] = {sp.index: sp for sp in slot_list}
    for sp in slot_list:
        s = sp.index
        if s < first_sell:
            soc = sp.soc_after * cap / 100.0
            continue

        selling = not pv_slots[s]
        solar_kw = solar_15min[s] if s < len(solar_15min) else 0.0

        if sp.action == "charge":
            # Grid charge: solar contribution doesn't change (charge slot not overridden).
            # Re-apply the grid charge + any solar.
            grid_charge_kwh = cfg.max_charge_per_slot_kwh * cfg.charge_efficiency
            soc = min(soc + grid_charge_kwh - cfg.idle_drain_per_slot_kwh, soc_max_kwh)
        elif sp.action == "charge_floor":
            # Keep-alive charge: only fills up to the floor target.
            add_kwh = min(
                cfg.max_charge_per_slot_kwh * cfg.charge_efficiency,
                max(0.0, floor_target_kwh - soc),
            )
            soc = min(soc + add_kwh - cfg.idle_drain_per_slot_kwh, soc_max_kwh)
        elif sp.action == "discharge":
            net_load = cfg.base_load_kw - solar_kw
            if net_load > 0:
                load_kwh = min(net_load, cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            else:
                # Solar surplus during discharge: if selling, no solar to battery.
                load_kwh = 0.0
                if not selling:
                    surplus_kwh = min(-net_load, cfg.max_charge_kw) * SLOT_DURATION_HOURS * cfg.charge_efficiency
                    # The idle drain is subtracted once, below, for the whole slot.
                    soc = min(soc + surplus_kwh, soc_max_kwh + cfg.idle_drain_per_slot_kwh)
            # Battery internal draw = delivered kWh / η_d, capped at the floor
            # marker (the discharge byte stops at soc_min).
            battery_draw = min(
                load_kwh / cfg.discharge_efficiency,
                max(0.0, soc - soc_min_kwh),
            )
            soc = max(soc - battery_draw - cfg.idle_drain_per_slot_kwh, 0.0)
        else:
            # idle / none
            if not selling and solar_kw > cfg.base_load_kw:
                # Only the surplus after the house load reaches the battery.
                surplus_kw = min(solar_kw - cfg.base_load_kw, cfg.max_charge_kw)
                surplus_kwh = surplus_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
                net_kwh = surplus_kwh - cfg.idle_drain_per_slot_kwh
                soc = max(min(soc + net_kwh, soc_max_kwh), 0.0)
            else:
                soc = max(soc - cfg.idle_drain_per_slot_kwh, 0.0)

        # Patch the SlotPlan in-place.
        sp.soc_after = round(soc / cap * 100.0, 1)


def _correct_soc_for_forced_sell(
    slots: list[SlotPlan],
    sell_plan: dict[int, tuple[float, str]],
    cfg: BatteryConfig,
) -> None:
    """Recompute soc_after for slots affected by a forced (manual) sell.

    The optimizer builds soc_after from the plan's charge / discharge /
    idle actions.  A forced sell withdraws battery energy that NO slot action
    accounts for, so from the first sell slot onward the trajectory is that
    much too high — the energy left the battery but the plan still reads as
    though it is there.  ``coordinator.py`` (~829) and ``sensor.py``
    (~203/782/812) read ``soc_after``, so the gap reaches the dashboard and
    every downstream consumer.

    Same shape and same reason as ``_correct_soc_for_pv_sells``, which rewrites
    the trajectory forward when a sell decision diverts solar away from the
    battery; forced sell is applied at the same late stage and needs the same
    treatment.  The correction is a cumulative shift by the energy withdrawn
    rather than a re-simulation: the plan's per-slot actions are already fixed
    and already handed to the device, so only the missing withdrawal has to be
    accounted for.

    Mutates SlotPlan.soc_after in-place.
    """
    if not sell_plan:
        return
    cap = cfg.capacity_kwh
    first_sell = min(sell_plan)
    withdrawn_kwh = 0.0
    for sp in sorted(slots, key=lambda s: s.index):
        if sp.index < first_sell:
            continue
        withdrawn_kwh += sell_plan.get(sp.index, (0.0, ""))[0]
        soc = sp.soc_after * cap / 100.0 - withdrawn_kwh
        # A withdrawal only lowers the trajectory, so soc_max cannot be
        # exceeded; the floor clamp is a guard, not an expected outcome — the
        # sell budget already stops above soc_min + the reserve.
        sp.soc_after = max(soc, 0.0) / cap * 100.0


def _plan_forced_sell_slots(
    cfg: BatteryConfig,
    buy_prices: list[float],
    sell_prices: list[float],
    result_slots: list[SlotPlan],
    start_slot: int,
    round_trip_factor: float,
    *,
    total_slots: int = SLOTS_PER_DAY,
) -> dict[int, tuple[float, str]]:
    """Plan forced (manual) sell slots: battery-only arbitrage.

    Returns {slot: (kwh, "battery")}.

    Logic (see superpowers/plans/2026-09-14-manual-sell-arbitrage.md):
    - Sell window opens at the first slot that passes a tier gate; once open,
      a slot that fails a gate or sells below the price floor BREAKS the
      window (no later re-entry), because the battery cannot recharge in day.
    - Case-A greedily discharged slots (plan action already "discharge")
      sell only the per-slot headroom the plan does not already use: kWh the
      discharge covers (house load), subtracted from the per-slot cap, is
      not sellable.  A full-rate drain (remainder < 0.05) keeps the legacy
      behavior — skipped, or terminates the window when open (sitting right
      after the sell block, re-buy at the spike price would be a loss).
      Solar-surplus discharge slots (net load <= 0) also keep legacy
      behavior: the battery absorbs excess solar, no sell headroom.
    - No sale at the final slot (s+1 >= total_slots): no recharge remains.
    - Battery tier: per-slot ceiling is the configured discharge power over
      the slot duration (``max_discharge_per_slot_kwh``), capped by the
      energy actually in the battery AT that slot and by the daily budget;
      sells only while the round-trip exceeds the cheapest forward buy minus
      wear (``forced_sell_min_profit``).

    The budget is read per slot from ``result_slots[s].soc_after`` rather than
    from one start-of-window SoC figure: between ``start_slot`` and the sell
    slot the plan may have charged or discharged, and a single start-of-window
    number is wrong in both directions — it under-sells a battery that topped
    up on the way, and it over-sells a battery that drained, draining past the
    floor.  The window's own earlier withdrawals are subtracted from that
    per-slot reading so slot N cannot re-spend what slot N-1 already took.
    """
    if not cfg.forced_sell_enabled:
        return {}
    budget_kwh = (
        cfg.forced_sell_max_kwh_pd
        if cfg.forced_sell_max_kwh_pd > 0.0
        else math.inf
    )
    min_profit = cfg.forced_sell_min_profit
    min_price = cfg.forced_sell_min_price
    wear = cfg.wear_cost_per_kwh
    capacity = cfg.capacity_kwh
    soc_min_kwh = capacity * cfg.soc_min / 100.0
    withdrawn_kwh = 0.0
    total_battery = 0.0
    # Max sell per 15-min slot = the configured discharge power over the slot
    # duration.  Emaldo's manual-selling mode discharges at the inverter's full
    # power unless a grid power limit is set, so ``max_discharge_kw`` is that
    # same power value.  Same power basis as the Case-A headroom below, which
    # also reads ``cfg.max_discharge_kw``; keeping one basis stops the sell
    # target being staged above what the inverter can move in the slot.
    #
    # Documented assumption: Emaldo's grid power limit is NOT set, so full
    # ``max_discharge_kw`` really is available in every slot.  If a grid power
    # limit is ever configured in Emaldo, the achievable per-slot energy is
    # lower than the figure derived here and the sell/charge sizing must be
    # clamped to that limit.
    per_slot_kwh = cfg.max_discharge_per_slot_kwh
    sell_plan: dict[int, tuple[float, str]] = {}
    window_open = False

    for s in range(start_slot, total_slots):
        sell = sell_prices[s]
        if sell < min_price:
            if window_open:
                break
            continue
        # Case-A: plan already greedily discharges this slot.  Sell only the
        # per-slot headroom the plan does not use: the plan's own discharge
        # already covers the house load (peak spike slots), so don't double
        # fill the same inverter slot — cap the sell at the remainder.
        # A full-rate drain leaves nothing to sell and terminates the window
        # (discharge right after the sell block = re-buy at the spike price).
        slot_cap = per_slot_kwh
        if result_slots[s].action == "discharge":
            net_load_kw = result_slots[s].load_kw - result_slots[s].solar_kw
            if net_load_kw <= 0:
                # Solar-surplus discharge slot: battery busy absorbing solar.
                # Greedy drain already fills the slot; nothing sellable.
                if window_open:
                    break
                continue
            slot_discharge_kwh = (
                min(net_load_kw, cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            )
            slot_cap = max(0.0, per_slot_kwh - slot_discharge_kwh)
            if slot_cap < 0.05:
                if window_open:
                    break
                continue
        if s + 1 >= total_slots:
            # Final slot: no recharge opportunity remains.
            continue

        cheapest = min(
            (c for c in range(s + 1, total_slots)),
            key=lambda c: buy_prices[c],
        )
        c_ref = buy_prices[cheapest]

        # Battery tier: round-trip must beat the reference forward buy.
        # Exact form: a charge-then-discharge cycle turns 1 kWh bought at c_ref
        # into round_trip_factor kWh sold at sell, minus wear_cost_per_kwh of
        # throughput.  Profit = sell * round_trip_factor - wear - c_ref, so the
        # cycle pays when sell * round_trip_factor > c_ref + wear.
        # The previous (sell - wear) * round_trip_factor - c_ref scaled wear by
        # round_trip_factor (0.81) and so under-penalised it by ~19%, nominating
        # cycles that lose money on wear.  See
        # superpowers/sdd/e1-rolling-aggregates-design.md.
        if sell * round_trip_factor - wear - c_ref < min_profit:
            if window_open:
                break
            continue
        # Energy still sellable HERE: what the plan's own trajectory holds in
        # this slot, less what the window has already withdrawn, less the floor
        # and the reserve on top of it.  Reading soc_after for the slot being
        # sold — not the SoC at the start of the window — is what keeps the
        # staged energy inside the battery at the moment it is staged.
        available_kwh = max(
            0.0,
            result_slots[s].soc_after * capacity / 100.0
            - withdrawn_kwh
            - soc_min_kwh
            - _FORCED_SELL_RESERVE_KWH,
        )
        if available_kwh <= 0.05:
            # Not terminal while the window is still closed.  The
            # budget this replaced was monotonically decreasing, so
            # exhaustion really did end the window; `available_kwh`
            # is not — it rises while the plan charges later in
            # the day — so "nothing here" means "not yet", and
            # breaking threw away every later slot the battery could
            # have backed.  Once the window IS open, running the pack
            # dry does end it, so the sale cannot resume after a hole.
            if window_open:
                break
            continue
        step = min(slot_cap, available_kwh, budget_kwh - total_battery)
        if step <= 0.05:
            break
        window_open = True
        sell_plan[s] = (step, "battery")
        total_battery += step
        withdrawn_kwh += step

    return sell_plan


# The gate keeps a window only when selling is STRICTLY the cheaper side
# (`cost_selling < cost_keeping`).  No tolerance is applied, and none is
# needed: ``_forced_sell_tail_cost`` is a step function of the starting SoC
# (a 0.25 pp change moves the tail cost by ~1.65-1.72 SEK), so the two sides
# never land within floating-point noise of each other unless they are
# genuinely equal -- and equal means keep, which the strict comparison refuses.
# A tolerance here would only claim a precision the arithmetic does not have.


def _forced_sell_tail_cost(
    cfg: BatteryConfig,
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    start_slot: int,
    start_soc_pct: float,
    *,
    enable_pv_strategy: bool,
    emaldo_modes: list[int] | None,
    case_a_floor: float | None,
    solar_regime_engaged: bool,
    future_min_buy: float | None,
    future_grid_charge_needed: float | None,
    solar_confidence_ratio: float | None,
    total_slots: int,
) -> float:
    """Cost of re-planning the tail of the day from one starting SoC.

    The tail gate prices the alternative to a forced sale by actually re-planning
    what follows it.  A sale changes exactly one thing about the remainder of the
    day: ``start_soc_pct`` worth of stored energy is gone.  Prices, load, solar,
    fees and every planner option are handed through unchanged, so the only
    difference between two calls is the energy on hand -- which is exactly the
    quantity the closed-form ``c_ref`` gate could not see.  Re-planning from the
    reduced SoC therefore charges the buy-back at the day's real prices,
    including an intervening expensive load period the reference buy skipped
    (issue #23 comment 6061738993: a 15:45 sale at 1.45 SEK/kWh followed by a
    17:00-21:00 buy at 2.4-2.7 SEK/kWh).

    Returns ``baseline_cost - total_profit``, which is the ``actual_cost`` the
    main run accumulates, so the two sides of the gate are like-for-like:
    ``baseline_cost`` is the no-battery grid cost for identical inputs and is
    identical in both calls, and ``total_profit`` is ``baseline_cost -
    actual_cost``.

    ``enable_forced_sell=False`` and ``_probe=True`` are what stop the
    recursion -- a probe never re-plans and never plans a sale of its own, so
    the nesting depth is bounded by the one call this adds to the top-level
    ``optimize()`` frame.  ``enable_night_drain=False`` matches ``_probe_result``:
    the tail starts after the sell window, so a night-drain plan would only
    distort the comparison, and both sides of the comparison get the same
    treatment.
    """
    cf = optimize(
        buy_prices,
        sell_prices,
        solar_15min,
        cfg,
        start_slot=start_slot,
        initial_soc_pct=start_soc_pct,
        enable_pv_strategy=enable_pv_strategy,
        emaldo_modes=emaldo_modes,
        enable_night_drain=False,
        _probe=True,
        case_a_floor=case_a_floor,
        solar_regime_engaged=solar_regime_engaged,
        future_min_buy=future_min_buy,
        future_grid_charge_needed=future_grid_charge_needed,
        solar_confidence_ratio=solar_confidence_ratio,
        total_slots=total_slots,
        enable_forced_sell=False,
    )
    return cf.baseline_cost - cf.total_profit


def _gate_forced_sell_plan(
    cfg: BatteryConfig,
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    result_slots: list[SlotPlan],
    sell_plan: dict[int, tuple[float, str]],
    *,
    enable_pv_strategy: bool,
    emaldo_modes: list[int] | None,
    case_a_floor: float | None,
    solar_regime_engaged: bool,
    future_min_buy: float | None,
    future_grid_charge_needed: float | None,
    solar_confidence_ratio: float | None,
    total_slots: int,
) -> tuple[dict[int, tuple[float, str]], float]:
    """Accept or reject a candidate forced-sell window as a whole.

    ``_plan_forced_sell_slots`` only NOMINATES a window now.  It prices each
    candidate slot against ``c_ref``, the cheapest buy over the whole remaining
    day, which cannot see a dearer load period intervening before that cheap
    buy -- so it approved a 15:45 sale at 1.45 SEK/kWh whose energy the
    17:00-21:00 block then paid 2.55 SEK/kWh to replace.

    This is the decision.  Two re-plans of the tail, from the SoC the window
    leaves behind and from the SoC it would have left had it not fired:

        cost_selling = tail(post-sale SoC) - sale revenue
        cost_keeping = tail(pre-sale SoC)

    Identical horizon, identical options, identical prices -- the only
    difference is the energy.  The window is kept when selling is strictly the
    cheaper side.  Evaluated ONCE per plan, not per candidate slot: the gate
    accepts or rejects the whole window, so it costs two planner runs per
    ``optimize()``, not two per sell slot.

    Returns ``(sell_plan, margin)``: the (possibly empty) window, and
    ``cost_keeping - cost_selling`` -- the sale's net benefit in the gate's own
    units.  Positive means the gate kept it; the published ``sell_profit`` is
    this number, so the sensor cannot disagree with the decision (B4).

    ``_plan_forced_sell_slots`` never nominates a sale at the final slot (no
    recharge remains), so ``tail_start`` is always inside the horizon and the
    tail re-plan always has a slot to start from.  The branch that used to
    return the window ungated when it was not was dead code; it is gone.
    """
    if not sell_plan:
        return sell_plan, 0.0
    tail_start = max(sell_plan) + 1

    withdrawn_kwh = sum(kwh for kwh, _tier in sell_plan.values())
    revenue = sum(
        sell_prices[s] * kwh for s, (kwh, _tier) in sell_plan.items()
    )
    pct_per_kwh = 100.0 / cfg.capacity_kwh
    # ``result_slots`` still carries the PRE-correction trajectory here --
    # ``_correct_soc_for_forced_sell`` runs after this gate -- so this reading is
    # the SoC the battery holds as the tail begins if it had kept the energy.
    # ``p - 1``, not ``p``: ``optimize(start_slot=p, initial_soc_pct=X)`` plans
    # slot p itself from X, so X has to be the energy entering slot p, which is
    # what the previous slot left behind.  Reading ``soc_after[p]`` would charge
    # the sale for the parent's own action at slot p as well.
    keep_pct = result_slots[tail_start - 1].soc_after
    sell_pct = keep_pct - withdrawn_kwh * pct_per_kwh

    passthrough = {
        "enable_pv_strategy": enable_pv_strategy,
        "emaldo_modes": emaldo_modes,
        "case_a_floor": case_a_floor,
        "solar_regime_engaged": solar_regime_engaged,
        "future_min_buy": future_min_buy,
        "future_grid_charge_needed": future_grid_charge_needed,
        "solar_confidence_ratio": solar_confidence_ratio,
        "total_slots": total_slots,
    }
    cost_keeping = _forced_sell_tail_cost(
        cfg, buy_prices, sell_prices, solar_15min, tail_start, keep_pct,
        **passthrough,
    )
    # B3: the withdrawal discharges the battery to sell it, and that cycle
    # costs wear just like any other discharge.  Both tail re-plans book wear
    # on THEIR discharges, but the forced sell itself sits outside both tails,
    # so its wear was unbooked -- 0.5 SEK/kWh = 1.30 SEK on the 2.6 kWh
    # fixture window.  Charging it to the selling side (a cost of selling, so
    # it goes on the cost side) can only make the gate stricter, which is the
    # safe direction: a sale that cannot cover its own wear is refused.
    cost_selling = (
        _forced_sell_tail_cost(
            cfg, buy_prices, sell_prices, solar_15min, tail_start, sell_pct,
            **passthrough,
        )
        - revenue
        + cfg.wear_cost_per_kwh * withdrawn_kwh
    )

    if cost_selling >= cost_keeping:
        _LOGGER.info(
            "Forced sell refused: tail costs %.4f with the sale vs %.4f "
            "keeping it (slots=%s, battery=%.1f kWh)",
            cost_selling, cost_keeping, sorted(sell_plan), withdrawn_kwh,
        )
        return {}, cost_keeping - cost_selling
    _LOGGER.info(
        "Forced sell confirmed: tail costs %.4f with the sale vs %.4f "
        "keeping it (slots=%s, battery=%.1f kWh)",
        cost_selling, cost_keeping, sorted(sell_plan), withdrawn_kwh,
    )
    return sell_plan, cost_keeping - cost_selling


def _plan_forced_sell_charge(
    cfg: BatteryConfig,
    buy_prices: list[float],
    sell_prices: list[float],
    sell_plan: dict[int, tuple[float, str]],
    start_slot: int,
    start_soc_kwh: float,
    round_trip_factor: float,
) -> dict[int, float]:
    """Plan a cheap pre-window grid-buy charge for forced battery sells.

    Returns {slot: kwh} (at most one slot: the cheapest buy before the
    sell window). Only battery-tier sells justify a charge — PV surplus
    exports at zero battery cost. The round-trip gate mirrors the sell
    planner: buying at the chosen slot must net >= forced_sell_min_profit
    after wear, using the battery tier's peak sell price as reference.
    """
    if not cfg.forced_sell_enabled or not sell_plan:
        return {}
    battery_kwh = sum(
        kwh for kwh, tier in sell_plan.values() if tier == "battery"
    )
    if battery_kwh <= 0.05:
        return {}
    window_start = min(sell_plan)
    if start_slot >= window_start:
        return {}
    headroom_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0 - start_soc_kwh
    if headroom_kwh <= 0.05:
        return {}
    budget_kwh = (
        cfg.forced_sell_max_kwh_pd
        if cfg.forced_sell_max_kwh_pd > 0.0
        else math.inf
    )
    required_kwh = min(battery_kwh, headroom_kwh, budget_kwh)
    if required_kwh <= 0.05:
        return {}
    c_star = min(
        (c for c in range(start_slot, window_start)),
        key=lambda c: buy_prices[c],
    )
    peak_sell = max(
        sell_prices[s]
        for s, (kwh, tier) in sell_plan.items()
        if tier == "battery"
    )
    if cfg.forced_sell_min_profit is not None:
        profit = (
            (peak_sell - cfg.wear_cost_per_kwh) * round_trip_factor
            - buy_prices[c_star]
        )
        if profit < cfg.forced_sell_min_profit:
            return {}
    # Grid charge, so the step is sized from the configured charge power over
    # the slot duration (same no-grid-power-limit assumption as the sell cap).
    step_kwh = min(cfg.max_charge_per_slot_kwh, required_kwh)
    if step_kwh <= 0.05:
        return {}
    return {c_star: step_kwh}


def _forward_soc_sim(
    cfg: BatteryConfig,
    slots: list[SlotPlan],
    solar_15min: list[float],
    soc_start_kwh: float,
    start_slot: int,
    end_slot: int,
    selling_since: int,
) -> float:
    """Simulate SoC (kWh) through [start_slot, end_slot) under the PV-sell plan.

    Selling is active from selling_since onward: solar goes to grid, the
    battery neither charges from surplus nor absorbs it.  Plan actions are
    fixed (independent of the sell window), so the result is deterministic.
    Energy accounting mirrors _correct_soc_for_pv_sells.
    """
    cap = cfg.capacity_kwh
    soc_max_kwh = cap * cfg.soc_max / 100.0
    soc_min_kwh = cap * cfg.soc_min / 100.0
    floor_target_kwh = cap * cfg.soc_floor_target_pct / 100.0
    slot_map = {sp.index: sp for sp in slots}
    soc = soc_start_kwh
    for s in range(start_slot, end_slot):
        sp = slot_map.get(s)
        selling = s >= selling_since
        solar_kw = solar_15min[s] if s < len(solar_15min) else 0.0
        if sp is None:
            soc = max(soc - cfg.idle_drain_per_slot_kwh, 0.0)
            continue
        if sp.action == "charge":
            grid_charge_kwh = cfg.max_charge_per_slot_kwh * cfg.charge_efficiency
            soc = min(soc + grid_charge_kwh - cfg.idle_drain_per_slot_kwh, soc_max_kwh)
        elif sp.action == "charge_floor":
            add_kwh = min(
                cfg.max_charge_per_slot_kwh * cfg.charge_efficiency,
                max(0.0, floor_target_kwh - soc),
            )
            soc = min(soc + add_kwh - cfg.idle_drain_per_slot_kwh, soc_max_kwh)
        elif sp.action == "discharge":
            net_load = cfg.base_load_kw - solar_kw
            if net_load > 0:
                load_kwh = min(net_load, cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            else:
                # Solar surplus during discharge: battery firmware absorbs it
                # unless selling (safety-net semantics, see _correct_soc_for_pv_sells).
                load_kwh = 0.0
                if not selling:
                    surplus_kwh = min(-net_load, cfg.max_charge_kw) * SLOT_DURATION_HOURS * cfg.charge_efficiency
                    # The idle drain is subtracted once, below, for the whole slot.
                    soc = min(soc + surplus_kwh, soc_max_kwh + cfg.idle_drain_per_slot_kwh)
            battery_draw = min(
                load_kwh / cfg.discharge_efficiency,
                max(0.0, soc - soc_min_kwh),
            )
            soc = max(soc - battery_draw - cfg.idle_drain_per_slot_kwh, 0.0)
        else:
            # idle / none
            if not selling and solar_kw > cfg.base_load_kw:
                # Only the surplus after the house load reaches the battery.
                surplus_kw = min(solar_kw - cfg.base_load_kw, cfg.max_charge_kw)
                surplus_kwh = surplus_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
                net_kwh = surplus_kwh - cfg.idle_drain_per_slot_kwh
                soc = max(min(soc + net_kwh, soc_max_kwh), 0.0)
            else:
                soc = max(soc - cfg.idle_drain_per_slot_kwh, 0.0)
    return soc


# ---------------------------------------------------------------------------
# Plateau-aware overnight drain (probe machinery)
#
# COMBINED-mode day: the single discharge pool covers evening -> morning ->
# night LAST, so the night slots (cheapest avoided buys) starve.  The day's
# profit is FLAT over a range of starting SoCs (the plateau) — the excess
# stored energy above the plateau edge is dead.  Probes measure the day
# profit as a function of the starting SoC; the edge is where it drops.
# The overnight drain discharges the dead excess (down to the edge) during
# the pre-solar night window, displacing grid buys.
# ---------------------------------------------------------------------------

_EDGE_EPSILON_EUR = 0.005   # plateau match tolerance (€) — profit noise floor
_EDGE_MARGIN_PP = 5.0       # edge never below floor target + margin (pp)
_NIGHT_DRAIN_MIN_PP = 1.0   # minimum excess to trigger a night drain (pp)

# Night-reserve bias — COMBINED-mode tuning constant.
#
# The combined discharge pool is consumed buy-desc across ALL profitable
# slots, so the cheapest pre-solar night slots starve while the battery
# parks above the plateau edge and exports surplus solar in the afternoon.
# The reservation (see discharge allocation below) sets aside a share of the
# initial stored energy for pre-solar night slots, scaled by how much of the
# usable band solar refills (refill_fraction / 0.95).
#
# Tuning: 0.0 = disabled (legacy combined behavior); 1.0 = full reservation
# (all initial energy to the night pool).  Higher drains deeper overnight:
# more cheap-night savings, lower daytime min SoC, forced afternoon export
# postponed or eliminated.  Live partial-solar day (refill 0.8175):
#   0.0 -> baseline (6 night slots, min 52.4 %, export at 17:00)
#   0.6 -> +0.46 EUR/day, 20 night slots, min 27.7 %, no forced export  <- default
#   0.8 -> +0.61 EUR/day, 24 night slots, min 20.7 % (0.7 pp above floor)
#   0.889+ -> plateau (+0.61 EUR/day, min ~21 %) — no further gain.
_NIGHT_RESERVE_BIAS = 0.6


def _probe_result(
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    start_slot: int,
    initial_soc_pct: float,
    enable_pv_strategy: bool,
    emaldo_modes: list[int] | None,
    case_a_floor: float,
    total_slots: int = SLOTS_PER_DAY,
) -> OptimizationResult:
    """One full optimize() run with the night drain disabled (a "probe").

    _probe=True prevents recursion — probes never re-probe (depth <= 2).
    ``case_a_floor`` is the main run's Case A discharge floor — the probe must
    measure the same profit curve the real plan will use.
    """
    return optimize(
        buy_prices, sell_prices, solar_15min, cfg,
        start_slot=start_slot, initial_soc_pct=initial_soc_pct,
        enable_pv_strategy=enable_pv_strategy, emaldo_modes=emaldo_modes,
        enable_night_drain=False, _probe=True, case_a_floor=case_a_floor,
        total_slots=total_slots,
    )


def _find_plateau_edge(
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    start_slot: int,
    current_soc_pct: float,
    p0_profit: float,
    enable_pv_strategy: bool,
    emaldo_modes: list[int] | None,
    case_a_floor: float,
    total_slots: int = SLOTS_PER_DAY,
) -> float:
    """Lowest start SoC whose day profit still matches P0 (within eps).

    Profit is flat on the plateau (dead stored energy) and drops below the
    edge.  Binary search over [lb, current] where lb = floor target + margin,
    so the returned edge never risks the drain-to-floor regression.  Returns
    the plateau edge in percent points (resolution ~ 1 pp).
    """
    lb_pct = min(
        current_soc_pct,
        cfg.soc_floor_target_pct + cfg.soc_recovery_buffer_pct + _EDGE_MARGIN_PP,
    )
    hi_pct = current_soc_pct
    while hi_pct - lb_pct > 1.0:
        mid_pct = (lb_pct + hi_pct) / 2.0
        profit = _probe_result(
            buy_prices, sell_prices, solar_15min, cfg,
            start_slot, mid_pct, enable_pv_strategy, emaldo_modes,
            case_a_floor, total_slots,
        ).total_profit
        if profit >= p0_profit - _EDGE_EPSILON_EUR:
            hi_pct = mid_pct
        else:
            lb_pct = mid_pct
    return hi_pct


def _build_night_drain_plan(
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    start_slot: int,
    first_solar_slot: int,
    edge_pct: float,
    excess_kwh: float,
    enable_pv_strategy: bool,
    emaldo_modes: list[int] | None,
    case_a_floor: float,
    total_slots: int = SLOTS_PER_DAY,
) -> dict[int, str] | None:
    """Merged plan = edge-optimal day plan + overnight discharge of excess.

    Night window is [start_slot, first_solar_slot): slots the edge plan does
    not discharge, where load is grid-covered (net_load > 0) and the avoided
    buy beats the wear cost.  Slots sorted buy-desc — the most expensive
    night grid buys are displaced first.  Returns None when no night slot can
    absorb any excess (caller falls back to the plain plan).
    """
    net_loads = [
        cfg.base_load_kw - (solar_15min[s] if s < len(solar_15min) else 0.0)
        for s in range(total_slots)
    ]
    edge_result = _probe_result(
        buy_prices, sell_prices, solar_15min, cfg,
        start_slot, edge_pct, enable_pv_strategy, emaldo_modes,
        case_a_floor, total_slots,
    )
    plan: dict[int, str] = {
        sp.index: sp.action for sp in edge_result.slots if sp.action != "none"
    }
    wear_cost = cfg.wear_cost_per_kwh
    window = [
        s for s in range(start_slot, min(first_solar_slot, total_slots))
        if plan.get(s) in (None, "idle")
        and net_loads[s] > 0
        and buy_prices[s] > case_a_floor
    ]
    window.sort(key=lambda s: buy_prices[s], reverse=True)
    remaining = excess_kwh
    marked = 0
    for s in window:
        load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
        if load_kwh <= 0:
            continue
        battery_kwh = load_kwh / cfg.discharge_efficiency  # internal kWh
        if remaining < battery_kwh:
            break
        plan[s] = "discharge"
        remaining -= battery_kwh
        marked += 1
    if marked == 0:
        return None
    return plan


def optimize(
    buy_prices: list[float],
    sell_prices: list[float],
    solar_15min: list[float],
    cfg: BatteryConfig,
    *,
    start_slot: int = 0,
    initial_soc_pct: float | None = None,
    enable_pv_strategy: bool = False,
    emaldo_modes: list[int] | None = None,
    enable_night_drain: bool = True,
    _probe: bool = False,
    solar_regime_engaged: bool = False,
    future_min_buy: float | None = None,
    future_grid_charge_needed: float | None = None,
    solar_confidence_ratio: float | None = None,
    case_a_floor: float | None = None,
    total_slots: int = SLOTS_PER_DAY,
    enable_forced_sell: bool = True,
) -> OptimizationResult:
    """Run greedy optimization over a requested slot horizon.

    Strategy:
    1. For each slot, compute net_load = load - solar.
       Negative net_load means solar surplus (free charging).
    2. For non-solar slots, rank discharge by buy_price descending
       (avoid most expensive grid purchases via self-consumption).
    3. Discharge is profitable when buy_price > wear_cost.
    4. Round-trip trades when price spread covers losses + wear.
    5. Respect SoC constraints and round-trip efficiency.

    Args:
        buy_prices: Effective buy prices €/kWh.
        sell_prices: Effective sell prices €/kWh.
        solar_15min: Expected solar kW values.
        cfg: Battery and fee config.
        start_slot: First slot to plan; earlier slots get "none".
        initial_soc_pct: Current SoC %. None → use soc_min.
        total_slots: Horizon length; minimum is one 96-slot day.
        enable_forced_sell: Plan manual forced-sell slots. False runs the
            ordinary plan and returns no sell slots; used by the forced-sell
            tail re-plan so the comparison cannot recurse.

    Returns:
        OptimizationResult with total_slots SlotPlans.
    """
    if (
        not isinstance(total_slots, int)
        or isinstance(total_slots, bool)
        or total_slots < SLOTS_PER_DAY
    ):
        _LOGGER.warning(
            "total_slots must be a positive int >= %d; got %r; using %d",
            SLOTS_PER_DAY,
            total_slots,
            SLOTS_PER_DAY,
        )
        total_slots = SLOTS_PER_DAY
    n = total_slots
    soc_min_kwh = cfg.capacity_kwh * cfg.soc_min / 100.0
    soc_max_kwh = cfg.capacity_kwh * cfg.soc_max / 100.0
    night_drain_plan: dict[int, str] | None = None  # bound in the drain guard below

    if initial_soc_pct is not None:
        current_soc_kwh = cfg.capacity_kwh * initial_soc_pct / 100.0
    else:
        # Issue #16 hardening: the coordinator refuses to call with None, so
        # this only fires for direct API callers.  Plan quality is degraded
        # (zero discharge budget) — log it as an error, not a warning.
        _LOGGER.error(
            "initial_soc_pct is None — defaulting to soc_min (%.0f%%). "
            "Schedule will assume near-empty battery and DISCHARGE NOTHING!",
            cfg.soc_min,
        )
        current_soc_kwh = soc_min_kwh

    charge_target = _soc_to_charge_target(cfg.soc_max)

    # Step 1: Identify solar surplus slots and net load.
    # Include battery idle power (e.g. 100W) as constant drain.
    idle_drain = cfg.idle_drain_per_slot_kwh
    net_loads: list[float] = []
    for s in range(n):
        net = cfg.base_load_kw - solar_15min[s]
        net_loads.append(net)

    # Per-slot fee decomposition (F1 breakdown attributes).  Buy prices
    # decompose into (energy, transfer, tax, commission); sell prices into
    # (energy, tax=0, commission).  Precomputed once per run.
    buy_decomp = [_decompose_buy(p, cfg) for p in buy_prices]
    sell_decomp = [_decompose_sell(p, cfg) for p in sell_prices]

    # Step 2: For each plannable slot, compute the "spread" —
    # profit of buying at this slot's buy price and selling at the
    # best discharge slot's sell price, or vice versa.
    # We use a simpler approach: rank slots by price and greedily assign.

    # Minimum profitable spread for round-trip:
    # buy_saved > buy_charged / (η_c * η_d) + wear_cost
    min_spread_factor = 1.0 / cfg.round_trip_factor
    wear_cost = cfg.wear_cost_per_kwh  # Full round-trip cost per kWh

    # Candidate slots for charge/discharge (only future slots)
    candidates = list(range(start_slot, n))

    # Separate solar-surplus slots (free charging)
    solar_surplus_slots: list[int] = []
    grid_slots: list[int] = []
    for s in candidates:
        if net_loads[s] < 0:
            solar_surplus_slots.append(s)
        else:
            grid_slots.append(s)

    # Sort grid slots by buy price (cheapest first for charging)
    charge_candidates = sorted(grid_slots, key=lambda s: buy_prices[s])
    # Discharge candidates: ALL plannable slots, including solar surplus.
    # The Emaldo firmware prioritises solar charging even during discharge
    # mode — excess solar charges the battery automatically.  When load
    # exceeds solar, the battery discharges to cover the gap.  Including
    # solar surplus slots prevents missing high-price discharge windows
    # due to optimistic solar forecasts.
    # Sort by buy_price descending — avoid most expensive grid buys first.
    discharge_candidates = sorted(
        candidates, key=lambda s: buy_prices[s], reverse=True
    )

    # Forward idle-only SoC simulation — determines the peak SoC the battery
    # will reach by letting solar charge it without active discharge.
    # A second parallel simulation starts from soc_min instead of current_soc
    # to compute the two-cycle discharge budget.
    #
    # Two-cycle budget rationale:
    #   When the battery has stored energy AND solar will refill it, we can
    #   discharge in TWO cycles: (1) drain pre-solar overnight from current_soc
    #   down to soc_min, (2) solar recharges with extra headroom because it
    #   starts from soc_min instead of current_soc, (3) drain again post-solar.
    #   Example: current_soc=60%, soc_min=20%, solar fills to 100%.
    #   Single-cycle budget: 100-20 = 80% = 12 kWh.
    #   Two-cycle budget: (60-20)% + (100-20)% = 40+80 = 120% = 18 kWh.
    #   The 6 kWh discharged overnight frees 6 kWh of additional solar headroom,
    #   which is itself dischargeable during the next peak window.
    #   Without this fix, overnight slots with buy_price >> wear_cost are skipped
    #   because the budget is fully consumed by the (cheaper) peak daytime slots.
    _soc_fwd = current_soc_kwh
    peak_soc_kwh = current_soc_kwh
    _soc_fwd2 = soc_min_kwh          # second sim: battery starts empty
    peak_soc_from_min_kwh = soc_min_kwh
    # Issue #32: solar the idle-only trajectory cannot absorb (the battery is
    # already full) is exported.  Per slot, battery-internal kWh.  A discharge
    # BEFORE that overflow creates headroom this solar then refills, so such a
    # discharge is replaced by PV, not by a grid purchase.
    overflow_kwh: list[float] = [0.0] * n
    for s in range(start_slot, n):
        if net_loads[s] < 0:
            charge_kw = min(-net_loads[s], cfg.max_charge_kw)
            charge_kwh = charge_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
            raw_fwd = _soc_fwd + charge_kwh - idle_drain
            overflow_kwh[s] = max(0.0, raw_fwd - soc_max_kwh)
            _soc_fwd = min(raw_fwd, soc_max_kwh)
            _soc_fwd2 = min(_soc_fwd2 + charge_kwh - idle_drain, soc_max_kwh)
        else:
            _soc_fwd = _soc_fwd - idle_drain
            _soc_fwd2 = _soc_fwd2 - idle_drain
        _soc_fwd = max(_soc_fwd, soc_min_kwh)
        _soc_fwd2 = max(_soc_fwd2, soc_min_kwh)
        if _soc_fwd > peak_soc_kwh:
            peak_soc_kwh = _soc_fwd
        if _soc_fwd2 > peak_soc_from_min_kwh:
            peak_soc_from_min_kwh = _soc_fwd2
    # Overflow at or after each slot (index n is 0.0): a discharge in slot s
    # can only be refilled by overflow that comes AFTER it.
    overflow_from: list[float] = [0.0] * (n + 1)
    for s in range(n - 1, -1, -1):
        overflow_from[s] = overflow_from[s + 1] + overflow_kwh[s]

    # Two-cycle discharge budget:
    # — initial_usable: energy in battery right now, dischargeable before solar.
    # — post_solar_usable: peak SoC reachable from solar when starting at soc_min
    #   (models the case where all pre-solar energy was discharged first, giving
    #   maximum solar absorption headroom).
    # Without solar (winter), post_solar_usable = 0 and budget = initial_usable,
    # identical to the old single-cycle formula.
    #
    # Discharge reserve (A): the dischargeable bottom edge is soc_min PLUS the
    # recovery buffer, not soc_min itself.  A planned run ending exactly at
    # soc_min left the battery no headroom for idle drain — the sauna-night
    # episode drained to the floor and idle drain pulled tomorrow's plan
    # 3.3-4.0 % below it.  The reserve makes the last discharge slot stop at
    # soc_min + buffer; the buffer then absorbs overnight idle drain before the
    # floor is touched.
    discharge_reserve_kwh = cfg.capacity_kwh * cfg.soc_recovery_buffer_pct / 100.0
    initial_usable_kwh = max(current_soc_kwh - soc_min_kwh - discharge_reserve_kwh, 0.0)
    post_solar_usable_kwh = max(peak_soc_from_min_kwh - soc_min_kwh - discharge_reserve_kwh, 0.0)
    total_discharge_budget = initial_usable_kwh + post_solar_usable_kwh

    # Find the first slot with meaningful solar production.  Used to split the
    # discharge budget into two independent pools when solar can fully refill
    # the battery (see allocation section below).
    _SOLAR_FLOOR_KW = 0.05
    first_solar_slot = n  # default: no solar today
    for _s in range(start_slot, n):
        if solar_15min[_s] > _SOLAR_FLOOR_KW:
            first_solar_slot = _s
            break

    # When solar can fully recharge the battery from empty, overnight discharge
    # has zero net energy cost — solar replaces it for free.  In this case the
    # pre-solar (overnight) and post-solar (daytime) discharge budgets should
    # be independent pools so that high-price daytime slots do NOT crowd out
    # lower-price overnight slots.
    # Threshold: solar raises battery to >= 95 % of the usable band from the
    # floor.  Compare peak SoC (from floor) against the band top, NOT the
    # post-reserve usable kWh - the old form subtracted the discharge reserve
    # from the left side only, making the gate impossible (needs > capacity).
    refill_fraction = max(0.0, (peak_soc_from_min_kwh - soc_min_kwh) / (soc_max_kwh - soc_min_kwh))
    solar_full_recharge = refill_fraction >= 0.95

    # Night reserve (COMBINED mode only — SPLIT mode below already gives the
    # pre-solar slots their own pool, so the reservation is a no-op there):
    # set aside a bias-scaled share of the initial stored energy for the
    # pre-solar night slots.  The combined greedy pool allocates buy-desc
    # across every profitable slot, so the cheapest overnight avoidances
    # starve while the battery sits above the plateau edge and exports
    # surplus solar in the afternoon.  Reserving the night share first fixes
    # that (see the allocation section).  Scaled by refill_fraction so a
    # near-full-recharge day reserves nearly the whole bias share while a
    # winter day with tiny solar reserves almost nothing (no solar means no
    # daytime refill to absorb the deeper drain — the plateau probe handles
    # that case).
    night_reserve_kwh = (
        initial_usable_kwh * min(1.0, _NIGHT_RESERVE_BIAS * refill_fraction / 0.95)
        if refill_fraction > 0 else 0.0
    )

    # Find profitable discharge and charge slots.
    #
    # Two distinct cases:
    # A) Energy available (existing + solar − idle drain) — discharge at any
    #    slot where the avoided grid buy price exceeds the wear cost.
    # B) Round-trip trades (buy low → discharge later to avoid expensive
    #    buy) — only worthwhile when the price spread covers round-trip
    #    losses + wear.
    profitable_charge: list[int] = []
    profitable_discharge: list[int] = []

    # Case A: discharge when total available energy (current usable + expected
    # solar − idle drain) is positive.  Battery charges from solar excess in
    # idle and discharge states, so SoC being below soc_min at optimisation
    # time does not preclude profitable evening discharge.
    #
    # Durable no-refill regime (solar_regime.py engaged): stored kWh can only
    # be replaced by a future GRID purchase, so each kWh discharged must beat
    # the cheapest known future recharge through the round-trip (η²) plus
    # wear.  cheapest_future = min(remaining today, tomorrow when known).
    # When today's solar can still fully refill the battery
    # (solar_full_recharge) or the regime is off, the plain wear floor
    # applies — free solar refill makes stored energy worth burning at any
    # price above wear.  The computed floor is threaded into the night-drain
    # probes so the plateau measurement matches the real plan.
    if case_a_floor is None:
        if not solar_full_recharge:
            today_remaining = buy_prices[start_slot:] or buy_prices
            today_min = min(today_remaining)
            if future_min_buy is not None:
                cheapest_future = min(today_min, future_min_buy)
            else:
                cheapest_future = today_min
            case_a_floor = cheapest_future / cfg.round_trip_factor + wear_cost
        else:
            case_a_floor = wear_cost

    if total_discharge_budget > 0 and discharge_candidates:
        for s in discharge_candidates:
            if buy_prices[s] > case_a_floor:
                profitable_discharge.append(s)

    # Case B: round-trip charge/discharge pairs — buy cheap grid energy,
    # store it, discharge later to avoid expensive grid purchases.
    # Profitable when: buy_saved > buy_charged / round_trip + wear.
    max_buy_for_profit = 0.0  # safe default; only raised when a discharge home exists
    if charge_candidates and discharge_candidates:
        best_buy_saved = buy_prices[discharge_candidates[0]]
        max_buy_for_profit = (best_buy_saved - wear_cost) * cfg.round_trip_factor

        for s in charge_candidates:
            if buy_prices[s] < max_buy_for_profit:
                profitable_charge.append(s)

        # Add round-trip discharge candidates not already covered
        if profitable_charge:
            cheapest_buy = buy_prices[profitable_charge[0]]
            min_buy_for_discharge = cheapest_buy * min_spread_factor + wear_cost
            discharge_set = set(profitable_discharge)

            for s in discharge_candidates:
                if s not in discharge_set and buy_prices[s] > min_buy_for_discharge:
                    profitable_discharge.append(s)

    # Issue #32: two-tier Case A floor.  On a partial-refill day the single
    # floor above (cheapest future buy through the round trip, plus wear)
    # assumes every discharged kWh is bought back from the grid.  But the
    # solar the idle-only trajectory would EXPORT (overflow_kwh) refills any
    # headroom an earlier discharge created, so up to that much discharge is
    # replaced by PV.  Its real cost is the export revenue that PV no longer
    # earns, through the round trip, plus wear - on the reported day 0.29
    # instead of 0.97 SEK/kWh, which is what lets the battery cover the
    # morning load at 0.70 instead of importing it.  Only grid slots (load
    # above solar) qualify; surplus slots are safety nets.  Energy is capped
    # by the overflow that comes after the slot (see the allocation loops);
    # round-trip discharge slots added just above stay grid-funded tier 2.
    # Gated on the solar-aware weight like the rest of #26/#32, so the
    # default configuration stays byte-identical to the v0.3.21 plan.
    solar_aware_on = float(cfg.grid_charge_solar_aware or 0.0) > 0.0
    case_a_floor_tier1: float | None = None
    tier1_refill_kwh = overflow_from[start_slot]
    tier1_set: set[int] = set()
    tier1_used = 0.0
    if (
        solar_aware_on
        and not solar_full_recharge
        and tier1_refill_kwh > 1e-9
        and total_discharge_budget > 0
    ):
        surplus_sell = [
            sell_prices[s] for s in range(start_slot, n) if overflow_kwh[s] > 0
        ]
        displaced_sell = max(0.0, sum(surplus_sell) / len(surplus_sell))
        tier1_floor = displaced_sell / cfg.round_trip_factor + wear_cost
        if tier1_floor < case_a_floor:
            case_a_floor_tier1 = tier1_floor
            already = set(profitable_discharge)
            for s in discharge_candidates:
                if (
                    s not in already
                    and net_loads[s] > 0
                    and overflow_from[s + 1] > 1e-9
                    and buy_prices[s] > case_a_floor_tier1
                ):
                    profitable_discharge.append(s)
                    tier1_set.add(s)

    # Step 3: Simulate the schedule greedily.
    # Allocate charge and discharge respecting SoC limits.

    # IDLE (0x00) behaviour: the Emaldo battery in idle mode still
    # charges from excess solar and only exports to grid once full.
    # It does NOT draw from the grid.  So IDLE = "solar-only charge".
    # We use IDLE for solar surplus slots to capture free solar energy
    # without triggering grid import.
    #
    # (peak_soc_kwh computed above from forward idle-only SoC simulation)

    plan_actions: dict[int, str] = {}

    # Phase 0 — plateau-aware overnight drain (COMBINED mode only).
    #
    # On no/partial-solar days the combined discharge pool covers evening ->
    # morning -> night LAST, so night slots starve.  Probe the day profit as a
    # function of the start SoC (P0 = current).  The plateau edge is the lowest
    # start SoC with the same profit — everything above it is dead stored
    # energy.  Discharging it overnight (down to the edge) displaces the
    # most-expensive night grid buys without touching the day plan.
    #
    # Guards: only in COMBINED mode (no surplus solar to absorb the drain),
    # only when the day already starts above the floor, never inside a probe,
    # and only when the plan window still contains the night (start_slot must
    # precede the first solar slot).
    if (
        enable_night_drain
        and not _probe
        and not solar_full_recharge
        and initial_soc_pct is not None
        and start_slot < first_solar_slot
        and total_discharge_budget > 0
    ):
        if initial_soc_pct - cfg.soc_floor_target_pct >= _NIGHT_DRAIN_MIN_PP:
            # P0 = plain day profit at the current SoC (measured by a probe;
            # the plain plan's own total_profit is only computed later).
            p0_profit = _probe_result(
                buy_prices, sell_prices, solar_15min, cfg,
                start_slot, initial_soc_pct,
                enable_pv_strategy, emaldo_modes,
                case_a_floor, n,
            ).total_profit
            edge_pct = _find_plateau_edge(
                buy_prices, sell_prices, solar_15min, cfg,
                start_slot, initial_soc_pct, p0_profit,
                enable_pv_strategy, emaldo_modes,
                case_a_floor, n,
            )
            if edge_pct < initial_soc_pct:
                excess_kwh = (
                    (initial_soc_pct - edge_pct) / 100.0
                ) * cfg.capacity_kwh
                night_drain_plan = _build_night_drain_plan(
                    buy_prices, sell_prices, solar_15min, cfg,
                    start_slot, first_solar_slot, edge_pct,
                    excess_kwh, enable_pv_strategy, emaldo_modes,
                    case_a_floor, n,
                )
                if night_drain_plan is not None:
                    # Phase 2 — the merged plan overrides the plain one.  Any
                    # night slot we assigned was idle/none in the edge plan, so
                    # the subsequent grid-charging / idle passes skip it.
                    plan_actions = night_drain_plan

    # Discharge allocation — two modes depending on whether solar fully refills:
    #
    # SPLIT MODE (solar_full_recharge=True): two independent budget pools.
    #   Pre-solar slots  → budget = initial_usable_kwh  (stored energy now)
    #   Post-solar slots → budget = post_solar_usable_kwh (solar-recharged energy)
    #   Overnight slots (buy ≫ wear_cost) are no longer crowded out by
    #   higher-priced daytime slots that consume from the same shared pool.
    #
    # COMBINED MODE (no/partial solar): single pool = total_discharge_budget,
    #   identical to the previous behaviour — optimal for winter/cloudy days.
    if solar_full_recharge:
        pre_sol_dis = [s for s in profitable_discharge if s < first_solar_slot]
        post_sol_dis = [s for s in profitable_discharge if s >= first_solar_slot]
        pre_budget = initial_usable_kwh
        post_budget = post_solar_usable_kwh
        if profitable_charge:
            post_budget += max(0.0, soc_max_kwh - peak_soc_kwh)

        _LOGGER.debug(
            "SPLIT MODE: first_solar_slot=%d initial_usable=%.2f post_solar_usable=%.2f "
            "pre_sol_dis=%d post_sol_dis=%d pre_budget=%.2f post_budget=%.2f",
            first_solar_slot, initial_usable_kwh, post_solar_usable_kwh,
            len(pre_sol_dis), len(post_sol_dis), pre_budget, post_budget,
        )

        for s in pre_sol_dis:
            if net_loads[s] > 0:
                load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            else:
                load_kwh = cfg.base_load_kw * SLOT_DURATION_HOURS
            if load_kwh <= 0:
                continue
            battery_kwh = load_kwh / cfg.discharge_efficiency  # internal kWh drawn from cells
            if pre_budget >= battery_kwh:
                plan_actions[s] = "discharge"
                pre_budget -= battery_kwh
            else:
                break

        for s in post_sol_dis:
            if net_loads[s] > 0:
                load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            else:
                load_kwh = cfg.base_load_kw * SLOT_DURATION_HOURS
            if load_kwh <= 0:
                continue
            battery_kwh = load_kwh / cfg.discharge_efficiency  # internal kWh drawn from cells
            if post_budget >= battery_kwh:
                plan_actions[s] = "discharge"
                post_budget -= battery_kwh
            else:
                break
    else:
        # Night reservation (COMBINED mode): pre-allocate the reserved pool
        # to pre-solar night slots, cheapest buy first.  Night slots are REAL
        # grid-buy avoidances (load > 0 overnight), while many post-solar
        # discharge slots are solar-surplus safety-nets whose effective
        # value is far below their buy price.  Without the reservation the
        # shared combined pool is consumed by the higher-priced day slots and
        # cheap night slots starve — battery parks above the plateau edge and
        # exports surplus solar in the afternoon.  The combined loop below
        # skips slots assigned here and allocates the remaining budget
        # buy-desc across the day as before (bias = 0 -> no reservation ->
        # byte-identical legacy behavior).
        if night_reserve_kwh > 0 and start_slot < first_solar_slot:
            night_energy_available = night_reserve_kwh
            # Cheapest night slots first (ascending buy) — they are the ones
            # the combined pool starves; the expensive night slots the combined
            # loop would pick anyway stay in the shared pool.
            for s in sorted(
                (s for s in profitable_discharge if s < first_solar_slot),
                key=lambda s: (round(buy_prices[s], 4), -s),
            ):
                if s in plan_actions:
                    continue
                if net_loads[s] > 0:
                    # Grid slot — discharge covers household load from battery
                    load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
                else:
                    # Solar surplus slot — reserve only what the firmware
                    # would actually draw: full base load as the worst case
                    # (no solar at all) matches the combined loop's estimate.
                    load_kwh = cfg.base_load_kw * SLOT_DURATION_HOURS
                if load_kwh <= 0:
                    continue
                battery_kwh = load_kwh / cfg.discharge_efficiency  # internal kWh drawn from cells
                if (
                    s in tier1_set
                    and tier1_used + battery_kwh > overflow_from[s + 1] + 1e-9
                ):
                    continue  # the PV overflow after this slot cannot refill it (#32)
                if night_energy_available >= battery_kwh:
                    plan_actions[s] = "discharge"
                    night_energy_available -= battery_kwh
                    if s in tier1_set:
                        tier1_used += battery_kwh
                else:
                    break  # Reserve exhausted — remaining night slots stay unassigned

        # Combined budget: no full solar recharge, no split needed.  The
        # night reservation above committed its share of the initial pool;
        # the over-commit correction below is the floor safety net — it
        # drops the cheapest committed discharge slot when the true
        # trajectory violates the floor target (reserved slots are the
        # cheapest committed, so a correction trims the reservation tail
        # first, same as the validated design).
        discharge_energy_available = total_discharge_budget
        if profitable_charge:
            discharge_energy_available += max(0.0, soc_max_kwh - peak_soc_kwh)

        for s in profitable_discharge:
            if s in plan_actions:
                continue  # Assigned by the night reservation above
            if net_loads[s] > 0:
                # Grid slot — discharge covers household load from battery
                load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
            else:
                # Solar surplus slot — discharge is a safety net.  The battery
                # firmware will charge from excess solar; if real solar is less
                # than forecast, the battery covers the shortfall.  Budget the
                # full base-load as the worst case (no solar at all).
                load_kwh = cfg.base_load_kw * SLOT_DURATION_HOURS
            if load_kwh <= 0:
                continue
            battery_kwh = load_kwh / cfg.discharge_efficiency  # internal kWh drawn from cells
            if (
                s in tier1_set
                and tier1_used + battery_kwh > overflow_from[s + 1] + 1e-9
            ):
                continue  # the PV overflow after this slot cannot refill it (#32)
            if discharge_energy_available >= battery_kwh:
                plan_actions[s] = "discharge"
                discharge_energy_available -= battery_kwh
                if s in tier1_set:
                    tier1_used += battery_kwh
            else:
                break  # Not enough energy

    # Assign solar surplus slots as idle (battery absorbs excess solar).
    # IDLE (0x00) lets the battery absorb solar without grid draw.
    # Skip slots already assigned to discharge.
    available_soc = current_soc_kwh
    for s in solar_surplus_slots:
        if s in plan_actions:
            continue
        # Cross-day carry: leave cheap surplus slots for the grid-charge pass
        # when tomorrow's confirmed need is known (solar alone won't fill them).
        if future_grid_charge_needed and buy_prices[s] < max_buy_for_profit:
            continue
        surplus_kw = -net_loads[s]  # positive surplus
        charge_kw = min(surplus_kw, cfg.max_charge_kw)
        charge_kwh = charge_kw * SLOT_DURATION_HOURS * cfg.charge_efficiency
        if available_soc + charge_kwh <= soc_max_kwh:
            plan_actions[s] = "idle"
            available_soc += charge_kwh

    # Discharge-assigned surplus slots also absorb solar — the Emaldo
    # firmware charges from excess solar even in discharge mode.  The idle
    # loop above skipped them (already assigned), which understated solar
    # absorption in grid_charge_needed below.  Credit it here, scaled by
    # the solar forecast margin so an over-forecast never leaves the plan
    # grid-charge-starved.
    for s in solar_surplus_slots:
        if plan_actions.get(s) != "discharge":
            continue
        surplus_kw = -net_loads[s]
        charge_kwh = (
            min(surplus_kw, cfg.max_charge_kw)
            * SLOT_DURATION_HOURS
            * cfg.charge_efficiency
        )
        charge_kwh = min(charge_kwh, max(0.0, soc_max_kwh - available_soc))
        charge_kwh *= cfg.solar_forecast_margin
        available_soc += charge_kwh

    # Grid charging: only the deficit that solar + existing SoC cannot
    # cover for planned discharges.
    # Battery-internal kWh consumed per discharge slot = delivered_kwh / η_d.
    # solar_actual and existing_usable are also battery-internal kWh, so all
    # terms in the energy balance are in the same unit.
    # Tier-1 discharges (#32) are refilled by the PV overflow by construction
    # (capped at it above), so they create no grid-charge need; counting them
    # here would buy at night exactly the energy PV supplies for free.
    # A discharge slot with solar surplus has a negative net load. Its surplus
    # is already in solar_actual, so here it must count as no demand.
    total_discharge_battery_kwh = sum(
        max(0.0, min(net_loads[s], cfg.max_discharge_kw)) * SLOT_DURATION_HOURS / cfg.discharge_efficiency
        for s, a in plan_actions.items() if a == "discharge" and s not in tier1_set
    )
    solar_actual = available_soc - current_soc_kwh
    # Same discharge reserve as the greedy budget (A): grid charging covers
    # the deficit that solar + existing SoC cannot, where "existing SoC"
    # stops at soc_min + recovery buffer so the charged plan also ends its
    # discharge runs at the reserve line, not at the floor.
    existing_usable = max(
        current_soc_kwh - soc_min_kwh - discharge_reserve_kwh, 0.0
    )
    grid_charge_needed = max(0.0, total_discharge_battery_kwh - solar_actual - existing_usable)
    # Cross-day carry: when tomorrow's confirmed grid-charge need is known,
    # today's deficit must also cover it, so cheap surplus slots with headroom
    # can be grid-charged now instead of re-buying that energy tomorrow at a
    # higher price.  Without the signal the pool is unchanged (byte-identical).
    if future_grid_charge_needed:
        grid_charge_needed += float(future_grid_charge_needed)
    # Round-trip headroom (Case B): discharge budgets above already claim
    # soc_max - peak when profitable_charge is non-empty, but solar-only
    # charging parks the battery at the solar peak - the claimed headroom
    # was never grid-funded, so the discharge starves.  Fund the
    # profitable round-trip slots by filling from current SoC toward
    # soc_max (already cheapest-sorted).  On cloudy days the pass charges
    # at most up to soc_max (check below), so this cannot over-fill.
    hedge_value_kwh: float | None = None
    if profitable_charge:
        # Price inputs for the confidence-hedge value gate (issue #32).
        # Tier-1 slots are PV-refilled and never short, so they are not
        # what the hedge insures.
        hedge_cost = hedge_benefit = None
        hedge_slots = [s for s in profitable_discharge if s not in tier1_set]
        if hedge_slots:
            charge_price = buy_prices[profitable_charge[0]]
            short_price = sum(buy_prices[s] for s in hedge_slots) / len(hedge_slots)
            displaced_pv = (
                sum(sell_prices[s] for s in solar_surplus_slots)
                / len(solar_surplus_slots)
                if solar_surplus_slots
                else 0.0
            )
            hedge_cost = charge_price - displaced_pv * cfg.charge_efficiency
            hedge_benefit = (
                (short_price - wear_cost) * cfg.round_trip_factor - charge_price
            )
            # Proportional hedge (#32): hedge energy only ever displaces the
            # discharge slots it would cover, most expensive first.  Keep
            # the hedge for exactly the kWh whose own benefit beats the
            # cost, rather than all or nothing on the average price.  Only
            # with the solar-aware weight on; at 0.0 the ceiling is the
            # legacy headroom anyway.
            if solar_aware_on:
                kept = 0.0
                for s in sorted(hedge_slots, key=lambda s: buy_prices[s], reverse=True):
                    if (buy_prices[s] - wear_cost) * cfg.round_trip_factor - charge_price <= hedge_cost:
                        break
                    if net_loads[s] > 0:
                        slot_load = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
                    else:
                        slot_load = cfg.base_load_kw * SLOT_DURATION_HOURS
                    kept += max(0.0, slot_load) / cfg.discharge_efficiency
                hedge_value_kwh = kept
        grid_charge_needed += _case_b_grid_charge(
            cfg, soc_max_kwh, current_soc_kwh, available_soc, solar_confidence_ratio,
            hedge_net_cost=hedge_cost,
            hedge_net_benefit=hedge_benefit,
            hedge_value_kwh=hedge_value_kwh,
        )

    # Forward-sim from the true current SoC (not the solar-only end-state).
    # Morning cheap slots charge from where the battery actually is, noon
    # solar caps it at soc_max, so the headroom check below works per-slot.
    soc_sim = current_soc_kwh
    grid_charged = 0.0
    prev_slot = start_slot
    # Charge pool: profitable grid slots, plus -- for cross-day carry -- cheap
    # solar-surplus slots with headroom (the idle pass below skips them so this
    # pass can charge them).  Sorted cheapest first, same as profitable_charge.
    grid_charge_slots = list(profitable_charge)
    if future_grid_charge_needed:
        for s in solar_surplus_slots:
            if buy_prices[s] < max_buy_for_profit:
                # Re-assign wasteful discharge safety-nets on cheap surplus
                # slots to grid charge (cheaper than re-buying tomorrow).
                # Discharging a surplus slot is redundant with idle (the
                # firmware charges from solar either way), so this only ADDS
                # stored energy for the carry — coverage is never lost.
                if plan_actions.get(s) == "discharge":
                    del plan_actions[s]
                if s not in plan_actions:
                    grid_charge_slots.append(s)
        grid_charge_slots.sort(key=lambda s: buy_prices[s])
    for s in grid_charge_slots:
        if s in plan_actions:
            continue
        if grid_charged >= grid_charge_needed:
            break  # Enough energy from solar + existing SoC
        # Advance the trajectory through the intervening slots (up to s,
        # exclusive — the charged slot itself is only grid-charged by the
        # loop, never double-credited with solar): surplus slots absorb
        # solar, all slots drain idle power.
        for k in range(prev_slot, s):
            if net_loads[k] < 0:
                surplus_kw = -net_loads[k]
                cred_kwh = (
                    min(surplus_kw, cfg.max_charge_kw)
                    * SLOT_DURATION_HOURS
                    * cfg.charge_efficiency
                )
                soc_sim = min(soc_sim + cred_kwh, soc_max_kwh)
            soc_sim = max(soc_sim - idle_drain, soc_min_kwh)
        charge_kwh = cfg.max_charge_per_slot_kwh * cfg.charge_efficiency
        if soc_sim + charge_kwh <= soc_max_kwh:
            plan_actions[s] = "charge"
            soc_sim += charge_kwh
            grid_charged += charge_kwh
            prev_slot = s + 1
        else:
            break  # Battery full

    # Discharge over-commit correction: the two-cycle budget double-counts
    # the battery — initial_usable + post_solar_usable can exceed physical
    # capacity above the floor, so an at-budget plan drains below
    # soc_min + reserve.  Forward-sim the true trajectory and REPAIR the dip
    # until the min SoC holds the floor target.  Re-simulate after each
    # repair.  Runs BEFORE the safeguard so the safeguard never sees a plan
    # that violates the floor (no keep-alive top-up on top of a fix).
    #
    # The repair is TWO-SIDED, because a violation has two distinct causes
    # that need opposite remedies and this guard used to apply the energy-OUT
    # remedy to both:
    #
    #   energy OUT — the committed discharge run drains below the floor by
    #     itself.  Remedy: un-commit the cheapest discharge slot.
    #   energy IN  — the run's trough holds, but the horizon's cumulative
    #     standby drain then pulls everything after it under the floor.
    #     Remedy: buy exactly that deficit back from the grid.
    #
    # Over a long horizon the second cause dominates.  192 slots carry twice
    # the idle drain of 96, and the far tail — not the day's own discharge —
    # is where the battery runs out.  Paying for that drain by deleting peak
    # discharge is what made this guard gut the evening peak whenever the
    # horizon crossed a second day, and because EVERY plan taken over that
    # horizon lost the same slots, the peak displacement became invisible to
    # any counterfactual computed from those plans.
    floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
    # "charge to N%" targets for the top-ups this guard inserts.  A plain
    # grid-charge slot targets soc_max, which would over-buy by orders of
    # magnitude for a deficit of a few hundred watt-hours; a top-up carries
    # its own target so it buys only what it was inserted for.  Read back by
    # the trajectory simulator and by the result builder, so the plan, the
    # forecast and the emitted schedule all agree on the same byte.
    guard_charge_targets: dict[int, int] = {}
    _guard = 0     # discharge slots un-committed
    _topups = 0    # deficit-sized grid-charge slots inserted
    # A slot can be mutated at most twice (a discharge un-committed, then the
    # vacated slot later taken as a top-up), so 2n iterations always reach a
    # fixed point.  In practice the loop exits on satisfaction far sooner.
    while _guard + _topups < 2 * n:
        dis_slots_a = sorted(
            (s for s, a in plan_actions.items() if a == "discharge"),
            key=lambda s: (round(buy_prices[s], 4), -s),
        )
        if not dis_slots_a:
            break
        traj_a = _simulate_soc_trajectory(
            plan_actions, net_loads, solar_15min, cfg,
            start_slot=start_slot, initial_soc_kwh=current_soc_kwh,
            total_slots=n, charge_targets=guard_charge_targets,
        )
        # The floor check applies to the discharge-affected region only,
        # from the first discharge slot onward.  A dip before that point is
        # NOT caused by the plan's discharge — the battery can be parked
        # at/below the floor target at plan time (e.g. soc_min in the
        # morning), and solar refills it before the first discharge runs.
        # Checking min() over the whole trajectory there makes the loop
        # unable to ever satisfy the floor (the start dip is permanent, and
        # dropping discharge does not raise it), so it drops EVERY discharge
        # slot and empties the plan.  The trough of the discharge run is the
        # over-commit this correction exists to trim.
        first_dis = min(s for s, a in plan_actions.items() if a == "discharge")
        violation = min(
            (s for s in range(first_dis, n) if traj_a[s] < floor_target_kwh),
            default=None,
        )
        if violation is None:
            break
        # Which cause is this?  Past the last discharge slot nothing the plan
        # commits draws the battery down any further, so the only cause left
        # is the horizon's own standby drain — an energy-IN deficit, which
        # can be bought.  Beyond the first day that attribution is airtight:
        # no discharge run committed for day 1 can reach a day-2 slot.  Inside
        # day 1 it is NOT airtight — the violation may equally be day 1's own
        # over-committed run, which trimming does fix — so funding is
        # deliberately not offered there, which leaves the one-day plan
        # exactly as the validated single-horizon planner produced it.
        _run_end = max(s for s, a in plan_actions.items() if a == "discharge")
        _topup = None
        _deficit = 0.0
        if violation > _run_end and violation >= SLOTS_PER_DAY:
            # How deep is the dip, and where can it be bought?
            _deficit = floor_target_kwh - min(traj_a[violation:])
            # The added energy is silently ABSORBED wherever the trajectory is
            # already pinned at soc_max between the top-up and the dip, so a
            # slot only works if the raised trajectory has clear headroom for
            # that whole stretch.  Without this test the loop places a top-up
            # on the cheapest slot upstream of the dip, the battery refills
            # from solar before the energy arrives, the dip does not move, and
            # the loop re-inserts top-ups until it hits its iteration bound.
            # _headroom[i] is the running maximum of the trajectory from i to
            # the dip, computed once so the test stays O(n).
            _soc_before = {
                s: (current_soc_kwh if s == start_slot else traj_a[s - 1])
                for s in range(start_slot, violation + 1)
            }
            _headroom = [0.0] * (violation + 2)
            for _i in range(violation, -1, -1):
                _headroom[_i] = max(traj_a[_i], _headroom[_i + 1])
            _topup = min(
                (
                    s for s in _soc_before
                    # Grid slots only.  A solar-surplus slot is already
                    # credited free surplus by the idle branch; turning it
                    # into a charge swaps free solar for a grid buy and can
                    # LOWER the trajectory from that slot on — the one shape
                    # of "add" that is not monotone.  Paying grid power to
                    # charge on a slot with free solar is wrong anyway.
                    if net_loads[s] >= 0
                    and plan_actions.get(s)
                    not in ("charge", "charge_floor", "discharge")
                    # The headroom test also covers "no room to charge":
                    # _deficit is always positive, so it already forces
                    # _soc_before[s] (which _headroom bounds) below
                    # soc_max.  A separate soc_max filter on the
                    # candidate was therefore unreachable and is gone.
                    and _headroom[max(s - 1, 0)] + _deficit <= soc_max_kwh
                ),
                key=lambda s: (round(buy_prices[s], 4), -s),
                default=None,
            )
        # Funding is only the better remedy when the energy it buys is
        # cheaper than the discharge it preserves.  Preserving one discharge
        # slot keeps delivering load_kwh AC, so the household does not buy
        # load_kwh at buy[s] — that is the trim cost.  Funding it instead
        # means buying the stored energy back and paying the round trip
        # twice — that is the fund cost.  Divide both by load_kwh and the
        # test is just  buy[t] < buy[s] * round_trip_factor.
        #
        # This matters whenever the top-up site is not cheaper than the
        # discharge it preserves — flat-price days being the clearest
        # case, where the two sites cost the same and the round trip alone
        # makes funding the loser.  Measured over a 4000-plan sweep this
        # gate refuses 271 of 1036 offers; over the main randomized space
        # (seed 20261011, 1500 plans) it never fires, because there is
        # always a materially cheaper top-up site.
        #
        # Only a discharge slot at or before the violation can raise the
        # trajectory there: the SoC at a slot depends on earlier slots only.
        # Taking the cheapest slot of the whole horizon instead removed
        # later (day-2) discharge that could not repair the dip, one slot
        # per iteration, until an earlier slot finally came up (#50).
        # first_dis <= violation, so a candidate always exists.
        #
        # Multi-day horizons only.  The one-day plan has the same blind spot
        # (a cheaper slot after the dip is trimmed first), but it is pinned
        # bit-for-bit to the validated single-horizon planner by the release
        # differential test, so it keeps the global ranking.
        _trim_slot = (
            next(s for s in dis_slots_a if s <= violation)
            if n > SLOTS_PER_DAY
            else dis_slots_a[0]
        )
        _trim_unit = buy_prices[_trim_slot] * cfg.discharge_efficiency
        _fund_unit = (
            buy_prices[_topup] / cfg.charge_efficiency
            if _topup is not None else math.inf
        )
        if _topup is not None and _fund_unit <= _trim_unit:
            # Size the top-up to the deficit it has to cover.  The target is
            # the entering SoC plus that deficit, rounded UP to a whole
            # percent because the emaldo slot value is a percent, and capped
            # at soc_max.  Rounding up can only overshoot, and overshooting
            # keeps the repair monotone; rounding down could leave the dip in
            # place and stall the loop.
            #
            # The slot always gains, so no further clamp is needed:
            # _need_pct is strictly above the entering SoC percent, and
            # ceil() of a value strictly greater than _x_ is itself strictly
            # greater than _x_, so the integer is already above it.  The soc_max
            # cap cannot lower it back, because the headroom filter already
            # requires the entering SoC to be strictly below soc_max.  (An
            # explicit bump here was unreachable code and is gone.)
            _need_pct = (
                (_soc_before[_topup] + _deficit) / cfg.capacity_kwh * 100.0
            )
            _target_pct = min(int(cfg.soc_max), int(math.ceil(_need_pct)))
            plan_actions[_topup] = "charge"
            guard_charge_targets[_topup] = _target_pct
            _topups += 1
            continue
        # Energy OUT — or funding it would cost more than the discharge it
        # preserves.  Un-commit the cheapest committed discharge slot that
        # can repair this violation.
        del plan_actions[_trim_slot]
        _guard += 1

    if _guard or _topups:
        _LOGGER.debug(
            "Over-commit correction: dropped %d discharge slot(s) and added "
            "%d deficit-sized grid-charge slot(s) to hold floor %.1f%% "
            "(double-counted budget / horizon standby drain)",
            _guard, _topups, cfg.soc_floor_target_pct,
        )

    # Step 3b: SoC floor safeguard — keep-alive charging.
    # The greedy pass only charges when arbitrage is profitable.  On cloudy,
    # flat-price days no charge is planned and the unit's idle drain pulls
    # SoC below soc_min.  Insert minimal-cost "charge to floor" slots at the
    # cheapest prices so the projected SoC never violates the floor.
    safeguard_slots = _apply_soc_safeguard(
        plan_actions, buy_prices, net_loads, solar_15min, cfg,
        start_slot=start_slot, initial_soc_kwh=current_soc_kwh,
        total_slots=n, charge_targets=guard_charge_targets,
    )

    # Step 4: Build the result
    # NOTE: the SoC trajectory below is intentionally NOT clamped at soc_min.
    # Idle drain genuinely pulls the battery below the configured floor when
    # nothing recharges it — the dashboard forecast must show that reality
    # (the safeguard above prevents it when enabled).  Physical floor is 0.
    floor_target_kwh = cfg.capacity_kwh * cfg.soc_floor_target_pct / 100.0
    floor_charge_byte = _soc_to_charge_target(cfg.soc_floor_target_pct)
    result_slots: list[SlotPlan] = []
    soc = current_soc_kwh
    # Two accumulators: grid cost with battery vs without (baseline).
    # savings = baseline_cost - actual_cost (positive = saved money).
    actual_cost = 0.0
    baseline_cost = 0.0
    n_charge = n_discharge = n_idle = 0
    cycled_kwh = 0.0  # battery-internal kWh discharged (F1 wear accounting)
    # F1 breakdown accumulators.
    baseline_import_kwh = baseline_export_kwh = 0.0
    bl_import_energy = bl_import_transfer = bl_import_tax = bl_import_commission = 0.0
    bl_export_energy = bl_export_commission = 0.0
    grid_import_kwh = grid_export_kwh = 0.0
    g_import_energy = g_import_transfer = g_import_tax = g_import_commission = 0.0
    g_export_energy = g_export_commission = 0.0
    # Issue #25: day-boundary snapshot (None until the horizon crosses day 2).
    day1_totals: dict | None = None

    for s in range(n):
        # Issue #25: freeze the day-1 totals before slot SLOTS_PER_DAY is
        # accumulated, so the coordinator can split the 192-slot totals.
        if s == SLOTS_PER_DAY:
            day1_totals = {
                "total_profit": baseline_cost - actual_cost,
                "baseline_cost": baseline_cost,
                "charge_slots": n_charge,
                "discharge_slots": n_discharge,
                "idle_slots": n_idle,
                "cycled_kwh": cycled_kwh,
                "wear_cost_total": wear_cost * cycled_kwh,
                "net_profit": (baseline_cost - actual_cost) - wear_cost * cycled_kwh,
                "remaining_slots": max(0, SLOTS_PER_DAY - start_slot),
                "baseline_import_kwh": baseline_import_kwh,
                "baseline_export_kwh": baseline_export_kwh,
                "baseline_import_cost": (
                    bl_import_energy
                    + bl_import_transfer
                    + bl_import_tax
                    + bl_import_commission
                ),
                "baseline_export_revenue": bl_export_energy - bl_export_commission,
                "baseline_import_energy": bl_import_energy,
                "baseline_import_transfer": bl_import_transfer,
                "baseline_import_tax": bl_import_tax,
                "baseline_import_commission": bl_import_commission,
                "baseline_export_energy": bl_export_energy,
                "baseline_export_commission": bl_export_commission,
                "grid_import_kwh": grid_import_kwh,
                "grid_export_kwh": grid_export_kwh,
                "grid_energy": g_import_energy,
                "grid_transfer": g_import_transfer,
                "grid_tax": g_import_tax,
                "grid_commission": g_import_commission,
                "grid_export_energy": g_export_energy,
                "grid_export_commission": g_export_commission,
            }
        action = "none"
        slot_value = SLOT_NO_OVERRIDE
        profit = 0.0
        actual_grid_kwh = 0.0  # grid electricity bought this slot
        export_kwh = 0.0       # solar exported to grid this slot
        slot_cycled_kwh = 0.0  # battery energy cycled this slot

        if s < start_slot:
            # Past slots — don't touch
            pass
        elif s in plan_actions:
            action = plan_actions[s]
            if action == "idle" and net_loads[s] < 0:
                # Idle with solar surplus — absorbs solar without grid draw
                slot_value = SLOT_IDLE
                surplus_ac = (-net_loads[s]) * SLOT_DURATION_HOURS
                absorb_ac = min(
                    surplus_ac,
                    cfg.max_charge_per_slot_kwh,
                    (soc_max_kwh - soc) / cfg.charge_efficiency,
                )
                charge_kwh = absorb_ac * cfg.charge_efficiency
                net_kwh = charge_kwh - idle_drain
                soc = max(min(soc + net_kwh, soc_max_kwh), 0.0)
                export_kwh = max(0.0, surplus_ac - absorb_ac)
                n_idle += 1
            elif action == "charge":
                # A guard-inserted top-up carries its own "charge to
                # N%" target so it buys only the deficit it was
                # inserted for.  Ordinary grid-charge slots keep the
                # plan-wide soc_max target, so with no top-ups in the
                # plan this block is unchanged.
                _topup_pct = guard_charge_targets.get(s)
                if _topup_pct is None:
                    slot_value = charge_target
                    _charge_to_kwh = soc_max_kwh
                else:
                    slot_value = _soc_to_charge_target(_topup_pct)
                    _charge_to_kwh = (
                        cfg.capacity_kwh * _topup_pct / 100.0
                    )
                # Fix 1+3: compute actual energy from SoC headroom
                max_bat_kwh = cfg.max_charge_per_slot_kwh * cfg.charge_efficiency
                headroom = max(0.0, _charge_to_kwh - soc + idle_drain)
                actual_bat_kwh = min(max_bat_kwh, headroom)
                soc = min(soc + actual_bat_kwh - idle_drain, soc_max_kwh)
                actual_grid_kwh = actual_bat_kwh / cfg.charge_efficiency
                actual_grid_kwh += max(net_loads[s], 0) * SLOT_DURATION_HOURS
                n_charge += 1
            elif action == "charge_floor":
                # Keep-alive charge: "charge to N%" byte stops at the floor
                # target, so only the deficit energy is bought from the grid.
                slot_value = floor_charge_byte
                add_kwh = min(
                    cfg.max_charge_per_slot_kwh * cfg.charge_efficiency,
                    max(0.0, floor_target_kwh - soc),
                )
                soc = min(soc + add_kwh - idle_drain, soc_max_kwh)
                # Cost of grid energy bought (before charge losses)
                actual_grid_kwh = add_kwh / cfg.charge_efficiency
                actual_grid_kwh += max(net_loads[s], 0) * SLOT_DURATION_HOURS
                n_charge += 1
            elif action == "discharge":
                if net_loads[s] > 0:
                    load_kwh = min(net_loads[s], cfg.max_discharge_kw) * SLOT_DURATION_HOURS
                else:
                    # Solar surplus slot in discharge mode — firmware will
                    # charge from excess solar.  For SoC accounting, assume
                    # the solar covers load and the net SoC change is small
                    # (solar charge minus idle drain).
                    surplus_ac = (-net_loads[s]) * SLOT_DURATION_HOURS
                    absorb_ac = min(
                        surplus_ac,
                        cfg.max_charge_per_slot_kwh,
                        (soc_max_kwh - soc) / cfg.charge_efficiency,
                    )
                    solar_kwh = absorb_ac * cfg.charge_efficiency
                    soc = max(min(soc + solar_kwh, soc_max_kwh), 0.0)
                    load_kwh = 0.0
                    export_kwh = max(0.0, surplus_ac - absorb_ac)
                # Mirror the Emaldo discharge model so the two cost sensors
                # converge: battery AC output = draw_ac (capped by headroom
                # and max discharge rate), the inverter efficiency loss is
                # metered as grid import (matching the Emaldo device), and SoC
                # drops by the delivered energy.  The discharge byte stops at
                # the floor marker — commanded discharge cannot pull SoC below
                # soc_min; only the idle drain continues past it.
                draw_ac = min(
                    load_kwh,
                    max(0.0, (soc - soc_min_kwh) / cfg.discharge_efficiency),
                    cfg.max_discharge_kw * SLOT_DURATION_HOURS,
                )
                cycled_kwh += draw_ac
                slot_cycled_kwh = draw_ac
                soc = max(soc - draw_ac * cfg.discharge_efficiency - idle_drain, 0.0)
                actual_grid_kwh += max(0.0, load_kwh - draw_ac * cfg.discharge_efficiency)
                # Per-slot SoC threshold: battery discharges only while
                # SoC is above the planned post-slot level.  This protects
                # the schedule against unexpected load spikes — if a large
                # consumer (e.g. sauna) drains the battery faster than
                # planned, it stops at this slot's threshold instead of
                # emptying to soc_min.
                soc_pct_after = soc / cfg.capacity_kwh * 100.0
                slot_value = _soc_to_discharge_target(max(soc_pct_after, cfg.soc_min))
                n_discharge += 1
            else:
                # explicit idle assigned in solar surplus allocation
                slot_value = SLOT_IDLE
                soc = max(soc - idle_drain, 0.0)
                actual_grid_kwh = max(net_loads[s], 0) * SLOT_DURATION_HOURS
                n_idle += 1
        else:
            if s >= start_slot:
                if net_loads[s] < 0:
                    # Solar surplus slot — idle absorbs solar without grid draw
                    action = "idle"
                    slot_value = SLOT_IDLE
                    surplus_ac = (-net_loads[s]) * SLOT_DURATION_HOURS
                    absorb_ac = min(
                        surplus_ac,
                        cfg.max_charge_per_slot_kwh,
                        (soc_max_kwh - soc) / cfg.charge_efficiency,
                    )
                    charge_kwh = absorb_ac * cfg.charge_efficiency
                    net_kwh = charge_kwh - idle_drain
                    soc = max(min(soc + net_kwh, soc_max_kwh), 0.0)
                    export_kwh = max(0.0, surplus_ac - absorb_ac)
                    n_idle += 1
                else:
                    # Idle — explicitly override to idle
                    action = "idle"
                    slot_value = SLOT_IDLE
                    soc = max(soc - idle_drain, 0.0)
                    actual_grid_kwh = max(net_loads[s], 0) * SLOT_DURATION_HOURS
                    n_idle += 1

        # --- Baseline: cost without battery ---
        # No battery: grid imports the FULL base load at buy price; solar
        # surplus above base load is exported at sell price.  Always
        # positive on net (import cost dominates), unlike the old net-load
        # formula which turned negative on sunny days.
        # Skip past slots to match actual_cost / emaldo_cost which also skip them.
        bp = buy_prices[s] if s < len(buy_prices) else 0.0
        sp = sell_prices[s] if s < len(sell_prices) else 0.0
        if s >= start_slot:
            # No battery: solar self-consumes first, so the grid sees only the
            # net deficit (import) and the net surplus (export).  This is the
            # identical treatment to actual_cost / emaldo_cost
            # (bp*import - sp*export), so all three scenarios price solar the
            # same way and the comparison is apples-to-apples.
            # Importing the full base load while ALSO crediting surplus export
            # was physically impossible — a kWh covering the load is neither
            # imported nor sold, and it inflated the baseline by ~€1.20/day.
            net_load = cfg.base_load_kw - solar_15min[s]
            baseline_import = max(0.0, net_load) * SLOT_DURATION_HOURS
            baseline_export = max(0.0, -net_load) * SLOT_DURATION_HOURS
            baseline_slot = bp * baseline_import - sp * baseline_export
            baseline_cost += baseline_slot
            # Decomposed baseline subcosts.
            b_ie, b_it, b_itx, b_ic = buy_decomp[s]
            b_ee, b_etx, b_ec = sell_decomp[s]
            baseline_import_kwh += baseline_import
            baseline_export_kwh += baseline_export
            bl_import_energy += b_ie * baseline_import
            bl_import_transfer += b_it * baseline_import
            bl_import_tax += b_itx * baseline_import
            bl_import_commission += b_ic * baseline_import
            bl_export_energy += b_ee * baseline_export
            bl_export_commission += b_ec * baseline_export
        else:
            baseline_slot = 0.0

        # --- Actual: grid cost with battery (charge cost minus sell revenue) ---
        actual_slot = bp * actual_grid_kwh - sp * export_kwh
        actual_cost += actual_slot
        # Decomposed optimizer subcosts (0 for past slots — accumulators
        # start at 0.0 each iteration).
        g_ie, g_it, g_itx, g_ic = buy_decomp[s]
        g_ee, g_etx, g_ec = sell_decomp[s]
        grid_import_kwh += actual_grid_kwh
        grid_export_kwh += export_kwh
        g_import_energy += g_ie * actual_grid_kwh
        g_import_transfer += g_it * actual_grid_kwh
        g_import_tax += g_itx * actual_grid_kwh
        g_import_commission += g_ic * actual_grid_kwh
        g_export_energy += g_ee * export_kwh
        g_export_commission += g_ec * export_kwh

        # Per-slot profit = savings this slot (positive = saved, negative = spent)
        profit = baseline_slot - actual_slot

        result_slots.append(SlotPlan(
            index=s,
            action=action,
            slot_value=slot_value,
            buy_price=bp,
            sell_price=sp,
            solar_kw=solar_15min[s] if s < len(solar_15min) else 0.0,
            load_kw=cfg.base_load_kw,
            soc_after=soc / cfg.capacity_kwh * 100.0,
            profit=profit,
            export_kwh=export_kwh,
            grid_import_kwh=actual_grid_kwh,
            grid_export_kwh=export_kwh,
            import_energy_cost=g_ie * actual_grid_kwh,
            import_transfer_cost=g_it * actual_grid_kwh,
            import_tax_cost=g_itx * actual_grid_kwh,
            import_commission_cost=g_ic * actual_grid_kwh,
            export_energy_revenue=g_ee * export_kwh,
            export_commission_cost=g_ec * export_kwh,
            baseline_cost=baseline_slot,
            cycled_kwh=slot_cycled_kwh,
        ))

    # --- Emaldo plan cost: simulate battery following the Emaldo AI modes ---
    # 3rd-party-PV handling matters here: with third-party PV enabled the
    # device charges the battery from surplus solar in EVERY mode (universal
    # self-consumption); with it disabled external solar is exported and the
    # house draws the full base load from grid.  The PV sell/charge slots the
    # optimizer itself plans are the effective switch schedule, so compute
    # them first and feed the per-slot flag into the device simulation (this
    # benchmark = "what the internal plan costs GIVEN our PV handling").
    pv_flags: list[bool] = [True] * n
    if enable_pv_strategy:
        pv_flags = _plan_pv_sell_days(
            cfg, result_slots, solar_15min, buy_prices, sell_prices,
            start_slot=start_slot,
            initial_soc_kwh=current_soc_kwh,
        )
        _correct_soc_for_pv_sells(result_slots, pv_flags, solar_15min, cfg)

    emaldo_cost = 0.0
    e_cycled = 0.0  # battery-internal kWh discharged under the Emaldo plan
    e_import_total_kwh = e_export_total_kwh = 0.0
    e_import_energy = e_import_transfer = e_import_tax = e_import_commission = 0.0
    e_export_energy = e_export_commission = 0.0
    if emaldo_modes is not None:
        e_soc = current_soc_kwh
        rate_ac = cfg.max_charge_per_slot_kwh
        for s in range(n):
            if s < start_slot:
                continue
            if s >= len(emaldo_modes):
                break
            if s == SLOTS_PER_DAY and day1_totals is not None:
                day1_totals.update(
                    {
                        "emaldo_grid_cost": emaldo_cost,
                        "emaldo_wear_total": cfg.wear_cost_per_kwh * e_cycled,
                        "emaldo_cost": emaldo_cost + cfg.wear_cost_per_kwh * e_cycled,
                        "emaldo_cycled_kwh": e_cycled,
                        "emaldo_import_kwh": e_import_total_kwh,
                        "emaldo_export_kwh": e_export_total_kwh,
                        "emaldo_import_energy": e_import_energy,
                        "emaldo_import_transfer": e_import_transfer,
                        "emaldo_import_tax": e_import_tax,
                        "emaldo_import_commission": e_import_commission,
                        "emaldo_export_energy": e_export_energy,
                        "emaldo_export_commission": e_export_commission,
                    }
                )
            e_bp = buy_prices[s] if s < len(buy_prices) else 0.0
            e_sp = sell_prices[s] if s < len(sell_prices) else 0.0
            mode = emaldo_modes[s]

            net = net_loads[s]  # kW; negative = solar surplus
            surplus_ac = max(0.0, -net) * SLOT_DURATION_HOURS
            deficit_ac = max(0.0, net) * SLOT_DURATION_HOURS
            pv_on = pv_flags[s] if pv_flags else True

            # PV handling: universal surplus charging when third-party PV on
            # (any mode); when off, external solar is sold and the house
            # draws the full base load from the grid.
            if pv_on:
                headroom_ac = max(0.0, (soc_max_kwh - e_soc) / cfg.charge_efficiency)
                solar_charge_ac = min(surplus_ac, rate_ac, headroom_ac)
                e_soc += solar_charge_ac * cfg.charge_efficiency
                e_export_kwh = max(0.0, surplus_ac - solar_charge_ac)
                load_def = deficit_ac
            else:
                solar_charge_ac = 0.0
                e_export_kwh = solar_15min[s] * SLOT_DURATION_HOURS
                load_def = cfg.base_load_kw * SLOT_DURATION_HOURS

            # Mode semantics (grid/discharge policy):
            #   charge  (1) — grid charging allowed: top the battery up to the
            #                max AC rate beyond what solar already put in.
            #   discharge(-1) — battery may discharge to cover the load.
            #   idle    (0) — no grid charge, no discharge; grid covers load.
            e_grid_kwh = 0.0
            if mode == 1:
                grid_charge_ac = max(
                    0.0,
                    min(rate_ac, (soc_max_kwh - e_soc) / cfg.charge_efficiency)
                    - solar_charge_ac,
                )
                e_soc += grid_charge_ac * cfg.charge_efficiency
                e_grid_kwh = grid_charge_ac + load_def
            elif mode == -1:
                draw_ac = min(
                    load_def,
                    max(0.0, (e_soc - soc_min_kwh) / cfg.discharge_efficiency),
                    cfg.max_discharge_kw * SLOT_DURATION_HOURS,
                )
                e_soc -= draw_ac * cfg.discharge_efficiency
                e_cycled += draw_ac
                e_grid_kwh = max(0.0, load_def - draw_ac * cfg.discharge_efficiency)
            else:
                e_grid_kwh = load_def

            e_soc = max(e_soc - cfg.idle_power_kw * SLOT_DURATION_HOURS, 0.0)
            emaldo_cost += e_bp * e_grid_kwh - e_sp * e_export_kwh
            # Decomposed emaldo subcosts.
            e_ie, e_it, e_itx, e_ic = buy_decomp[s]
            e_ee, e_etx, e_ec = sell_decomp[s]
            e_import_total_kwh += e_grid_kwh
            e_export_total_kwh += e_export_kwh
            e_import_energy += e_ie * e_grid_kwh
            e_import_transfer += e_it * e_grid_kwh
            e_import_tax += e_itx * e_grid_kwh
            e_import_commission += e_ic * e_grid_kwh
            e_export_energy += e_ee * e_export_kwh
            e_export_commission += e_ec * e_export_kwh

    # F1: battery wear is a real cost of every discharge kWh.  Report net
    # savings (gross minus wear) so the headline number is honest; the
    # plan-cost sensors follow suit (baseline_cost - net_profit nets wear
    # in).  The cost-breakdown attributes expose the grid and wear
    # components separately for dashboards.
    # Emaldo's plan is netted the same way so the benchmark compares like
    # with like (its schedule also cycles the battery).
    wear_total = cfg.wear_cost_per_kwh * cycled_kwh
    gross_profit = baseline_cost - actual_cost  # positive = savings vs no battery
    emaldo_wear_total = cfg.wear_cost_per_kwh * e_cycled
    emaldo_grid_cost = emaldo_cost  # pre-wear grid cost (net of export revenue)
    emaldo_cost += emaldo_wear_total  # wear is a real cost, netted like the optimizer sensor

    # Baseline gross import cost and net export revenue (F1 breakdown).
    baseline_import_cost = (
        bl_import_energy + bl_import_transfer + bl_import_tax + bl_import_commission
    )
    baseline_export_revenue = bl_export_energy - bl_export_commission

    trace: dict | None = None
    if not _probe:
        trace = {
            "initial_soc_pct": initial_soc_pct,
            "soc_floor_target_pct": cfg.soc_floor_target_pct,
            "case_a_floor": round(case_a_floor, 6),
            "solar_regime_engaged": solar_regime_engaged,
            "future_min_buy": future_min_buy,
            "refill_fraction": round(refill_fraction, 4),
            "solar_full_recharge": solar_full_recharge,
            "first_solar_slot": first_solar_slot,
            "initial_usable_kwh": round(initial_usable_kwh, 3),
            "post_solar_usable_kwh": round(post_solar_usable_kwh, 3),
            "total_discharge_budget": round(total_discharge_budget, 3),
            "night_reserve_kwh": round(night_reserve_kwh, 3),
            "n_profitable_discharge": len(profitable_discharge),
            "n_profitable_charge": len(profitable_charge),
            "mode": "split" if solar_full_recharge else "combined",
            "night_drain_applied": night_drain_plan is not None,
            "grid_charge_needed": round(grid_charge_needed, 3),
            # Only populated when the option is on. At the 0.0 default
            # _case_b_grid_charge returns the plain legacy headroom, which has
            # no solar term at all — publishing that under a key called "solar
            # ceiling" would be a lie for every user who never opted in.
            "grid_charge_needed_solar_ceiling": (
                round(
                    _case_b_grid_charge(
                        cfg, soc_max_kwh, current_soc_kwh,
                        available_soc, solar_confidence_ratio,
                    ),
                    3,
                )
                if float(cfg.grid_charge_solar_aware or 0.0) > 0.0
                else None
            ),
            "solar_confidence_ratio": (
                None if solar_confidence_ratio is None else round(float(solar_confidence_ratio), 4)
            ),
            # Issue #32: two-tier Case A floor and the proportional hedge.
            "case_a_floor_tier1": (
                None if case_a_floor_tier1 is None else round(case_a_floor_tier1, 6)
            ),
            "tier1_refill_kwh": round(tier1_refill_kwh, 3),
            "tier1_discharge_kwh": round(tier1_used, 3),
            "n_tier1_discharge": len(tier1_set),
            "hedge_value_kwh": (
                None if hedge_value_kwh is None else round(hedge_value_kwh, 3)
            ),
        }
        if night_drain_plan is not None and initial_soc_pct is not None:
            trace["edge_pct"] = edge_pct
            trace["excess_kwh"] = round(excess_kwh, 3)

    result_emaldo_modes = (
        [SLOT_IDLE] * n if emaldo_modes is None else emaldo_modes
    )
    result = OptimizationResult(
        slots=result_slots,
        total_profit=gross_profit,
        baseline_cost=baseline_cost,
        emaldo_cost=emaldo_cost,
        emaldo_modes=result_emaldo_modes,
        emaldo_grid_cost=emaldo_grid_cost,
        emaldo_wear_total=emaldo_wear_total,
        emaldo_cycled_kwh=e_cycled,
        charge_slots=n_charge,
        discharge_slots=n_discharge,
        idle_slots=n_idle,
        safeguard_slots=sorted(safeguard_slots),
        cycled_kwh=cycled_kwh,
        wear_cost_total=wear_total,
        net_profit=gross_profit - wear_total,
        remaining_slots=n - start_slot,
        baseline_import_kwh=baseline_import_kwh,
        baseline_export_kwh=baseline_export_kwh,
        baseline_import_cost=baseline_import_cost,
        baseline_export_revenue=baseline_export_revenue,
        baseline_import_energy=bl_import_energy,
        baseline_import_transfer=bl_import_transfer,
        baseline_import_tax=bl_import_tax,
        baseline_import_commission=bl_import_commission,
        baseline_export_energy=bl_export_energy,
        baseline_export_commission=bl_export_commission,
        grid_import_kwh=grid_import_kwh,
        grid_export_kwh=grid_export_kwh,
        grid_energy=g_import_energy,
        grid_transfer=g_import_transfer,
        grid_tax=g_import_tax,
        grid_commission=g_import_commission,
        grid_export_energy=g_export_energy,
        grid_export_commission=g_export_commission,
        emaldo_import_kwh=e_import_total_kwh,
        emaldo_export_kwh=e_export_total_kwh,
        emaldo_import_energy=e_import_energy,
        emaldo_import_transfer=e_import_transfer,
        emaldo_import_tax=e_import_tax,
        emaldo_import_commission=e_import_commission,
        emaldo_export_energy=e_export_energy,
        emaldo_export_commission=e_export_commission,
        trace=trace,
    )

    result.thirdparty_pv_slots = pv_flags

    # ── Forced (manual) sell: battery-only peak arbitrage ──
    # The guard is `enable_forced_sell and not _probe`, and BOTH halves do
    # real work -- they are not two spellings of the same thing (B2):
    #
    #   enable_forced_sell=False  -- passed by _forced_sell_tail_cost, the
    #       tail re-plan inside the gate.  That is the recursion guard for the
    #       gate's own two runs: neither re-plans a sale, so the gate cannot
    #       re-enter itself.
    #
    #   not _probe               -- a SEPARATE guard on the probe path.
    #       _probe_result (called from _find_plateau_edge and
    #       _build_night_drain_plan) runs optimize() with _probe=True and
    #       enable_forced_sell left at its default True.  Without `not _probe`
    #       those probes would plan a sale, and:
    #         * _find_plateau_edge reads total_profit, which would then carry
    #           the sale revenue and corrupt the plateau edge;
    #         * _build_night_drain_plan reads probe slot ACTIONS, where a
    #           "force_sell" entry silently shrinks the night-drain window.
    #       Dropping `not _probe` also deepens planner recursion 2 -> 3 and
    #       breaks test_tail_replan_does_not_deepen_planner_recursion, so it
    #       is not available as a "simplification" -- the probe has to stay
    #       clean.
    #
    # Measured marginal effect of the `not _probe` half, over the 1500-plan
    # differential space at 96: 1480 plans identical, 20 changed, the guard
    # winning +68.449 SEK net (reviewer measured 35 plans / +51.22 at the gate
    # commit 308fd7a, before the guard fix and B3-B6).  Kept, and reported here
    # rather than smuggled in under a recursion-guard label.
    sell_plan: dict[int, tuple[float, str]] = {}
    gate_margin = 0.0
    if enable_forced_sell and not _probe:
        sell_plan = _plan_forced_sell_slots(
            cfg,
            buy_prices,
            sell_prices,
            result_slots,
            start_slot,
            cfg.round_trip_factor,
            total_slots=n,
        )
        # D1: the closed-form c_ref gate inside the planner only nominates
        # candidates now.  The decision re-plans the tail of the day from the
        # SoC the window leaves behind, and keeps the sale only when that is
        # strictly cheaper than keeping the energy -- which is the one thing
        # "cheapest forward buy" cannot see.
        sell_plan, gate_margin = _gate_forced_sell_plan(
            cfg,
            buy_prices,
            sell_prices,
            solar_15min,
            result_slots,
            sell_plan,
            enable_pv_strategy=enable_pv_strategy,
            emaldo_modes=emaldo_modes,
            case_a_floor=case_a_floor,
            solar_regime_engaged=solar_regime_engaged,
            future_min_buy=future_min_buy,
            future_grid_charge_needed=future_grid_charge_needed,
            solar_confidence_ratio=solar_confidence_ratio,
            total_slots=n,
        )
    if sell_plan:
        sell_slots = sorted(sell_plan)
        result.sell_slots = sell_slots
        result.sell_target_kwh = sum(
            kwh for kwh, tier in sell_plan.values() if tier == "battery"
        )
        c_ref_idx = min(
            (c for c in range(sell_slots[-1] + 1, n)),
            key=lambda c: buy_prices[c],
            default=None,
        )
        day1_sell_revenue = 0.0
        day1_sell_profit = 0.0
        day1_sell_target = 0.0
        all_day1 = all(s < SLOTS_PER_DAY for s in sell_plan)
        for s, (kwh, _tier) in sell_plan.items():
            result_slots[s].action = "force_sell"
            result_slots[s].slot_value = SLOT_IDLE  # device idles/exports
            result_slots[s].sell_kwh = kwh
            result_slots[s].sell_source = "battery"
            result.sell_revenue += sell_prices[s] * kwh
            # sell_* accumulate onto the result after construction, so the
            # day-1 snapshot has to be extended here too (issue #25).
            if day1_totals is not None and s < SLOTS_PER_DAY:
                day1_sell_revenue += sell_prices[s] * kwh
                if _tier == "battery":
                    day1_sell_target += kwh
        # B4: the published ``sell_profit`` is the gate's own margin
        # (``cost_keeping - cost_selling``), so the number the sensor reports
        # cannot disagree in sign with the decision that produced this plan.
        # The gate only ever keeps a window it prices as net-positive, so a
        # kept sale always ships a positive number and a refused one ships 0
        # (the window is empty and this block does not run).
        result.sell_profit = gate_margin
        if day1_totals is not None:
            if all_day1:
                day1_sell_profit = gate_margin
            elif c_ref_idx is not None:
                # Cross-day window: the margin is a whole-window figure and
                # cannot be split by day without re-running the gate per day.
                # The day-1 slice keeps the c_ref closed form -- known gap.
                # This is the partitionable shape: today + tomorrow must
                # reconstruct the continuous total, so the day-1 slice cannot
                # simply be the whole margin (that would put zero on day 2,
                # which is the exact failure mode the day-split test exists
                # to catch). The valuation basis differs from the published
                # whole-window sell_profit by construction, not by error.
                c_ref = buy_prices[c_ref_idx]
                day1_sell_profit = sum(
                    ((sell_prices[s] - cfg.wear_cost_per_kwh)
                     * cfg.round_trip_factor - c_ref)
                    * result_slots[s].sell_kwh
                    for s in sell_plan if s < SLOTS_PER_DAY
                )
        # The sale moved energy out of the battery, so the trajectory has to
        # follow from the first sell slot onward — see
        # _correct_soc_for_forced_sell.  This runs AFTER OptimizationResult
        # was built and works because ``result`` holds this very slot list
        # BY REFERENCE: the in-place correction shows up in result.slots,
        # but every total computed during construction (day1_totals, the
        # trace, the emaldo simulation inputs) saw the PRE-correction
        # values.  Correct, and load-bearing — do not reorder.
        _correct_soc_for_forced_sell(result_slots, sell_plan, cfg)
        charge_plan = _plan_forced_sell_charge(
            cfg,
            buy_prices,
            sell_prices,
            sell_plan,
            start_slot,
            current_soc_kwh,
            cfg.round_trip_factor,
        )
        for s in charge_plan:
            result_slots[s].action = "charge"
            result_slots[s].slot_value = charge_target
        _LOGGER.info(
            "Forced sell planned: slots=%s battery=%.1f kWh "
            "revenue=%.3f€ profit=%.3f€",
            sell_slots,
            result.sell_target_kwh,
            result.sell_revenue,
            result.sell_profit,
        )
        if day1_totals is not None:
            day1_totals["sell_revenue"] = day1_sell_revenue
            day1_totals["sell_profit"] = day1_sell_profit
            day1_totals["sell_target_kwh"] = day1_sell_target

    # Attached last so the snapshot covers the forced-sell totals that are
    # accumulated onto the result after construction (issue #25).
    result.day1_totals = day1_totals

    _LOGGER.info(
        "Optimization complete: savings=%.4f€ (baseline=%.4f, actual=%.4f, emaldo=%.4f), "
        "charge=%d (%d safeguard), discharge=%d, idle=%d slots",
        result.total_profit, baseline_cost, actual_cost, emaldo_cost,
        n_charge, len(safeguard_slots), n_discharge, n_idle,
    )

    return result
