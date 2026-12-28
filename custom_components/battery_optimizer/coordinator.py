"""Data coordinator for Battery Optimizer.

Gathers data from Nordpool, Solcast, and battery sensors, runs the optimizer,
and pushes the resulting schedule to the Emaldo integration.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math
import os
from typing import Any

from homeassistant.util import dt as dt_util

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    DOMAIN,
    EMALDO_DOMAIN,
    SLOT_NO_OVERRIDE,
    SLOT_IDLE,
    SUBENTRY_TYPE_RULE,
    SUBENTRY_TYPE_DEVICE,
    SLOTS_PER_DAY,
    SLOT_DURATION_HOURS,
    MIDNIGHT_CHECKPOINT,
    CONF_SPOT_SENSOR,
    CONF_SOLCAST_TODAY,
    CONF_SOLCAST_TOMORROW,
    CONF_VAT_MULTIPLIER,
    CONF_TRANSFER_FEE_BUY,
    CONF_SALES_COMMISSION,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_MAX_CHARGE_KW,
    CONF_MAX_DISCHARGE_KW,
    CONF_CHARGE_EFFICIENCY,
    CONF_DISCHARGE_EFFICIENCY,
    CONF_SOC_MIN,
    CONF_SOC_MAX,
    CONF_BATTERY_RANGE_LOW_MARKER,
    CONF_RESERVED_BOTTOM_KWH,
    CONF_RESERVED_TOP_KWH,
    CONF_BASE_LOAD_KW,
    CONF_BATTERY_WEAR_COST,
    CONF_IDLE_POWER_KW,
    CONF_ENABLE_SOC_SAFEGUARD,
    CONF_SOC_RECOVERY_BUFFER,
    DEFAULT_ENABLE_SOC_SAFEGUARD,
    DEFAULT_SOC_RECOVERY_BUFFER_PCT,
    DEFAULT_VAT_MULTIPLIER,
    DEFAULT_TRANSFER_FEE_BUY,
    DEFAULT_MAX_CHARGE_KW,
    DEFAULT_MAX_DISCHARGE_KW,
    LOW_SOC_RERUN_MARGIN_PCT,
    LOW_SOC_RERUN_THROTTLE_MIN,
    IDLE_GAP_RERUN_THROTTLE_MIN,
    SOC_DIVERGENCE_RERUN_THRESHOLD_PCT,
    SOC_DIVERGENCE_RERUN_THROTTLE_MIN,
    CONF_IDLE_STRATEGY,
    CONF_PRICE_SOURCE,
    PRICE_SOURCE_EMALDO,
    CONF_SOC_GUARD_INTERVAL,
    CONF_OPTIMIZER_INTERVAL,
    CONF_EMALDO_ENTRY_ID,
    CONF_AUTO_BASE_LOAD,
    CONF_LOAD_ENERGY_SENSOR,
    CONF_ENABLE_PV_STRATEGY,
    CONF_SOLAR_SELL_MIN_FORECAST_KWH,
    CONF_ENABLE_EMALDO_CONTROL,
    CONF_SOLAR_FORECAST_MODE,
    CONF_SOLAR_FORECAST_SOURCE,
    CONF_SOLAR_FORECAST_SCALE,
    CONF_GRID_CHARGE_SOLAR_AWARE,
    CONF_SOLAR_ACTUAL_SENSOR,
    CONF_GRID_IMPORT_SENSOR,
    CONF_GRID_EXPORT_SENSOR,
    CONF_BATTERY_IN_SENSOR,
    CONF_BATTERY_OUT_SENSOR,
    CONF_BATTERY_INVESTMENT,
    CONF_GRID_REWARDS_SENSOR,
    CONF_RULE_RETENTION_DAYS,
    CONF_PRECHARGE_ENABLED,
    CONF_PRECHARGE_SAFETY_SOC,
    CONF_PRECHARGE_PRICE_CEILING,
    CONF_PRECHARGE_MAX_KWH_FRAC,
    CONF_PRECHARGE_LOW_SOLAR_FRAC,
    CONF_PRECHARGE_REQUIRE_LOW_SOLAR,
    CONF_PRECHARGE_HORIZON_DAYS,
    CONF_PRECHARGE_PUBLISH_HOUR,
    DEFAULT_PRECHARGE_ENABLED,
    DEFAULT_PRECHARGE_SAFETY_SOC,
    DEFAULT_PRECHARGE_PRICE_CEILING,
    DEFAULT_PRECHARGE_MAX_KWH_FRAC,
    DEFAULT_PRECHARGE_LOW_SOLAR_FRAC,
    DEFAULT_PRECHARGE_REQUIRE_LOW_SOLAR,
    DEFAULT_PRECHARGE_HORIZON_DAYS,
    DEFAULT_PRECHARGE_PUBLISH_HOUR,
    CONF_CHEAP_CHARGE_ENABLED,
    CONF_CHEAP_CHARGE_PRICE_THRESHOLD,
    CONF_CHEAP_CHARGE_ONLY_WHEN_TOMORROW_UNKNOWN,
    DEFAULT_CHEAP_CHARGE_ENABLED,
    DEFAULT_CHEAP_CHARGE_THRESHOLD_FRACTION,
    DEFAULT_CHEAP_CHARGE_ONLY_WHEN_TOMORROW_UNKNOWN,
    CHEAP_CHARGE_MIN_NEED_KWH,
    NORD_POOL_PUBLISH_TZ,
    NORD_POOL_PUBLISH_HOUR,
    PUBLISH_CUTOFF_SLOT,    SOLAR_FORECAST_P10, SOLAR_FORECAST_P50,
    SOLAR_SOURCE_EMALDO,
    DEFAULT_AUTO_BASE_LOAD,
    DEFAULT_LOAD_ENERGY_SENSOR,
    DEFAULT_ENABLE_PV_STRATEGY,
    DEFAULT_ENABLE_EMALDO_CONTROL,
    DEFAULT_SOLAR_SELL_MIN_FORECAST_KWH,
    DEFAULT_SOLAR_FORECAST_MODE,
    DEFAULT_SOLAR_FORECAST_SOURCE,
    DEFAULT_SOLAR_FORECAST_SCALE,
    DEFAULT_GRID_CHARGE_SOLAR_AWARE,
    DEFAULT_GRID_IMPORT_SENSOR,
    DEFAULT_GRID_EXPORT_SENSOR,
    DEFAULT_BATTERY_IN_SENSOR,
    DEFAULT_BATTERY_OUT_SENSOR,
    DEFAULT_GRID_REWARDS_SENSOR,
    PAYBACK_RATE_DAYS,
    DEFAULT_RULE_RETENTION_DAYS,
    DEFAULT_BASE_LOAD_KW,
    DEFAULT_IDLE_STRATEGY,
    DEFAULT_SOC_GUARD_INTERVAL,
    DEFAULT_SOC_MAX,
    DEFAULT_OPTIMIZER_INTERVAL,
    IDLE_FULL_CONTROL,
    IDLE_SOLAR_GUARD,
    IDLE_SMART_OVERRIDE,
    CONF_FORCED_SELL_ENABLED,
    CONF_FORCED_SELL_MAX_KWH_PD,
    CONF_FORCED_SELL_MIN_PROFIT,
    CONF_FORCED_SELL_MIN_PRICE,
    DEFAULT_FORCED_SELL_ENABLED,
    DEFAULT_FORCED_SELL_MAX_KWH_PD,
    DEFAULT_FORCED_SELL_MIN_PROFIT,
    DEFAULT_FORCED_SELL_MIN_PRICE,
    CONF_STALE_PUSH_RETRY_COUNT,
    DEFAULT_STALE_PUSH_RETRY_COUNT,
    STALE_PUSH_RETRY_BACKOFF_S,
    PUSH_FAIL_REASSERT_WINDOW_S,
    PUSH_SETTLE_S,
    ENFORCEMENT_REASSERT_MIN_S,
    ACCURACY_REASSERT_COOLDOWN_S,
    ACCURACY_REASSERT_SHORTFALL_KWH,
    ACCURACY_REASSERT_RATIO,
    ENFORCEMENT_CHECK_SETTLE_S,
    ENFORCEMENT_REPUSH_MIN_S,
    CONF_ENABLE_PV_CUT_WHEN_FULL,
    CONF_PV_CUT_RESUME_SOC,
    DEFAULT_ENABLE_PV_CUT_WHEN_FULL,
    DEFAULT_PV_CUT_RESUME_SOC,
    CONF_CURRENCY,
)
from homeassistant.helpers import issue_registry as ir

from .emaldo_solar import emaldo_solar_day
from .money import (
    ORIGIN_LITERALS,
    currency_source,
    locale_money,
    should_warn_mismatch,
    unreviewed_fields,
)
from .optimizer import (
    BatteryConfig,
    OptimizationResult,
    SlotPlan,
    compute_prices,
    compute_solar_confidence_ratio,
    interpolate_solar_to_15min,
    optimize,
    speculative_precharge_slots,
    cheap_charge_slots,
    _simulate_soc_trajectory,
    _soc_to_charge_target,
)
from .rules import (
    UserRule,
    rule_from_data,
    rule_title,
    expand_day,
    expired_rule_ids,
    mask_plan,
    LEVEL_DEFAULT,
    SlotWinner,
)
from .solar_scale import resolve_solar_scale
from .solar_regime import default_state as solar_regime_default_state
from .solar_regime import deserialize as solar_regime_deserialize
from .solar_regime import update_regime
from .solar_actual import (
    counter_delta_kwh,
    normalize_to_kwh,
    reset_delta_usable,
    resolve_solar_source,
)
from .cost_history import (
    battery_saving,
    local_slot_index,
    savings_over_days,
    slot_cost,
    prune_history,
    today_records,
    day_totals,
)
from .runtime_state import prune_plan_slots, rebuild_runtime, serialize_runtime
from .plan_export import render_analysis
from . import push_state
from . import marker_io
from . import sale_state
from .battery_range import (
    MARKER_MIN,
    clamp_marker_to_high,
    effective_soc_band,
    resolve_low_marker,
)

_LOGGER = logging.getLogger(__name__)

# Issue #23: the restart marker has three states, not two.  "No marker" means
# nothing is owed, so the one-shot restore guard may latch.  A marker that
# exists but cannot be parsed means we do not know, and latching on that would
# disable the safety net for the rest of the session - the very failure this
# marker exists to survive, since its own write can be cut short by a power cut.
# Collapsing the two (a bare None for any read error) did exactly that.
_SELL_BACK_MARKER_UNREADABLE = object()

# The restore holds _forced_sell_lock across its service call, so a wedged
# switch.turn_off would stall the first optimizer run and every forced-sell
# tick queued behind it, with no diagnostic.  Bounded so the attempt fails
# loudly and the next tick retries.
_SELL_BACK_RESTORE_TIMEOUT_S = 30

# The forced-sell stop holds _forced_sell_lock across its own switch.turn_off,
# and the sell-back-to-grid restore runs only AFTER that call returns, so an
# unbounded stop wedges the lock and strands the restore permanently.  Bounded
# for the same reason, and on a timeout the restore below still runs.
_MANUAL_SELLING_STOP_TIMEOUT_S = 30

# Issue #23: switch.turn_on does NOT raise when Emaldo refuses to start the
# sale - the reporter measured Manual selling reading back off for three
# minutes with no export - so a start that silently failed cannot be told
# from a sale that finished itself unless the running state was observed.
# Seconds, not ticks: turn_on is a blocking verified write, so a sale that is
# going to run reads on within a second or two.  A seconds grace therefore
# covers exactly the case that needs it - the optimizer run tail re-entering
# this path seconds after the 5-min tick issued the start - while a tick-count
# grace would add a whole extra 5-min interval to every window, most of a
# single-slot (15 min) window.
_MANUAL_SELLING_START_GRACE_S = 90
# turn_on attempts allowed per window.  More than one because a refusal can
# be transient; bounded because retrying a switch that keeps refusing buys
# nothing and spends the window.
_MANUAL_SELLING_MAX_START_ATTEMPTS = 3

# Payload written over a forced-sell marker that could not be deleted.  It
# parses as a marker - so the file is never "unreadable" - but its EMPTY
# window means "nothing to restore": a real marker always carries the
# window the sale was started for, and the start path refuses an empty
# window before it writes one.  The reconcile recognises it and decides
# nothing, so a permanently undeletable file is not re-decided on every
# boot, while a transient deletion failure is still retried (the next
# clear attempt removes the file for real).
_QUARANTINED_SALE_MARKER: dict[str, Any] = {
    "started_at": "1970-01-01T00:00:00+00:00",
    "window_end": "1970-01-01T00:00:00+00:00",
    "served_date": "1970-01-01",
    "served_window": [],
}


def _stage_sell_target_kwh(target_kwh: float) -> float:
    """Round a planned forced-sell target DOWN to a whole kWh, or refuse it.

    ``ha-emaldo``'s ``EmaldoManualSellingSwitch._current_target()`` applies
    ``int(round(...))`` to whatever the optimizer stages, so the staged
    number is an upper bound on what the device will export, never a lower
    one. Issue #23 comment 6065753666: 1.55 kWh of plan became 2 kWh, the
    device exported at 9 kW until SoC reached 13 percent against a 15
    percent floor, and the next run bought ~1 kWh back at 2.43 SEK/kWh.

    One rule, applied in both directions:

    - Staging MORE than the plan says is left is always the wrong error,
      so the target is floored. The ``1e-9`` keeps an already-whole number
      that arrived as ``1.9999999999999998`` from binary float arithmetic
      rounding to itself instead of down by one.
    - ``max(1, floor(x))`` would fix the overshoot by rounding UP, which
      is the same defect in the other direction: at 0.6 kWh of plan it
      would stage 1 kWh and overshoot by 0.4. A remainder below one whole
      kWh is therefore refused rather than rounded, and the caller treats
      0.0 as "do not open a sale".

    Returns the kWh to stage: a whole number in ``[1, target_kwh]``, or
    0.0 when the plan cannot be honoured without overshooting.
    """
    if target_kwh <= 0.0:
        return 0.0
    whole = math.floor(target_kwh + 1e-9)
    return whole if whole >= 1.0 else 0.0


def _current_slot_index() -> int:
    """Return the current 15-minute slot index (0-95)."""
    now = dt_util.now()
    return (now.hour * 60 + now.minute) // 15


def _action_to_mode(action: str) -> int:
    """Convert optimizer action string to numeric mode (1=charge, -1=discharge, 0=idle)."""
    if action in ("charge", "charge_floor"):
        return 1
    if action == "discharge":
        return -1
    if action == "force_sell":
        return SLOT_IDLE  # sold slots push as idle; device exports itself
    return 0


# OptimizationResult fields that accumulate over slots and therefore need a
# per-day split (issue #25).  Day 1 comes from the snapshot optimize() captured
# when the horizon crossed SLOTS_PER_DAY; day 2 is the continuous total minus
# that snapshot, so day1 + day2 == continuous for every field listed here.
# When a field is absent from the snapshot its loop never crossed the boundary
# (single-day run, or an Emaldo plan that stopped early) and the whole value
# belongs to day 1.
_SPLIT_SCALAR_FIELDS: tuple[str, ...] = (
    # 42 fields the old bare-constructor default, now split per day
    "total_profit",
    "baseline_cost",
    "emaldo_cost",
    "emaldo_grid_cost",
    "emaldo_wear_total",
    "emaldo_cycled_kwh",
    "charge_slots",
    "discharge_slots",
    "idle_slots",
    "cycled_kwh",
    "wear_cost_total",
    "net_profit",
    "remaining_slots",
    "baseline_import_kwh",
    "baseline_export_kwh",
    "baseline_import_cost",
    "baseline_export_revenue",
    "baseline_import_energy",
    "baseline_import_transfer",
    "baseline_import_tax",
    "baseline_import_commission",
    "baseline_export_energy",
    "baseline_export_commission",
    "grid_import_kwh",
    "grid_export_kwh",
    "grid_energy",
    "grid_transfer",
    "grid_tax",
    "grid_commission",
    "grid_export_energy",
    "grid_export_commission",
    "emaldo_import_kwh",
    "emaldo_export_kwh",
    "emaldo_import_energy",
    "emaldo_import_transfer",
    "emaldo_import_tax",
    "emaldo_import_commission",
    "emaldo_export_energy",
    "emaldo_export_commission",
    "sell_target_kwh",
    "sell_revenue",
    "sell_profit",
)
# Fields deliberately left unsplit: slots, emaldo_modes, thirdparty_pv_slots,
# safeguard_slots and sell_slots are sliced per day above; reason is prose, and
# the caller sets it on today only; trace is a run-level debug dict that is not
# a per-day quantity, so today keeps it (unchanged) and tomorrow stays None.


def _split_result_by_day(result: OptimizationResult) -> tuple[OptimizationResult, OptimizationResult]:
    def split_slots(offset: int) -> list[SlotPlan]:
        return [
            replace(slot, index=slot.index - offset)
            for slot in result.slots[offset:offset + SLOTS_PER_DAY]
        ]

    snapshot = result.day1_totals or {}
    day1: dict = {}
    day2: dict = {}
    for field_name in _SPLIT_SCALAR_FIELDS:
        total = getattr(result, field_name)
        first = snapshot.get(field_name)
        if first is None:
            day1[field_name] = total
            day2[field_name] = 0 if isinstance(total, int) else 0.0
        else:
            day1[field_name] = first
            day2[field_name] = total - first

    today = replace(
        result,
        slots=split_slots(0),
        emaldo_modes=result.emaldo_modes[:SLOTS_PER_DAY],
        thirdparty_pv_slots=result.thirdparty_pv_slots[:SLOTS_PER_DAY],
        safeguard_slots=[
            slot for slot in result.safeguard_slots if slot < SLOTS_PER_DAY
        ],
        sell_slots=[slot for slot in result.sell_slots if slot < SLOTS_PER_DAY],
        day1_totals=None,
        **day1,
    )
    tomorrow = OptimizationResult(
        slots=split_slots(SLOTS_PER_DAY),
        emaldo_modes=result.emaldo_modes[SLOTS_PER_DAY:],
        thirdparty_pv_slots=result.thirdparty_pv_slots[SLOTS_PER_DAY:],
        safeguard_slots=[
            slot - SLOTS_PER_DAY
            for slot in result.safeguard_slots
            if slot >= SLOTS_PER_DAY
        ],
        sell_slots=[
            slot - SLOTS_PER_DAY
            for slot in result.sell_slots
            if slot >= SLOTS_PER_DAY
        ],
        **day2,
    )
    return today, tomorrow


def _write_json(path: str, data: dict) -> None:
    """Synchronous JSON write (executor-safe)."""
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


_MANIFEST_PATH = os.path.join(os.path.dirname(__file__), "manifest.json")
try:
    with open(_MANIFEST_PATH, encoding="utf-8") as _fh:
        _INTEGRATION_VERSION = json.load(_fh).get("version", "unknown")
except (OSError, ValueError):
    _INTEGRATION_VERSION = "unknown"


def _config_snapshot(cfg) -> dict:
    """Plain-dict snapshot of the BatteryConfig in effect for a run."""
    import dataclasses

    snap = dataclasses.asdict(cfg)
    snap.pop("enable_soc_safeguard", None)  # already reflected by floor target
    return snap


def emaldo_feed_staleness(
    start_date: str | None,
    today_slots: int,
    expected_slots: int,
    today: date,
) -> str | None:
    """Return why the Emaldo price feed looks stale, or None when it looks current.

    The vendor exposes no price-publication timestamp, so the only honest signals
    are the schedule window's own start date and how many of today's slots it
    carries (issue #43).  A missing or unparseable ``start_date`` is NOT treated as
    stale: older ha-emaldo builds do not expose it, and absence must not raise a
    repair issue on a healthy install.
    """
    if today_slots < expected_slots:
        return "short_window"
    if not start_date:
        return None
    try:
        window_start = date.fromisoformat(str(start_date)[:10])
    except (TypeError, ValueError):
        return None
    if window_start != today:
        return "window_not_current"
    return None


class BatteryOptimizerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator that runs the battery optimizer on schedule.

    Triggers:
    - Nordpool sensor publishes tomorrow's prices (state change)
    - Fixed checkpoint times (00:01, 02:00, 06:00, 14:15, 18:00, 22:00)
    - Manual service call
    """

    config_entry: ConfigEntry
    # Class-level default (the historical EUR/Finland values) so an instance
    # built without __init__ still resolves money fallbacks; __init__ always
    # overwrites it with the install's real locale.
    _locale = locale_money(
        override="", ha_currency="EUR", time_zone="Europe/Helsinki", country="FI"
    )    # Entity id of the Manual selling switch the RUNNING sale was started
    # on.  Class-level default so an instance built without __init__ (the
    # unit tests do) still has the attribute: the Emaldo entity resolution
    # is deliberately NOT cached, so a read-back that re-resolved it could
    # land on a DIFFERENT switch and report a state the sale does not have.
    _manual_selling_switch_id_cached: str | None = None

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=None,  # No automatic polling — event-driven
        )
        self._entry = entry
        self._unsub_listeners: list[CALLBACK_TYPE] = []
        self._last_rule_sweep_day: date | None = None
        self._unsub_ha_started: CALLBACK_TYPE | None = None
        self._unsub_startup: CALLBACK_TYPE | None = None
        self._startup_attempts: int = 0
        self._startup_retry_delay_s: int = self._STARTUP_RETRY_DELAY_S
        self._startup_stopped: bool = False
        self._startup_failed_runs: int = 0
        self._last_result: OptimizationResult | None = None
        self._last_result_tomorrow: OptimizationResult | None = None
        self._last_run: datetime | None = None
        self._last_push_at: datetime | None = None
        self._last_push_ok_at: datetime | None = None
        self._last_push_overrides: int | None = None
        self._last_sent_slots: list[int] | None = None
        self._push_fail_streak: int = 0
        self._last_push_fail_at: datetime | None = None
        # Issue #36 thresholds (instance attributes so tests can tighten them).
        self._enforcement_reassert_min_s = ENFORCEMENT_REASSERT_MIN_S
        self._accuracy_reassert_shortfall_kwh = ACCURACY_REASSERT_SHORTFALL_KWH
        self._accuracy_reassert_ratio = ACCURACY_REASSERT_RATIO
        self._accuracy_reassert_cooldown_s = ACCURACY_REASSERT_COOLDOWN_S
        self._last_plan_accuracy_for_reassert: dict | None = None
        self._last_reassert_reason: str | None = None
        # Device read-back of the pushed override (issue #36).
        self._enforcement_confirmed_at: datetime | None = None
        self._enforcement_lost_at: datetime | None = None
        self._enforcement_repush_count: int = 0
        self._last_enforcement_repush_at: datetime | None = None
        # Issue #23: when the optimizer last ATTEMPTED a run, which is not the
        # same as _last_run.  _last_run only advances when a run produced a new
        # plan, and during an evening peak a plan that is being followed is
        # skipped by _should_reoptimize (SoC deviation within tolerance) — so
        # _last_run can stay hours old while everything is perfectly healthy.
        # The forced-sell age gate reads this instead; see _evaluate_forced_sell.
        self._last_optimizer_attempt: datetime | None = None
        self._last_reason: str = ""
        self._last_sources: list[str] | None = None
        self._last_user_winners: list[SlotWinner] | None = None
        self._last_pv_sources: list[str] | None = None
        self._last_sources_tomorrow: list[str] | None = None
        self._last_user_winners_tomorrow: list[SlotWinner] | None = None
        self._last_pv_sources_tomorrow: list[str] | None = None
        # Issue #42: last band-clamp warning, so it is logged once per
        # configuration rather than on every BatteryConfig build.
        self._band_clamp_warning: str | None = None
        # Issue #42: last low-marker clamp warning, so the resolver logs once
        # per marker conflict instead of on every push.
        self._low_marker_clamp_warning: str | None = None
        self._activated_time: str | None = None
        # SoC Guard state
        self._unsub_guard: CALLBACK_TYPE | None = None
        self._current_guard_marker: int | None = None
        # Manual selling (forced sell) actuator state
        self._manual_selling_active: bool = False
        # Issue #23 cause B: Emaldo refuses Manual selling while Sell back to
        # grid is off, so the window exports nothing.  True once we turned it
        # on, so the stop path knows to turn it off again; None = never
        # touched, False = already on and therefore the user's.
        self._sell_back_to_grid_saved: bool | None = None
        # Issue #23: identity of the window whose sale this session already
        # served, as (date, tuple(sell_slots)).  Emaldo stops a manual sale by
        # ITSELF once the staged target has been exported (measured: 4 kWh over
        # 18:30-19:00 finished itself at 18:54), so self-completion is the normal
        # path, not an edge case.  Clearing _manual_selling_active on its own
        # would let the next tick re-enter the start path and open a SECOND sale
        # for the same window — a double export.  This key is what separates
        # "a sale for this window is running" from "this window is already
        # served", and it resets by value: a different date or a different
        # window is a different key, so the next window is servable again.
        self._manual_selling_served: tuple[date, tuple[int, ...]] | None = None
        # Issue #23: True once the manual-selling switch has been seen ON, i.e.
        # the sale is provably running rather than merely requested.  A refused
        # start leaves the switch off, and "the switch reads off" alone cannot
        # tell that apart from a sale that ended itself - the difference between
        # a served window and a silently lost one.
        self._manual_selling_seen_on: bool = False
        # True once this session has taken ownership of the running sale:
        # it started it, or it adopted it after a restart.  It survives a
        # stop attempt - the flag above is cleared by that - so the
        # reconcile can tell a fresh re-adoption from a sale that is merely
        # still running.  Only the first of those is worth an INFO line.
        self._manual_selling_ours: bool = False
        # When the latest turn_on was issued; gates the start grace above.
        self._manual_selling_started_at: datetime | None = None
        # Attempts already spent on the window named in _manual_selling_start_
        # window, so a retry is bounded and a replan onto a different window
        # gets its own budget instead of inheriting an exhausted one.
        self._manual_selling_start_attempts: int = 0
        self._manual_selling_start_window: tuple[date, tuple[int, ...]] | None = None
        # The switch the running sale was started on - remembered rather
        # than re-resolved, for the reason given on the class attribute.
        self._manual_selling_switch_id_cached: str | None = None
        self._sell_back_to_grid_switch_id_cached: str | None = None
        # Serialises the forced-sell start/stop sequence.  Two callers now
        # reach it: the tail of an optimizer run and the 5-min forced-sell
        # tick.  Without this lock a tick that decides to stop can interleave
        # between the start path's number.set_value and switch.turn_on, so the
        # switch ends up ON with _manual_selling_active False — a state no
        # later stop can recover from.  NOT reentrant: the _locked helpers
        # below assume it is already held.
        self._forced_sell_lock: asyncio.Lock = asyncio.Lock()
        # At most one forced-sell tick task per coordinator.  Every restore
        # holds _forced_sell_lock across a bounded service call, so a tick
        # queued while the previous one is still working would block on the
        # lock; at 5-minute intervals a slow restore then piles up coroutines
        # one per interval.  Set by _forced_sell_tick_callback when it queues
        # the task, cleared in _evaluate_forced_sell's finally.  Per instance,
        # not module level: two config entries may share an Emaldo device, and
        # a module-level flag would let one entry's tick suppress the other's.
        self._forced_sell_tick_in_flight: bool = False
        # Balancing state tracking
        self._balancing_sensor: str | None = None
        # Pinned Emaldo entry (from config, or auto-detected)
        self._emaldo_entry_id: str | None = self.config.get(CONF_EMALDO_ENTRY_ID)
        # Actual SoC history — recorded at each optimizer run for dashboard overlay
        self._actual_soc: list[dict] = []
        # Auto base load — cached result from last recorder query
        self._auto_base_load_value: float | None = None
        # Plan accuracy — planned vs actual energy for elapsed slots since last run
        self._last_run_slot: int | None = None
        self._last_run_initial_soc: float | None = None
        self._last_run_actual_snapshot: dict | None = None
        self._plan_accuracy: dict | None = None
        # Persisted accuracy history — JSON sidecar in the HA config dir
        # (survives restarts; the HA recorder strips sensor attributes, so
        # per-run planned-vs-actual values would otherwise be lost).
        self._accuracy_history_path = self.hass.config.path(
            "battery_optimizer_accuracy.json"
        )
        self._accuracy_history: list[dict] | None = None
        # Persisted last-run runtime state — plan + snapshot survive restarts
        # so the first accuracy compute after boot has data immediately.
        self._runtime_state_path = self.hass.config.path(
            "battery_optimizer_runtime.json"
        )
        self._runtime_state_restored = False
        self._locale = locale_money(
            # Merged, so that an override cleared in the options ("") wins.
            override={**entry.data, **entry.options}.get(CONF_CURRENCY) or "",
            ha_currency=getattr(self.hass.config, "currency", "") or "",
            time_zone=self.hass.config.time_zone or "",
            country=getattr(self.hass.config, "country", "") or "",
        )
        # Issue #23: records that a forced-sell window left Emaldo's Sell back
        # to grid switch on, so a restart mid-window can put it back off — the
        # in-memory _sell_back_to_grid_saved flag dies with the process, and a
        # power loss skips every restore path.  Its own sidecar rather than a
        # runtime_state.json field: that file is day-scoped (rebuild_runtime
        # rejects a stale last_run and needs plan_slots), while this marker has
        # to outlive the day and is not a plan.  Scoped to the config entry:
        # the switch belongs to one entry's Emaldo device, so a single shared
        # filename would let one entry's tick or restart restore turn off the
        # other entry's switch — and each would latch off the other's marker.
        self._sell_back_to_grid_state_path = self.hass.config.path(
            self._sell_back_to_grid_marker_name(entry.entry_id)
        )
        self._sell_back_to_grid_restored = False
        # The forced-sell marker records that a sale was running when the
        # process died.  It is date-anchored (absolute timestamps), so a sale
        # that spans midnight is still recognised; a day-scoped rule would
        # discard it and leave the switch on.  Its own file, not a field of
        # the day-scoped runtime_state.json, for the same reason the sell-back
        # marker has its own: it must outlive the day.
        self._manual_sell_state_path = self.hass.config.path(
            self._manual_sell_marker_name(entry.entry_id)
        )
        # Latched when there is nothing left to reconcile: the marker is
        # gone, or it is a quarantined marker (an undeletable file that
        # was overwritten with a payload meaning 'nothing to restore').
        # NEVER while a live sale's marker is on disk - while the marker
        # exists the latch stays down, so every tick reconciles again.
        # That is what keeps RECOVER_STOP reachable for an adopted sale,
        # what retries a stop whose turn_off failed, and what lets the
        # marker written mid-session re-arm the reconcile.  Same rule as
        # the sibling sell-back restore, which latches only when its
        # marker is gone.  Per session, not per install - a restart
        # builds a new coordinator with the latch down, so the first
        # reconcile after a restart still runs.
        self._manual_sell_reconciled: bool = False
        # Solar forecast scale — resolved per run, applied at the forecast
        # choke point. The last value used by a plan run is retained so the
        # NEXT accuracy computation can attribute the error to the scale that
        # actually produced the slots being measured.
        self._solar_scale: float = 1.0
        self._last_result_solar_scale: float = 1.0
        # Durable solar regime — persisted EWMA over daily scaled-forecast
        # solar fraction of the usable band; engaged flag gates the Case A
        # discharge floor (see solar_regime.py).  Loaded lazily per run.
        self._solar_regime_state_path = self.hass.config.path(
            "battery_optimizer_solar_regime.json"
        )
        self._solar_regime_state: dict | None = None
        self._solar_regime: dict | None = None
        self._solar_regime_fraction: float | None = None
        self._solar_regime_band_kwh: float | None = None
        # Realized grid cost history — per-15-min billed/refunded cost derived
        # from import/export energy counters (defaults to the Emaldo cloud
        # daily counters; overridable with lifetime grid meters). Cached
        # buy/sell prices price each slot; a JSON sidecar persists the series
        # because the HA recorder strips sensor attributes.
        self._grid_import_sensor: str = self.config.get(
            CONF_GRID_IMPORT_SENSOR, DEFAULT_GRID_IMPORT_SENSOR
        )
        self._grid_export_sensor: str = self.config.get(
            CONF_GRID_EXPORT_SENSOR, DEFAULT_GRID_EXPORT_SENSOR
        )
        # Effective (override-or-auto) grid sensors, resolved lazily + cached.
        self._grid_import_effective: str | None = None
        self._grid_export_effective: str | None = None
        self._cost_import_snap: float | None = None
        self._cost_prev_soc: float | None = None
        self._cost_export_snap: float | None = None
        self._cost_slot_written: int | None = None
        self._cost_buy_prices: list[float] | None = None
        self._cost_sell_prices: list[float] | None = None
        self._cost_day = dt_util.now().date()
        # True while the last run stopped for lack of prices: the next valid
        # price update then forces a run instead of waiting for a checkpoint.
        self._price_data_missing = False
        self._cost_history_path = self.hass.config.path(
            "battery_optimizer_cost_history.json"
        )
        self._cost_history: list[dict] | None = None
        # Battery savings — what the grid would have cost without the battery,
        # per slot, from the battery's energy counters (see battery_saving).
        # The running total lives in its own sidecar because the cost
        # history only keeps 60 days.
        self._battery_in_sensor: str = self.config.get(
            CONF_BATTERY_IN_SENSOR, DEFAULT_BATTERY_IN_SENSOR
        )
        self._battery_out_sensor: str = self.config.get(
            CONF_BATTERY_OUT_SENSOR, DEFAULT_BATTERY_OUT_SENSOR
        )
        self._battery_in_snap: float | None = None
        self._battery_out_snap: float | None = None
        self._savings_path = self.hass.config.path(
            "battery_optimizer_savings.json"
        )
        self._savings: dict | None = None
        self._snapshot_path = self.hass.config.path(
            "battery_optimizer_run_snapshot.json"
        )
        self._last_snapshot: dict | None = None
        # Last snapshot that actually contained a plan (skip checkpoints never
        # touch this — export renders it first so a manual run is not hidden
        # by the next periodic skip).
        self._last_planned_snapshot: dict | None = None
        # Last successfully read battery SoC — fallback if a later read fails.
        self._last_known_soc: float | None = None
        # True once a live SoC read has succeeded THIS session.  Distinguishes a
        # transient mid-day read failure (reuse last-known) from a fresh restart
        # where the restored value is only a stale projection — in the latter
        # case the guard waits for a real reading instead of pushing a plan.
        self._soc_live_read_done: bool = False
        # True once run_optimizer has completed a full run THIS session.  The
        # startup watcher uses this (not _last_result) to avoid being defeated
        # by a restored yesterday plan — _last_result is set by state
        # restoration, but no run has happened yet this session.
        self._ran_this_session: bool = False
        # When the SoC guard first skipped waiting for a live reading; used to
        # emit a single warning once the wait exceeds 60s.
        self._soc_wait_start = dt_util.now()
        # PV sell strategy
        self._pv_strategy_enabled: bool = self.config.get(
            CONF_ENABLE_PV_STRATEGY, DEFAULT_ENABLE_PV_STRATEGY
        )
        self._unsub_pv_transitions: list[CALLBACK_TYPE] = []
        # Last known PV switch state — used for reconciliation
        self._pv_switch_state: bool | None = None
        # Full-battery third-party PV cut latch (issue #28). Once it fires at
        # soc_max it stays on until SoC drops below pv_cut_resume_soc, so the
        # switch does not toggle as the battery hovers at full. Restored to
        # False on restart and when the feature is disabled.
        self._pv_cut_latch: bool = False
        # The PV state this integration itself wrote (None = never wrote).  Only a
        # state we own may be handed back when the strategy is switched off: on a
        # unit without third-party PV the switch belongs to the user, and
        # asserting "on" there changes the Emaldo's control model (top-off charge
        # pulses, fan churn) for a system that has no third-party PV at all.
        # The flag is process-local (not persisted): a cut made by an earlier
        # process and left in place across a restart is not undone here — the
        # next strategy-enabled run re-asserts its own plan instead.
        self._pv_switch_owned: bool | None = None
        # One-shot warnings for the Emaldo-native solar forecast source.
        self._emaldo_solar_warned: bool = False
        # Emaldo control enable/disable
        self._emaldo_control_enabled: bool = self.config.get(
            CONF_ENABLE_EMALDO_CONTROL, DEFAULT_ENABLE_EMALDO_CONTROL
        )
        # Forced sell (manual selling) enable/disable is read live through the
        # _forced_sell_enabled property — see its comment.  It gates the
        # 5-min tick so installs without the feature — the default — allocate
        # neither a coroutine nor a task every 5 minutes, mirroring
        # _pv_strategy_enabled on the PV reconcile loop.
        # Low-SoC forced re-run throttle
        self._last_low_soc_rerun: datetime | None = None
        # L2 idle-gap replan throttle
        self._last_idle_gap_rerun: datetime | None = None
        # L3 divergence replan throttle
        self._last_divergence_rerun: datetime | None = None
        # Startup flag — suppresses false-positive warnings before HA has fully started
        self._ha_started: bool = False
        # Emaldo device identity — resolved from hass.data at setup for device_info
        self._emaldo_device_id: str | None = None
        self._emaldo_device_name: str | None = None

    @property
    def config(self) -> dict[str, Any]:
        """Merged config data + options."""
        return {**self._entry.data, **self._entry.options}

    @property
    def _forced_sell_enabled(self) -> bool:
        """Whether forced sell is enabled — read live, never snapshotted.

        An __init__ snapshot is wrong here: _async_options_updated() refreshes
        the listeners and re-runs the optimizer but never reloads the config
        entry, so a snapshot taken at setup stays at its setup value for the
        whole session.  Enabling forced sell from the options UI then leaves a
        dead tick until HA restarts (issue #23 cause A unfixed for that user),
        and the disable-teardown is unreachable for the same reason.

        ``config`` reads ``self._entry.options`` on every access, and Home
        Assistant mutates the ConfigEntry object in place in async_update_entry
        rather than replacing it, so this is the current value.  The same
        property is what makes the option flow change visible without a
        restart.
        """
        return bool(
            self.config.get(CONF_FORCED_SELL_ENABLED, DEFAULT_FORCED_SELL_ENABLED)
        )

    def _config_int(self, key: str, fallback: int) -> int:
        """Return a config value as an int, falling back when unavailable."""
        value = self.config.get(key, fallback)
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    @property
    def last_result(self) -> OptimizationResult | None:
        return self._last_result

    @property
    def last_result_tomorrow(self) -> OptimizationResult | None:
        return self._last_result_tomorrow

    @property
    def last_run(self) -> datetime | None:
        return self._last_run

    @property
    def last_reason(self) -> str:
        return self._last_reason

    @property
    def activated_time(self) -> str | None:
        return self._activated_time

    @property
    def actual_soc_history(self) -> list[dict]:
        """Actual SoC readings recorded at each optimizer run."""
        return self._actual_soc

    @property
    def auto_base_load_value(self) -> float | None:
        """Last computed auto base load (kW), or None before first run."""
        return self._auto_base_load_value

    @property
    def plan_accuracy(self) -> dict | None:
        """Plan vs actual accuracy dict from the last completed window."""
        return self._plan_accuracy

    # ── Device info ───────────────────────────────────────────────────

    def resolve_emaldo_device(self) -> bool:
        """Resolve the linked Emaldo device's ID and name from hass.data.

        Called lazily on first ``device_info`` access, or explicitly from
        the startup listener in ``__init__.py``.  Returns ``True`` if
        Emaldo data was found, ``False`` if still unavailable.
        Does NOT trigger a reload — the caller is responsible for that.
        """
        if self._emaldo_device_id is not None:
            return True

        emaldo_data = self.hass.data.get(EMALDO_DOMAIN)
        if not emaldo_data or not self._emaldo_entry_id:
            return False
        entry_data = emaldo_data.get(self._emaldo_entry_id)
        if entry_data is None:
            return False
        coord = entry_data.get("power")
        if coord is None:
            return False
        self._emaldo_device_id = getattr(coord, "device_id", None)
        self._emaldo_device_name = getattr(coord, "device_name", None)
        if self._emaldo_device_id is not None:
            _LOGGER.info(
                "Resolved Emaldo device: id=%s name=%s",
                self._emaldo_device_id,
                self._emaldo_device_name,
            )
        return self._emaldo_device_id is not None

    @property
    def device_info(self) -> "DeviceInfo":
        """Return device info for the virtual Battery Optimizer device.

        The device identity is stable per config entry (``entry_id``), so
        entities always attach to the same device regardless of whether
        the Emaldo integration has loaded yet. The Emaldo parent link is
        resolved lazily and is optional (None-safe).
        """
        from homeassistant.helpers.device_registry import DeviceInfo  # noqa: PLC0415

        self.resolve_emaldo_device()
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            name="Battery Optimizer Configuration",
            manufacturer="Emaldo",
            model="Optimized Battery",
            via_device_id=self._resolve_emaldo_registry_device_id(),
        )

    def _resolve_emaldo_registry_device_id(self) -> str | None:
        """Registry ``device_id`` of the linked Emaldo device, or None.

        ``self._emaldo_device_id`` is the Emaldo device's *unique
        identifier* (used to build its entity unique_ids, e.g.
        ``cIvGOhvWjZTXc4Cj``) — NOT the Home Assistant device-registry
        ``device_id`` (a separate UUID). ``DeviceInfo.via_device_id``
        requires the registry ``device_id``, so resolve it via the device
        registry using the Emaldo device's identifiers.

        Returns ``None`` when the Emaldo device is not yet registered,
        which is a valid ``via_device_id`` (no parent) — never an error —
        so entities are always added even if Emaldo is slow to appear.
        """
        dev_reg = dr.async_get(self.hass)
        if self._emaldo_entry_id is None:
            _LOGGER.warning(
                "Emaldo config entry not resolved; "
                "battery_optimizer device info will have no parent",
            )
            return None
        if self._emaldo_device_id is None:
            _LOGGER.warning(
                "Emaldo device identifier not resolved; "
                "battery_optimizer device info will have no parent",
            )
            return None
        if hasattr(dev_reg, "async_get_device_by_identifier"):
            device = dev_reg.async_get_device_by_identifier(
                (EMALDO_DOMAIN, self._emaldo_device_id), self._emaldo_entry_id
            )
        else:
            # HA Core < 2026.8 lacks async_get_device_by_identifier (issue #44).
            device = dev_reg.async_get_device(
                identifiers={(EMALDO_DOMAIN, self._emaldo_device_id)}
            )
        if device is None:
            _LOGGER.warning(
                "Emaldo device %s not yet in device registry; "
                "battery_optimizer device info will have no parent",
                self._emaldo_device_id,
            )
            return None
        return device.id

    @property
    def soc_guard_marker(self) -> int | None:
        """Current SoC guard high_marker, or None if guard is disabled."""
        guard_interval = self._config_int(
            CONF_SOC_GUARD_INTERVAL, DEFAULT_SOC_GUARD_INTERVAL
        )
        if guard_interval <= 0:
            return None
        return self._current_guard_marker

    def _find_balancing_sensor(self) -> str | None:
        """Return the balancing state entity_id, auto-discovered from the selected Emaldo entry."""
        return self._resolve_emaldo_entity("balancing_state")

    def _is_balancing_active(self) -> bool:
        """Return True when the Emaldo device is under grid-balancing control."""
        sensor_id = self._balancing_sensor
        if not sensor_id:
            return False
        state = self.hass.states.get(sensor_id)
        if state is None:
            return False
        return state.state not in ("idle", "unknown", "unavailable")

    @callback
    def _on_balancing_state_change(self, event) -> None:
        """Trigger a forced replan when balancing ends (any state → idle)."""
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        if (
            old_state is not None
            and old_state.state not in ("idle", "unknown", "unavailable")
            and new_state is not None
            and new_state.state == "idle"
        ):
            _LOGGER.info(
                "Balancing ended (%s → idle) — scheduling immediate replan",
                old_state.state,
            )
            self.hass.async_create_task(
                self.run_optimizer(reason="balancing_ended", force=True)
            )

    @callback
    def _on_soc_state_change(self, event) -> None:
        """Trigger a forced replan when actual SoC nears the configured floor.

        The optimizer plan is built from a forecast — unexpected loads or a
        worse-than-forecast cloudy day can pull real SoC toward soc_min while
        the plan still shows healthy levels.  When SoC crosses
        soc_min + LOW_SOC_RERUN_MARGIN_PCT and no charge slot is imminent,
        force a re-run so the SoC safeguard can insert a keep-alive charge.
        """
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in ("unknown", "unavailable"):
            return
        try:
            soc = float(new_state.state)
        except (ValueError, TypeError):
            return

        cfg = self._build_battery_config()

        # L3 — divergence check (independent of the SoC safeguard): actual SoC
        # has drifted more than the threshold from what the current plan
        # projects for this slot.  Catches forecast error / unexpected loads /
        # cheap-day under-discharge between the polled checkpoints.  Throttled
        # so a SoC sensor that updates every few seconds cannot storm replans.
        if self._last_result is not None:
            now_slot = _current_slot_index()
            if now_slot < len(self._last_result.slots):
                planned_soc = self._last_result.slots[now_slot].soc_after
                if abs(soc - planned_soc) > SOC_DIVERGENCE_RERUN_THRESHOLD_PCT:
                    now = dt_util.now()
                    if (
                        self._last_divergence_rerun is not None
                        and (now - self._last_divergence_rerun).total_seconds()
                        < SOC_DIVERGENCE_RERUN_THROTTLE_MIN * 60
                    ):
                        return
                    self._last_divergence_rerun = now
                    _LOGGER.info(
                        "SoC divergence: actual=%.1f%%, planned=%.1f%% "
                        "(>%.0f%%) — forcing replan",
                        soc, planned_soc, SOC_DIVERGENCE_RERUN_THRESHOLD_PCT,
                    )
                    self.hass.async_create_task(
                        self.run_optimizer(reason="soc_divergence", force=True)
                    )
                    return

        if not cfg.enable_soc_safeguard:
            return
        if soc >= cfg.soc_min + LOW_SOC_RERUN_MARGIN_PCT:
            return

        # Throttle — SoC updates arrive frequently near the threshold
        now = dt_util.now()
        if (
            self._last_low_soc_rerun is not None
            and (now - self._last_low_soc_rerun).total_seconds()
            < LOW_SOC_RERUN_THROTTLE_MIN * 60
        ):
            return

        # Skip if the current plan already charges within the next 2 hours
        if self._last_result is not None:
            now_slot = _current_slot_index()
            plan = {sp.index: sp for sp in self._last_result.slots}
            for s in range(now_slot, min(now_slot + 8, SLOTS_PER_DAY)):
                sp = plan.get(s)
                if sp is not None and sp.action in ("charge", "charge_floor"):
                    return

        self._last_low_soc_rerun = now
        _LOGGER.info(
            "Battery SoC %.1f%% below floor margin (%.0f%% + %.0f%%) with no "
            "imminent charge slot — forcing replan for keep-alive charge",
            soc, cfg.soc_min, LOW_SOC_RERUN_MARGIN_PCT,
        )
        self.hass.async_create_task(
            self.run_optimizer(reason="low_soc", force=True)
        )

    def _build_battery_config(self) -> BatteryConfig:
        """Create a BatteryConfig from the current HA config."""
        c = self.config
        capacity_kwh = c.get(CONF_BATTERY_CAPACITY_KWH, 5.0)
        soc_min = c.get(CONF_SOC_MIN, 20)
        soc_max = c.get(CONF_SOC_MAX, 100)
        reserved_bottom_kwh = c.get(CONF_RESERVED_BOTTOM_KWH, 0.0) or 0.0
        reserved_top_kwh = c.get(CONF_RESERVED_TOP_KWH, 0.0) or 0.0
        eff_soc_min, eff_soc_max = effective_soc_band(
            capacity_kwh=capacity_kwh,
            soc_min=soc_min,
            soc_max=soc_max,
            reserved_bottom_kwh=reserved_bottom_kwh,
            reserved_top_kwh=reserved_top_kwh,
        )
        warning = None
        if (eff_soc_min, eff_soc_max) != (float(soc_min), float(soc_max)):
            warning = (
                "Reserved capacity clamps the planned SoC band: "
                f"{float(soc_min):.0f}-{float(soc_max):.0f} % -> "
                f"{eff_soc_min:.0f}-{eff_soc_max:.0f} % "
                f"(reserves {float(reserved_bottom_kwh)} kWh bottom, "
                f"{float(reserved_top_kwh)} kWh top of "
                f"{float(capacity_kwh or 0.0)} kWh). Adjust Min/Max SoC or "
                "the reserves if that is not intended (issue #42)."
            )
        if warning and warning != getattr(self, "_band_clamp_warning", None):
            _LOGGER.warning(warning)
        self._band_clamp_warning = warning
        # Use auto-tuned base load if enabled and a value has been computed;
        # otherwise fall back to the configured static value.
        base_load_kw = (
            self._auto_base_load_value
            if self._auto_base_load_value is not None
            and c.get(CONF_AUTO_BASE_LOAD, DEFAULT_AUTO_BASE_LOAD)
            else c.get(CONF_BASE_LOAD_KW, 0.5)
        )
        return BatteryConfig(
            capacity_kwh=capacity_kwh,
            max_charge_kw=c.get(CONF_MAX_CHARGE_KW, DEFAULT_MAX_CHARGE_KW),
            max_discharge_kw=c.get(
                CONF_MAX_DISCHARGE_KW, DEFAULT_MAX_DISCHARGE_KW
            ),
            charge_efficiency=c.get(CONF_CHARGE_EFFICIENCY, 0.95),
            discharge_efficiency=c.get(CONF_DISCHARGE_EFFICIENCY, 0.95),
            soc_min=eff_soc_min,
            soc_max=eff_soc_max,
            vat_multiplier=c.get(CONF_VAT_MULTIPLIER, self._locale.vat_multiplier),
            transfer_fee_buy=c.get(CONF_TRANSFER_FEE_BUY, self._locale.transfer_fee_buy),
            grid_charge_solar_aware=c.get(
                CONF_GRID_CHARGE_SOLAR_AWARE, DEFAULT_GRID_CHARGE_SOLAR_AWARE
            ),
            sales_commission=c.get(CONF_SALES_COMMISSION, self._locale.sales_commission),
            base_load_kw=base_load_kw,
            wear_cost_per_kwh=c.get(CONF_BATTERY_WEAR_COST, self._locale.battery_wear_cost),
            idle_power_kw=c.get(CONF_IDLE_POWER_KW, 0.1),
            enable_soc_safeguard=c.get(
                CONF_ENABLE_SOC_SAFEGUARD, DEFAULT_ENABLE_SOC_SAFEGUARD
            ),
            soc_recovery_buffer_pct=c.get(
                CONF_SOC_RECOVERY_BUFFER, DEFAULT_SOC_RECOVERY_BUFFER_PCT
            ),
            forced_sell_enabled=c.get(
                CONF_FORCED_SELL_ENABLED, DEFAULT_FORCED_SELL_ENABLED
            ),
            forced_sell_max_kwh_pd=c.get(
                CONF_FORCED_SELL_MAX_KWH_PD, DEFAULT_FORCED_SELL_MAX_KWH_PD
            ),
            forced_sell_min_profit=c.get(
                CONF_FORCED_SELL_MIN_PROFIT, self._locale.forced_sell_min_profit
            ),
            forced_sell_min_price=c.get(
                CONF_FORCED_SELL_MIN_PRICE, DEFAULT_FORCED_SELL_MIN_PRICE
            ),
        )

    # ── Data readers ──────────────────────────────────────────────────

    def _parse_price_data(
        self,
    ) -> tuple[list[float] | None, list[float] | None]:
        """Return today/tomorrow 96-slot spot prices in €/kWh.

        Dispatches to the Emaldo internal source or the external sensor
        depending on the CONF_PRICE_SOURCE setting.
        """
        if self.config.get(CONF_PRICE_SOURCE, PRICE_SOURCE_EMALDO) == PRICE_SOURCE_EMALDO:
            return self._parse_emaldo_price_data()
        # The recommended remedy for a stale Emaldo feed is to switch to a sensor
        # source; that stops _parse_emaldo_price_data running, so clear the
        # persistent stale issue here or it would linger after the fix (#43).
        ir.async_delete_issue(self.hass, DOMAIN, "emaldo_price_feed_stale")
        return self._parse_sensor_price_data()

    def _parse_emaldo_price_data(
        self,
    ) -> tuple[list[float] | None, list[float] | None]:
        """Read prices from sensor.power_store_schedule_chart (Emaldo internal).

        The schedule attribute contains a flat list of 192 × 15-min dicts:
          {"t": "2026-05-06T00:00:00+03:00", "price": 5.0, ...}
        Prices are raw Nord Pool spot in ct/kWh (snt/kWh).  Converted to
        €/kWh by dividing by 100.
        Slots are grouped by local date from the "t" field — the schedule is a
        rolling 48-hour window and the first slot is not necessarily today midnight.
        Returns None for tomorrow if its 96 slots are missing or all zero.
        """
        # Resolve the Emaldo schedule_chart entity dynamically
        sensor_id = self._resolve_emaldo_entity("schedule_chart")
        if not sensor_id:
            _LOGGER.warning(
                "Emaldo schedule_chart sensor not found — falling back to external price sensor"
            )
            return self._parse_sensor_price_data()

        state = self.hass.states.get(sensor_id)
        if state is None:
            _LOGGER.warning("Emaldo schedule_chart sensor %s unavailable", sensor_id)
            return self._parse_sensor_price_data()

        schedule = state.attributes.get("schedule")
        if not schedule or not isinstance(schedule, list) or len(schedule) < SLOTS_PER_DAY:
            _LOGGER.warning("Emaldo schedule_chart has no usable schedule attribute")
            return self._parse_sensor_price_data()

        # Group slots by local date using the "t" timestamp in each slot.
        # The schedule is a rolling window — the first slot is NOT necessarily
        # midnight of today, so we must not blindly split at index 96.
        local_tz = dt_util.get_time_zone(self.hass.config.time_zone)
        today_date = dt_util.now().date()
        tomorrow_date = today_date + timedelta(days=1)

        today_slots: list[dict] = []
        tomorrow_slots: list[dict] = []
        for slot in schedule:
            try:
                slot_dt = datetime.fromisoformat(slot["t"])
                slot_date = slot_dt.astimezone(local_tz).date()
            except (KeyError, ValueError, TypeError):
                continue
            if slot_date == today_date:
                today_slots.append(slot)
            elif slot_date == tomorrow_date:
                tomorrow_slots.append(slot)

        stale = emaldo_feed_staleness(
            state.attributes.get("start_date"),
            len(today_slots),
            SLOTS_PER_DAY,
            today_date,
        )
        if stale:
            _LOGGER.warning(
                "Emaldo price feed looks stale (%s): window start %s, %d/%d slots for today. "
                "Switch Price data source to 'sensor' with a Nordpool integration if this "
                "persists (issue #43).",
                stale,
                state.attributes.get("start_date"),
                len(today_slots),
                SLOTS_PER_DAY,
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "emaldo_price_feed_stale",
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key="emaldo_price_feed_stale",
                translation_placeholders={
                    "start_date": str(state.attributes.get("start_date") or "unknown"),
                    "today_slots": str(len(today_slots)),
                    "expected": str(SLOTS_PER_DAY),
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "emaldo_price_feed_stale")

        if len(today_slots) < SLOTS_PER_DAY:
            _LOGGER.warning(
                "Emaldo schedule_chart has only %d slots for today (expected %d)",
                len(today_slots),
                SLOTS_PER_DAY,
            )
            return self._parse_sensor_price_data()

        today_prices = [s["price"] / 100.0 for s in today_slots[:SLOTS_PER_DAY]]

        if len(tomorrow_slots) == SLOTS_PER_DAY and any(s["price"] != 0 for s in tomorrow_slots):
            tomorrow_prices: list[float] | None = [s["price"] / 100.0 for s in tomorrow_slots]
        else:
            tomorrow_prices = None

        return today_prices, tomorrow_prices

    def _parse_sensor_price_data(
        self,
    ) -> tuple[list[float] | None, list[float] | None]:
        """Parse the external Nordpool sensor 'data' attribute into today/tomorrow 96-slot prices.

        The sensor stores a flat list of {start, end, price} dicts at 15-min
        resolution, with prices in snt/kWh.  We split by date, convert to
        €/kWh, and return (today_96, tomorrow_96).  Either may be None if
        insufficient data exists.
        """
        sensor_id = self.config.get(CONF_SPOT_SENSOR, "")
        if not sensor_id:
            _LOGGER.warning("Price source is 'sensor' but no sensor is configured")
            return None, None
        state = self.hass.states.get(sensor_id)
        if state is None:
            _LOGGER.warning("Price sensor %s not found", sensor_id)
            return None, None
        if state.state in ("unavailable", "unknown"):
            return None, None

        data = state.attributes.get("data")
        if not data or not isinstance(data, list):
            _LOGGER.warning("Price sensor %s has no 'data' attribute", sensor_id)
            return None, None

        # Detect unit — convert snt/kWh (cents) → €/kWh
        unit = str(state.attributes.get("unit_of_measurement", "")).lower()
        is_cents = (
            "snt" in unit or "cent" in unit or "c/kwh" in unit
            or "öre" in unit or "øre" in unit
        )

        today_date = dt_util.now().date()
        tomorrow_date = today_date + timedelta(days=1)

        today_prices: list[float | None] = [None] * SLOTS_PER_DAY
        tomorrow_prices: list[float | None] = [None] * SLOTS_PER_DAY

        for entry in data:
            start_str = entry.get("start")
            price = entry.get("price")
            if start_str is None or price is None:
                continue
            try:
                start_dt = datetime.fromisoformat(str(start_str))
            except (ValueError, TypeError):
                continue

            slot_idx = (start_dt.hour * 60 + start_dt.minute) // 15
            if not 0 <= slot_idx < SLOTS_PER_DAY:
                continue

            price_eur = float(price) / 100.0 if is_cents else float(price)
            entry_date = start_dt.date()

            if entry_date == today_date:
                today_prices[slot_idx] = price_eur
            elif entry_date == tomorrow_date:
                tomorrow_prices[slot_idx] = price_eur

        today_result = self._fill_price_gaps(today_prices)
        tomorrow_result = self._fill_price_gaps(tomorrow_prices)

        return today_result, tomorrow_result

    @staticmethod
    def _fill_price_gaps(prices: list[float | None]) -> list[float] | None:
        """Fill None gaps in a 96-slot price list using nearest neighbour.

        Returns None if fewer than 10 slots were populated.
        """
        filled_count = sum(1 for p in prices if p is not None)
        if filled_count < 10:
            return None

        result = list(prices)
        # Forward fill
        last_val: float | None = None
        for i in range(len(result)):
            if result[i] is not None:
                last_val = result[i]
            elif last_val is not None:
                result[i] = last_val
        # Backward fill any leading Nones
        first_val = next((v for v in result if v is not None), 0.0)
        for i in range(len(result)):
            if result[i] is None:
                result[i] = first_val
            else:
                break

        return result  # type: ignore[return-value]

    def _has_tomorrow_prices(self) -> bool:
        """Check if tomorrow's prices are available."""
        if self.config.get(CONF_PRICE_SOURCE, PRICE_SOURCE_EMALDO) == PRICE_SOURCE_EMALDO:
            _, tomorrow = self._parse_emaldo_price_data()
            return tomorrow is not None
        # External sensor path
        sensor_id = self.config.get(CONF_SPOT_SENSOR, "")
        if not sensor_id:
            return False
        state = self.hass.states.get(sensor_id)
        if state is None:
            return False
        tomorrow_valid = state.attributes.get("tomorrow_valid")
        if tomorrow_valid is True:
            return True
        if tomorrow_valid is False:
            return False  # sensor explicitly reports no tomorrow prices — skip parse
        # tomorrow_valid key absent — fall back to parsing data array
        _, tomorrow = self._parse_sensor_price_data()
        return tomorrow is not None

    def _get_solcast_forecast(self, which: str = "today") -> list[float]:
        """Read Solcast forecast from HA sensor attributes.

        Args:
            which: "today" or "tomorrow".

        Returns:
            96 x 15-min kW values.
        """
        if (
            self.config.get(
                CONF_SOLAR_FORECAST_SOURCE, DEFAULT_SOLAR_FORECAST_SOURCE
            )
            == SOLAR_SOURCE_EMALDO
        ):
            return self._get_emaldo_solar_forecast(which)

        if which == "today":
            sensor_id = self.config[CONF_SOLCAST_TODAY]
        else:
            sensor_id = self.config[CONF_SOLCAST_TOMORROW]

        state = self.hass.states.get(sensor_id)
        if state is None:
            _LOGGER.debug("Solcast sensor %s not found", sensor_id)
            return [0.0] * SLOTS_PER_DAY

        detailed = state.attributes.get("detailedForecast")
        if not detailed or not isinstance(detailed, list):
            _LOGGER.debug("Solcast sensor %s has no detailedForecast", sensor_id)
            return [0.0] * SLOTS_PER_DAY

        forecast_mode = self.config.get(CONF_SOLAR_FORECAST_MODE, DEFAULT_SOLAR_FORECAST_MODE)
        if forecast_mode == SOLAR_FORECAST_P10:
            _LOGGER.debug("Solar forecast mode: P10 (pessimistic/weather-aware)")
            slots_30min = [
                s.get("pv_estimate10", s.get("pv_estimate", 0.0)) for s in detailed
            ]
        else:
            _LOGGER.debug("Solar forecast mode: P50 (median)")
            slots_30min = [s.get("pv_estimate", 0.0) for s in detailed]
        forecast_15 = interpolate_solar_to_15min(slots_30min)
        # Whole-day over-forecast compensation. The constant multiplier
        # commutes with the linear interpolation, so scaling AFTER it yields
        # the same profile as scaling the 30-min slots.
        return [v * self._solar_scale for v in forecast_15]

    def _get_emaldo_solar_forecast(self, which: str = "today") -> list[float]:
        """Read the Emaldo unit's own PV forecast.

        Same return contract as `_get_solcast_forecast` (96 x 15-min kW values),
        so every planner call site stays untouched.  The unit publishes its
        forecast as the per-slot `solar` field (watts) of its `schedule_chart`
        sensor -- the sensor the price path already reads -- so no forecast
        integration or third-party account is needed.

        Whether that field carries data depends on the unit model / third-party
        PV setting (the backend reports zeros for e.g. a Store with third-party
        PV off), so an all-zero day is warned about once instead of being
        planned silently.
        """
        sensor_id = self._resolve_emaldo_entity("schedule_chart")
        if sensor_id is None:
            if not self._emaldo_solar_warned:
                self._emaldo_solar_warned = True
                _LOGGER.warning(
                    "solar_forecast_source is 'emaldo' but no Emaldo "
                    "schedule_chart sensor could be resolved -- solar is "
                    "assumed zero"
                )
            return [0.0] * SLOTS_PER_DAY

        state = self.hass.states.get(sensor_id)
        if state is None:
            _LOGGER.debug(
                "Emaldo schedule_chart sensor %s unavailable -- solar assumed zero",
                sensor_id,
            )
            return [0.0] * SLOTS_PER_DAY

        local_tz = dt_util.get_time_zone(self.hass.config.time_zone)
        day = dt_util.now().date()
        if which == "tomorrow":
            day = day + timedelta(days=1)
        slots = emaldo_solar_day(state.attributes.get("schedule"), day, local_tz)

        if not any(slots) and not self._emaldo_solar_warned:
            self._emaldo_solar_warned = True
            _LOGGER.warning(
                "Emaldo solar forecast (%s) reports only zeros for %s -- this unit "
                "may not expose solar data for its model / third-party-PV "
                "configuration. Check the Emaldo settings, or set "
                "solar_forecast_source back to 'solcast'.",
                sensor_id,
                day.isoformat(),
            )
        return [v * self._solar_scale for v in slots]

    def _get_solar_confidence_ratio(self, which: str = "today") -> float | None:
        """p10/p50 dispersion ratio for the requested day, or None if unavailable.

        Kept separate from _get_solcast_forecast so that method's list return
        type and all seven existing call sites stay untouched.  The HA state
        cache makes the second read cheap.

        Two guards short-circuit before the (expensive) ``detailedForecast``
        parse:

        * Feature off — nothing reads the value, so skip ~288 dicts of parsing.
        * Forecast mode is P10 — ``available_soc`` is then built from the p10
          series and already carries the pessimism.  Multiplying it by the
          p10/p50 ratio *again* would double-discount: a p10 of 6.0 at ratio
          0.60 becomes 3.6, i.e. forecasting 36 % of p50, a percentile Solcast
          never issues.  The ratio is only the right correction when
          ``available_soc`` is p50-based, so it is forced to 1.0 in P10 mode.
          (This looks like an obvious bug to a reader who does not know
          ``available_soc`` is already pessimistic — hence the note.)
        """
        if not self._grid_charge_solar_aware_enabled():
            return None
        forecast_mode = self.config.get(
            CONF_SOLAR_FORECAST_MODE, DEFAULT_SOLAR_FORECAST_MODE
        )
        if forecast_mode != SOLAR_FORECAST_P50:
            _LOGGER.debug(
                "Solar forecast mode %s already discounts p10; "
                "skipping the p10/p50 dispersion ratio",
                forecast_mode,
            )
            return 1.0
        if (
            self.config.get(
                CONF_SOLAR_FORECAST_SOURCE, DEFAULT_SOLAR_FORECAST_SOURCE
            )
            == SOLAR_SOURCE_EMALDO
        ):
            # The Emaldo forecast is a single estimate — there is no p10/p50 pair
            # to take a dispersion from, so "no confidence data" is the honest
            # answer and grid-charge sizing falls back to the forecast as-is.
            return None
        sensor_id = (
            self.config[CONF_SOLCAST_TODAY]
            if which == "today"
            else self.config[CONF_SOLCAST_TOMORROW]
        )
        state = self.hass.states.get(sensor_id)
        if state is None:
            _LOGGER.debug("Solcast sensor %s not found for confidence", sensor_id)
            return None
        try:
            return compute_solar_confidence_ratio(state.attributes.get("detailedForecast"))
        except (AttributeError, TypeError, ValueError) as err:
            # Never let a malformed forecast payload abort the coordinator
            # update - degrade to "no confidence information" instead.
            _LOGGER.debug("Solcast confidence ratio unavailable for %s: %s", sensor_id, err)
            return None

    def _grid_charge_solar_aware_enabled(self) -> bool:
        """True when the solar-aware blend weight is above 0.

        Reads the entry config directly (the same source
        ``_build_battery_config`` uses) so the check needs no BatteryConfig.
        A None/NaN value reads as disabled, matching the legacy fallback in
        ``_case_b_grid_charge``.
        """
        try:
            weight = float(
                self.config.get(
                    CONF_GRID_CHARGE_SOLAR_AWARE, DEFAULT_GRID_CHARGE_SOLAR_AWARE
                )
                or 0.0
            )
        except (TypeError, ValueError):
            return False
        return math.isfinite(weight) and weight > 0.0

    def _solar_confidence_ratio_for_plan(self) -> float | None:
        """Most conservative (lowest) confidence across the planned days.

        A low ratio on either day justifies charging, so the minimum is the
        safe choice.  Only valid for a plan whose ``available_soc`` spans both
        days — a today-only plan must use ``_get_solar_confidence_ratio`` for
        today alone, or an overcast *tomorrow* inflates today's charge.
        Returns None when neither day yields a ratio.
        """
        if not self._grid_charge_solar_aware_enabled():
            return None
        ratios = [
            r for r in (
                self._get_solar_confidence_ratio("today"),
                self._get_solar_confidence_ratio("tomorrow"),
            ) if r is not None
        ]
        return min(ratios) if ratios else None

    def _resolve_solar_scale(self) -> float:
        """Resolve the whole-day solar scale: manual config or auto-tune.

        Runs inside an executor (sync file I/O when the sidecar history has
        not been loaded yet). ``0.0`` in config means "auto": tune the scale
        from the persisted accuracy history via EWMA over raw-basis ratios.
        """
        configured = self.config.get(
            CONF_SOLAR_FORECAST_SCALE, DEFAULT_SOLAR_FORECAST_SCALE
        )
        if self._accuracy_history is None:
            self._accuracy_history = self._load_accuracy_history()
        return resolve_solar_scale(configured, self._accuracy_history)

    def _load_solar_regime_state(self) -> dict:
        """Load persisted solar-regime state; cold-start defaults on garbage."""
        try:
            with open(self._solar_regime_state_path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = None
        return solar_regime_deserialize(data)

    def _save_solar_regime_state(self, state: dict) -> None:
        """Write the solar-regime state to its JSON sidecar file."""
        try:
            with open(self._solar_regime_state_path, "w", encoding="utf-8") as fh:
                json.dump(state, fh)
        except OSError:
            _LOGGER.warning(
                "Could not write solar regime state to %s",
                self._solar_regime_state_path,
            )

    def _resolve_solar_regime(self, forecast_kwh: float, cfg) -> dict:
        """One-per-day solar-regime EWMA step; engaged flag for the gate.

        Runs inside an executor (sync file I/O when the sidecar state has not
        been loaded yet).  ``forecast_kwh`` is the day's total scaled solar
        forecast; the fraction is relative to the user's own usable band
        ``(soc_max - soc_min) * capacity``.  The update is date-guarded: the
        same-date call returns the input object unchanged and no write
        happens (no intra-day oscillation).
        """
        if self._solar_regime_state is None:
            self._solar_regime_state = self._load_solar_regime_state()
        band_kwh = cfg.capacity_kwh * (cfg.soc_max - cfg.soc_min) / 100.0
        self._solar_regime_band_kwh = band_kwh
        self._solar_regime_fraction = (
            forecast_kwh / band_kwh if band_kwh > 0.0 else None
        )
        state = update_regime(
            self._solar_regime_state, forecast_kwh, band_kwh,
            str(dt_util.now().date()),
        )
        if state is not self._solar_regime_state:
            self._solar_regime_state = state
            self._save_solar_regime_state(state)
        return state

    def _resolve_emaldo_entity(self, key: str, domain: str = "sensor") -> str | None:
        """Resolve an Emaldo entity_id from the entity registry.

        Emaldo constructs its entities' unique_ids from the coordinator's
        ``device_id`` on current versions and from ``home_id`` on older ones,
        so both bases are tried: ``{device_id}_{key}`` first, then
        ``{home_id}_{key}``.  This works for any Emaldo device model
        (Power Store, Power Core, …) regardless of the slugified device name.

        Args:
            key: The key suffix as used in the Emaldo unique_id (e.g. ``battery_soc``).
            domain: HA entity domain to look in (default ``"sensor"``; use
                    ``"switch"`` for switch entities).

        Returns:
            entity_id string, or None if not found.
        """
        emaldo_data = self.hass.data.get(EMALDO_DOMAIN)
        if not emaldo_data:
            return None
        # Use pinned entry if available, otherwise iterate
        entries = (
            [(self._emaldo_entry_id, emaldo_data[self._emaldo_entry_id])]
            if self._emaldo_entry_id and self._emaldo_entry_id in emaldo_data
            else emaldo_data.items()
        )
        registry = er.async_get(self.hass)
        for entry_id, entry_data in entries:
            coord = entry_data.get("power")  # EmaldoCoordinator — holds ids
            if coord is None:
                continue
            # Current ha-emaldo versions derive unique_ids from device_id;
            # legacy ones from home_id. Try both so auto-discovery works
            # across versions without hardcoding either scheme (#9).
            for uid_base in (
                getattr(coord, "device_id", None),
                getattr(coord, "home_id", None),
            ):
                if not uid_base:
                    continue
                unique_id = f"{uid_base}_{key}"
                entity_id = registry.async_get_entity_id(
                    domain, EMALDO_DOMAIN, unique_id
                )
                if entity_id:
                    return entity_id
        return None

    def _emaldo_stream_stale(self) -> bool | None:
        """Whether the linked Emaldo realtime stream is stale (wedged).

        Reads the ``stream_stale`` attribute of ``sensor.power_store_realtime_connection``
        (emaldo diagnostic sensor). ``None`` when the sensor is unavailable or
        the attribute is missing — the caller then decides whether to treat
        that as a hard skip or to proceed (see ``_push_schedule``).
        """
        entity_id = self._resolve_emaldo_entity("realtime_status")
        if entity_id is None:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        stale = state.attributes.get("stream_stale")
        if stale is None:
            return None
        return bool(stale)

    def _effective_grid_import_sensor(self) -> str | None:
        """Grid import sensor to use: explicit config override, else auto-discovered.

        Empty config => auto-discover the linked Emaldo unit's
        ``grid_import_today`` sensor (model-agnostic via the entity registry).
        Cached once resolved; a not-yet-available auto sensor is retried.
        """
        if self._grid_import_effective is not None:
            return self._grid_import_effective
        if self._grid_import_sensor:
            self._grid_import_effective = self._grid_import_sensor
            return self._grid_import_effective
        resolved = self._resolve_emaldo_entity("grid_import_today")
        if resolved is not None:
            self._grid_import_effective = resolved
        return resolved

    def _effective_grid_export_sensor(self) -> str | None:
        """Grid export sensor to use: explicit config override, else auto-discovered.

        Empty config => auto-discover the linked Emaldo unit's
        ``grid_export_today`` sensor (model-agnostic via the entity registry).
        """
        if self._grid_export_effective is not None:
            return self._grid_export_effective
        if self._grid_export_sensor:
            self._grid_export_effective = self._grid_export_sensor
            return self._grid_export_effective
        resolved = self._resolve_emaldo_entity("grid_export_today")
        if resolved is not None:
            self._grid_export_effective = resolved
        return resolved

    def _get_battery_soc(self) -> float | None:
        """Read current battery SoC, auto-discovered from the selected Emaldo entry."""
        sensor_id = self._resolve_emaldo_entity("battery_soc")
        if not sensor_id:
            if self._ha_started:
                _LOGGER.warning(
                    "Battery SoC sensor could not be auto-discovered from the Emaldo integration"
                )
            return None
        state = self.hass.states.get(sensor_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    def _read_emaldo_sensor_float(self, key: str) -> float | None:
        """Read a float value from an Emaldo sensor by emaldo key."""
        sensor_id = self._resolve_emaldo_entity(key)
        if not sensor_id:
            return None
        state = self.hass.states.get(sensor_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    def _read_external_solar_kwh(self) -> float | None:
        """Read the configured actual-solar counter, normalized to kWh.

        Returns None when not configured, unavailable, non-numeric, or the
        unit is neither Wh nor kWh — the caller decides fallback vs skip.
        """
        sensor_id = self.config.get(CONF_SOLAR_ACTUAL_SENSOR, "")
        if not sensor_id:
            return None
        state = self.hass.states.get(sensor_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return None
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return None
        return normalize_to_kwh(value, state.attributes.get("unit_of_measurement"))

    # ── Auto base load ────────────────────────────────────────────────

    async def _fetch_auto_base_load_kw(self) -> float:
        """Return auto-tuned base load kW from 14-day HA recorder statistics.

        Queries the daily ``mean`` of the configured household load power sensor
        (W, ``state_class: measurement``) over the last 14 days, converts to kW,
        and returns the 7-day rolling average clamped to ±50 % of the configured
        ``base_load_kw``.

        Configure with a combined household load power sensor in Watts, e.g.
        ``sensor.emhass_combined_power``.

        Falls back to the configured ``base_load_kw`` if:
        - auto-tune is disabled,
        - no sensor is configured,
        - the recorder component is unavailable, or
        - fewer than 3 days of data exist.
        """
        configured = self.config.get(CONF_BASE_LOAD_KW, DEFAULT_BASE_LOAD_KW)
        if not self.config.get(CONF_AUTO_BASE_LOAD, DEFAULT_AUTO_BASE_LOAD):
            return configured

        load_sensor = self.config.get(CONF_LOAD_ENERGY_SENSOR, DEFAULT_LOAD_ENERGY_SENSOR)
        if not load_sensor:
            _LOGGER.debug("Auto base load: no sensor configured, using %.2f kW", configured)
            return configured

        try:
            from homeassistant.components.recorder import get_instance  # noqa: PLC0415
            from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
                statistics_during_period,
            )
        except ImportError:
            _LOGGER.debug("Recorder not available — using configured base_load_kw")
            return configured

        now = dt_util.now()
        start = now - timedelta(days=14)
        try:
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                start,
                None,
                {load_sensor},
                "day",
                None,
                {"mean"},
            )
        except Exception:
            _LOGGER.debug(
                "Recorder query failed — using configured base_load_kw", exc_info=True
            )
            return configured

        rows = stats.get(load_sensor, [])
        # mean is in W; convert to kW and keep only positive (load) values
        daily_kw = [row["mean"] / 1000.0 for row in rows if row.get("mean") is not None and row["mean"] > 0]

        if len(daily_kw) < 3:
            _LOGGER.debug(
                "Auto base load: only %d days of data (need ≥3) — using %.2f kW",
                len(daily_kw),
                configured,
            )
            return configured

        window = daily_kw[-7:]
        avg_kw = sum(window) / len(window)
        lo = configured * 0.5
        hi = configured * 2.0
        result = max(lo, min(hi, avg_kw))
        _LOGGER.info(
            "Auto base load: %d-day window, daily avg=%.3f kW "
            "(configured=%.3f kW, clamped [%.3f, %.3f]) → %.3f kW",
            len(window),
            avg_kw,
            configured,
            lo,
            hi,
            result,
        )
        return result

    # ── Plan accuracy ─────────────────────────────────────────────────

    def _compute_plan_accuracy(self, now_slot: int) -> dict | None:
        """Compare planned vs actual energy for slots elapsed since the last run.

        Sums planned charge/discharge/solar kWh from the previous optimizer
        result for the elapsed slots and compares with the delta of actual
        Emaldo sensor readings since the last run snapshot.

        Returns None if insufficient data (no prior result or no elapsed slots).
        """
        if (
            self._last_result is None
            or self._last_run_slot is None
            or self._last_run_initial_soc is None
            or now_slot <= self._last_run_slot
        ):
            return None

        cfg = self._build_battery_config()
        capacity = cfg.capacity_kwh

        slot_plan = {sp.index: sp for sp in self._last_result.slots}
        planned_discharge = 0.0
        planned_charge = 0.0
        planned_solar = 0.0
        elapsed = 0
        prev_soc: float | None = self._last_run_initial_soc

        for s in range(self._last_run_slot, now_slot):
            sp = slot_plan.get(s)
            if sp is None:
                prev_soc = None
                elapsed += 1
                continue
            if prev_soc is not None:
                soc_delta = sp.soc_after - prev_soc
                kwh = abs(soc_delta) * capacity / 100.0
                if sp.action in ("charge", "charge_floor"):
                    planned_charge += kwh
                elif sp.action == "discharge":
                    planned_discharge += kwh
            planned_solar += sp.solar_kw * 0.25
            prev_soc = sp.soc_after
            elapsed += 1

        snap = self._last_run_actual_snapshot or {}
        ext_now = self._read_external_solar_kwh()
        solar_source = resolve_solar_source(
            self.config.get(CONF_SOLAR_ACTUAL_SENSOR, "") != "",
            "solar_ext" in snap and snap["solar_ext"] is not None,
            ext_now is not None,
        )
        if solar_source == "skip":
            _LOGGER.debug(
                "External solar sensor (%s) unavailable — omitting solar "
                "accuracy portion; discharge/charge still recorded",
                self.config.get(CONF_SOLAR_ACTUAL_SENSOR, ""),
            )
            # Keep discharge/charge accuracy even when the external solar counter
            # is unreadable: only the solar actuals are omitted below (emaldo_pairs
            # / external block require their respective source). This keeps the
            # plan-accuracy sensor populated through solar-sensor outages instead
            # of dropping to unknown (issue #10).

        accuracy: dict = {
            "elapsed_slots": elapsed,
            "planned_discharge_kwh": round(planned_discharge, 3),
            "planned_charge_kwh": round(planned_charge, 3),
            "planned_solar_kwh": round(planned_solar, 3),
            "solar_scale_used": round(self._last_result_solar_scale, 3),
            "solar_source": solar_source,
            "last_run": self._last_run.isoformat() if self._last_run else None,
        }

        emaldo_pairs = [
            ("battery_discharged_today", "discharge"),
            ("battery_charged_today", "charge"),
        ]
        if solar_source == "emaldo":
            emaldo_pairs.append(("solar_energy_today", "solar"))
        for emaldo_key, snap_key in emaldo_pairs:
            actual = self._read_emaldo_sensor_float(emaldo_key)
            if actual is not None and snap_key in snap and snap[snap_key] is not None:
                delta = actual - snap[snap_key]
                # Guard against midnight sensor reset (values drop back to 0)
                if delta >= -0.1:
                    actual_kwh = round(max(delta, 0.0), 3)
                    accuracy[f"actual_{snap_key}_kwh"] = actual_kwh
                    accuracy[f"{snap_key}_error_kwh"] = round(
                        actual_kwh - accuracy[f"planned_{snap_key}_kwh"], 3
                    )
                else:
                    # Daily counter reset within the window: the snapshot was
                    # taken pre-reset (midnight run) so the counter is now lower.
                    # The pre-reset fraction is unmeasurable via daily counters —
                    # use the post-reset accumulation as best-effort actual and
                    # flag the window so consumers can distinguish it.
                    actual_kwh = round(max(actual, 0.0), 3)
                    accuracy[f"actual_{snap_key}_kwh"] = actual_kwh
                    accuracy[f"{snap_key}_error_kwh"] = round(
                        actual_kwh - accuracy[f"planned_{snap_key}_kwh"], 3
                    )
                    accuracy[f"{snap_key}_reset_crossed"] = True

        if solar_source == "external":
            ext_delta, ext_reset = counter_delta_kwh(snap["solar_ext"], ext_now)
            accuracy["actual_solar_kwh"] = round(ext_delta, 3)
            accuracy["solar_error_kwh"] = round(
                ext_delta - accuracy["planned_solar_kwh"], 3
            )
            if ext_reset:
                accuracy["solar_reset_crossed"] = True

        return accuracy

    # ── Accuracy history (persisted JSON sidecar) ──────────────────────

    _ACCURACY_HISTORY_MAX_RECORDS = 1000
    _ACCURACY_HISTORY_MAX_AGE_DAYS = 60

    # Startup run — short grace, then retry while Emaldo SoC is unreadable.
    _STARTUP_GRACE_S = 15
    _STARTUP_RETRY_DELAY_S = 30
    _STARTUP_MAX_RETRY_DELAY_S = 300
    # Startup runs that reached run_optimizer but produced no plan (no
    # prices, parse error, SoC dropped out) before the startup retry gives
    # up and leaves the field to the periodic checkpoint.  12 runs at the
    # capped 300 s cadence is about an hour; a misconfigured price source
    # must not log an ERROR every five minutes forever.
    _STARTUP_MAX_FAILED_RUNS = 12

    # Set by async_shutdown; a class default so it exists on every instance.
    _shut_down: bool = False

    def _load_accuracy_history(self) -> list[dict]:
        """Load persisted accuracy history from the JSON sidecar file."""
        try:
            with open(self._accuracy_history_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, list):
                return []
            return [r for r in data if isinstance(r, dict)]
        except (OSError, ValueError):
            return []

    def _save_accuracy_history(self) -> None:
        """Write the accuracy history to the JSON sidecar file."""
        try:
            with open(self._accuracy_history_path, "w", encoding="utf-8") as fh:
                json.dump(self._accuracy_history or [], fh)
        except OSError:
            _LOGGER.warning(
                "Could not write accuracy history to %s", self._accuracy_history_path
            )

    def _load_runtime_state(self) -> dict | None:
        """Load persisted last-run runtime state; None when unusable."""
        try:
            with open(self._runtime_state_path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _save_runtime_state(self) -> None:
        """Persist the current last-run plan + snapshot for restart survival."""
        if not self._last_result or self._last_run_slot is None or not self._last_run:
            return
        try:
            with open(self._runtime_state_path, "w", encoding="utf-8") as fh:
                json.dump(
                    serialize_runtime(
                        last_run_slot=self._last_run_slot,
                        last_run_initial_soc=self._last_run_initial_soc,
                        last_run_scale=self._last_result_solar_scale,
                        last_run_ts=self._last_run.isoformat(),
                        snapshot=self._last_run_actual_snapshot or {},
                        plan_slots=prune_plan_slots(
                            self._last_result.slots, self._last_run_slot
                        ),
                        last_push_ok_at=(
                            self._last_push_ok_at.isoformat()
                            if self._last_push_ok_at else None
                        ),
                    ),
                    fh,
                )
        except OSError:
            _LOGGER.warning(
                "Could not write last-run runtime state to %s",
                self._runtime_state_path,
            )

    @staticmethod
    def _sell_back_to_grid_marker_name(entry_id: str) -> str:
        """Filename of the restart marker for one config entry.

        Scoped by entry id because the switch is per entry: with one shared
        filename, two entries on the same Emaldo device would each clear the
        other's enable and latch off a marker the other entry had already
        cleared.
        """
        return f"battery_optimizer_sell_back_to_grid_{entry_id}.json"

    @staticmethod
    def _manual_sell_marker_name(entry_id: str) -> str:
        """Filename of the forced-sell restart marker for one config entry.

        Scoped by entry id for the same reason the sell-back marker is: the
        switch belongs to one entry's Emaldo device, so a shared filename would
        let one entry's recovery stop the other entry's sale.
        """
        return f"battery_optimizer_manual_sell_{entry_id}.json"

    def _load_sell_back_to_grid_state(self) -> bool | None | object:
        """Read the restart marker.

        True/False for a readable marker, None when there is no marker file at
        all, _SELL_BACK_MARKER_UNREADABLE when a file is there but is not a
        marker (truncated write, hand edit, wrong shape).  The last two must
        stay distinct - see the sentinel's comment.
        """
        data = marker_io.read_json_marker(self._sell_back_to_grid_state_path)
        if data is None:
            return None
        if marker_io.is_unreadable(data):
            return _SELL_BACK_MARKER_UNREADABLE
        value = data.get("we_enabled")
        return value if isinstance(value, bool) else _SELL_BACK_MARKER_UNREADABLE

    def _write_sell_back_to_grid_marker(self, enabled: bool) -> None:
        """Write the marker atomically.  Raises OSError on failure.

        Atomicity is the whole point: a plain open(path, "w") truncates in
        place, so a power cut part way through json.dump leaves a partial file
        that reads back as corrupt - and a corrupt read is not "nothing to
        restore", so that window is exactly the one this marker exists to
        cover.
        """
        marker_io.atomic_write_json(
            self._sell_back_to_grid_state_path,
            {"we_enabled": enabled, "at": dt_util.now().isoformat()},
        )

    def _persist_sell_back_to_grid_state(self, force: bool = False) -> None:
        """Record that we left Sell back to grid on, for restart recovery.

        force lets the window-open path write the marker before the enable has
        been verified, so a crash in between leaves a marker (one redundant
        turn_off at the next startup) instead of an enable nobody recorded.
        _sell_back_to_grid_saved is still only set once the switch is on.

        Called from the window-open path only — nothing re-persists on a later
        tick, deliberately: a config dir that cannot be written to would then
        retry a doomed fsync once per 5-minute tick for the life of the
        install.  The consequence is spelled out in the OSError branch.
        """
        if not (force or self._sell_back_to_grid_saved):
            return
        try:
            self._write_sell_back_to_grid_marker(True)
        except OSError:
            # ERROR, not warning: nothing retries this write, so the window
            # flips the switch with no marker on disk and only the in-memory
            # flag knows.  A clean unload still restores it, but an unclean
            # restart from here strands the switch ON with no record anywhere.
            # Nothing to do about it from here — re-persisting per tick would
            # not help this session either, and would spam the log.
            _LOGGER.error(
                "Could not persist sell-back-to-grid state to %s",
                self._sell_back_to_grid_state_path,
            )

    def _clear_sell_back_to_grid_state(self) -> None:
        """Drop the recovery marker once the switch is back the user's way."""
        try:
            os.remove(self._sell_back_to_grid_state_path)
        except FileNotFoundError:
            return
        except OSError as err:
            # An undeletable marker is still readable, so every later boot
            # would re-issue turn_off forever.  Overwrite it with the disabled
            # marker instead: the restore then latches on read and never
            # touches the switch again.
            _LOGGER.warning(
                "Could not remove sell-back-to-grid state at %s (%s); writing "
                "the disabled marker instead",
                self._sell_back_to_grid_state_path, err,
            )
            try:
                self._write_sell_back_to_grid_marker(False)
            except OSError:
                _LOGGER.error(
                    "Could not clear sell-back-to-grid state at %s",
                    self._sell_back_to_grid_state_path,
                )

    def _read_manual_sell_marker(self) -> Any:
        """Read the forced-sell restart marker.

        None when there is no marker file, marker_io.MARKER_UNREADABLE when a
        file is there but is not a marker.  The two must stay distinct.
        """
        return marker_io.read_json_marker(self._manual_sell_state_path)

    def _write_manual_sell_marker(self, payload: dict[str, Any]) -> None:
        """Write the forced-sell marker atomically.  Raises OSError on failure."""
        marker_io.atomic_write_json(self._manual_sell_state_path, payload)

    @staticmethod
    def _is_quarantined_sale_marker(marker: dict[str, Any]) -> bool:
        """True for the quarantine payload written over an undeletable marker.

        The quarantine is a marker that parses but carries an EMPTY window:
        a real marker always carries the window the sale was started for,
        and the start path refuses an empty window before it writes one.
        """
        return not marker["served_window"]

    async def _write_sale_marker(
        self, started_at: datetime | None, window: tuple[int, ...]
    ) -> None:
        """Record that a sale is running, for the restart recovery.

        Called wherever a sale is OBSERVED running - the start read-back,
        and the later transition where the switch is first seen on - so the
        invariant "a running sale always has a marker" holds by
        construction rather than by timing.

        The marker names the SALE, not the plan of the moment: started_at
        is when the sale was started and window is the window it was
        started for.  The current plan's window is not usable here - it may
        have lost its window (a running sale with no marker is the #30
        orphan) or moved it (and then the window the sale was actually for
        would lose its protection against a second sale).

        window_end is the START of the slot after the window's last one
        ((window[-1] + 1) * 15 min after midnight) on the day the window
        belongs to.  It is the end of the window - and it is at most one
        tick STRICTER than the live rule, which is the safe direction: the
        live rule's `now_slot > window[-1]` cannot fire for a window that
        includes the day's last slot (now_slot is 0-95, so it is never
        greater than 95); such a window is stopped by the live rule at the
        first tick after the midnight wrap instead, via `now_slot <
        window[0]`.  That gap in the live rule is pre-existing and is NOT
        changed here.

        DST: the arithmetic keeps started_at.tzinfo and adds a plain
        timedelta to the WALL clock, exactly like the slot rule
        itself.  dt_util.now() hands out a ZoneInfo, and a ZoneInfo
        recomputes its offset from the resulting wall time, so the
        start-of-day offset is NOT carried over.  Checked against the
        rule's own close instant - the first absolute instant whose
        local slot index passes the window's last slot - this lands
        on exactly that instant for every slot of a normal day and
        of the autumn transition (04:00 -> 03:00), the ambiguous
        hour included.

        The exception is the spring-forward day's non-existent local
        hour (03:00-03:59): ZoneInfo resolves the gap with the
        pre-transition offset, so window_end lands 15/30/45 minutes
        after the instant the local clock actually jumps past slots
        12/13/14 (04:00 local).  The rule closes those windows at
        that jump and this closes them a quarter of an hour later -
        and those slots never occur locally on that day anyway,
        because the clock skips them.  A fixed-offset tzinfo would
        be an hour out on BOTH transition days; HA never uses one.
        """
        if started_at is None or not window:
            # Nothing to record: without the sale's own start instant and
            # window there is no marker to write, and an EMPTY window is
            # the quarantine discriminator, so it must never be written.
            # A real sale always has both - the start path refuses an
            # empty window and records the instant with it - so this is a
            # bug signal, not a normal case.
            _LOGGER.warning(
                "Not writing the forced-sell marker: no start instant or "
                "no window for the running sale",
            )
            return
        window_end = datetime.combine(
            started_at.date(), datetime.min.time(), tzinfo=started_at.tzinfo
        ) + timedelta(minutes=15 * (window[-1] + 1))
        try:
            await self.hass.async_add_executor_job(
                self._write_manual_sell_marker,
                sale_state.build_sale_marker(
                    started_at, list(window), window_end
                ),
            )
            # Re-arm the reconcile: a marker now exists, so the latch
            # must not claim the reconcile has settled.  Without this,
            # a failed turn_off later in the session would leave the
            # marker on disk with the reconcile latched, and the sale
            # would never be re-adopted or retried.
            self._manual_sell_reconciled = False
        except OSError as err:
            # The sale is running and the marker could not be written.  Log
            # it and carry on: refusing to sell would be the worse outcome,
            # and a restart in the meantime is no worse than no marker at
            # all.
            _LOGGER.error(
                "Could not write the forced-sell restart marker at %s: %s",
                self._manual_sell_state_path, err,
            )

    def _clear_manual_sell_marker(self) -> None:
        """Remove the forced-sell marker.  Missing file is not an error.

        An undeletable marker is still readable, so it would be re-decided
        on every boot.  It is quarantined in place instead: overwritten
        with a payload that means "nothing to restore".  The delete is
        attempted first, so a transient deletion failure is still retried -
        the next clear attempt removes the file for real.
        """
        try:
            os.remove(self._manual_sell_state_path)
        except FileNotFoundError:
            return
        except OSError as err:
            _LOGGER.warning(
                "Could not remove the forced-sell marker at %s (%s); "
                "quarantining it instead",
                self._manual_sell_state_path, err,
            )
            try:
                self._write_manual_sell_marker(_QUARANTINED_SALE_MARKER)
            except OSError:
                _LOGGER.error(
                    "Could not quarantine the forced-sell marker at %s",
                    self._manual_sell_state_path,
                )

    async def _restore_sell_back_to_grid_after_restart(self) -> None:
        """Put Sell back to grid back off after a restart mid-window.

        async_shutdown cannot await, so a power loss skips every in-session
        restore path.  This runs off the persisted marker alone and is
        idempotent: no marker means nothing to undo.

        Driven from run_optimizer *and* from the 5-min forced-sell tick.  The
        startup watcher cannot call run_optimizer while Emaldo's SoC is
        still unreadable after a reboot - precisely the state a
        reboot during a sell window leaves behind - so with run_optimizer as
        the only caller the switch stayed ON for up to optimizer_interval.

        Retried until it settles.  The one-shot guard latches only on a genuine
        "no marker": never on a marker that could not be read, which would
        switch this safety net off for the rest of the session, and never on a
        service call that failed or timed out, which keeps the marker so the
        next tick tries again rather than stranding the switch ON.

        Takes _forced_sell_lock so the actuator cannot be flipping the switch
        at the same moment; the lock is not reentrant, so callers reach this
        without holding it.  Deliberately does NOT call
        _restore_sell_back_to_grid: that is keyed on the in-memory flag, which
        is exactly what the restart lost.
        """
        if self._sell_back_to_grid_restored:
            return
        marker = await self.hass.async_add_executor_job(
            self._load_sell_back_to_grid_state
        )
        if marker is _SELL_BACK_MARKER_UNREADABLE:
            _LOGGER.error(
                "Sell back to grid marker at %s could not be read; not treating "
                "that as 'nothing to restore' - retrying on the next tick",
                self._sell_back_to_grid_state_path,
            )
            return
        if not marker:
            self._sell_back_to_grid_restored = True
            return
        async with self._forced_sell_lock:
            # A running sale needs this prerequisite: pulling it out would
            # make Emaldo refuse or abort the sale.  The plan alone cannot
            # tell us after a reboot -- there is no plan yet, which is exactly
            # the state a reboot during a sell window leaves behind -- so the
            # sale marker and the Manual selling switch are consulted as
            # well.  The rule lives in _may_withdraw_sell_back_prerequisite.
            sale_raw = await self.hass.async_add_executor_job(
                self._read_manual_sell_marker
            )
            if not self._may_withdraw_sell_back_prerequisite(sale_raw):
                _LOGGER.info(
                    "Sell back to grid left on: a manual sale may still be "
                    "running (restart recovery), restoring once it closes"
                )
                return
            # Turning the switch off mid-window withdraws the very
            # prerequisite the running sale depends on, so Emaldo would then
            # refuse the sale.  Leave the marker so the window's own teardown -
            # or the tick after the window closes - handles the restore.  No
            # plan at all means no live window, and the stranded switch is
            # exactly the case this feature exists for.
            result = getattr(self, "_last_result", None)
            window = getattr(result, "sell_slots", None) or []
            if window:
                now = dt_util.now()
                now_slot = int(now.hour * 4 + now.minute // 15)
                if window[0] <= now_slot <= window[-1]:
                    _LOGGER.info(
                        "Sell back to grid left on: forced-sell window is live "
                        "(slots %s-%s), restoring once it closes",
                        window[0], window[-1],
                    )
                    return
            sell_back_id = self._sell_back_to_grid_switch_id()
            try:
                # Bounded: the lock is held across this call, so a wedged
                # switch.turn_off would otherwise stall the first optimizer run
                # and every forced-sell tick queued behind it, with no clue.
                await asyncio.wait_for(
                    self.hass.services.async_call(
                        "switch", "turn_off", {"entity_id": sell_back_id},
                        blocking=True,
                    ),
                    timeout=_SELL_BACK_RESTORE_TIMEOUT_S,
                )
            except (TimeoutError, asyncio.TimeoutError) as err:
                _LOGGER.error(
                    "Timed out after %ss restoring %s to off after an unclean "
                    "restart; keeping the marker and retrying on the next tick: %s",
                    _SELL_BACK_RESTORE_TIMEOUT_S, sell_back_id, err,
                )
                return
            except Exception as err:  # noqa: BLE001
                _LOGGER.error(
                    "Failed to restore %s to off after an unclean restart, "
                    "retrying on the next tick: %s", sell_back_id, err,
                )
                return  # keep the marker so the next attempt retries
            await self.hass.async_add_executor_job(
                self._clear_sell_back_to_grid_state
            )
            self._sell_back_to_grid_restored = True
            _LOGGER.info(
                "Restored %s to off after an unclean restart", sell_back_id
            )

    def _may_withdraw_sell_back_prerequisite(self, sale_raw: Any) -> bool:
        """Whether the Sell back to grid prerequisite may be withdrawn.

        The prerequisite is needed by a running manual sale: pulling it out
        makes Emaldo refuse or abort the sale.  So it is withdrawn only when
        we are sure no sale of ours may still be running.

        The rule, in order:

        - a QUARANTINED marker (an undeletable file that was overwritten
          with the empty-window payload) says our sale was CONFIRMED
          stopped: proceed, whatever the switch reads.  An "on" there is
          stale, or it is another entry's sale.
        - a DOUBTFUL marker (unreadable or unusable) says nothing and
          contradicts nothing: change nothing and keep retrying.  Doubt
          must never be the thing that acts.
        - the *Manual selling* switch is the DIRECT evidence of a running
          sale, and it does not depend on the marker at all: an "on" keeps
          the prerequisite in place.
        - our own usable marker says a sale of ours WAS running, so it may
          still be: it takes a definite "off" from the switch to confirm
          that it ended.  An unknown switch state is not that confirmation
          - right after a reboot the Emaldo entities are not there yet, and
          that is exactly when the sale marker exists.
        - otherwise we have no record of a sale of ours, and a switch that
          does not read "on" means nothing is selling: the stranded
          prerequisite can go back the user's way.
        """
        usable = False
        if sale_raw is not None:
            if marker_io.is_unreadable(sale_raw):
                return False
            marker = sale_state.parse_sale_marker(sale_raw)
            if marker is None:
                return False
            if self._is_quarantined_sale_marker(marker):
                return True
            usable = True
        switch_state = self._manual_selling_switch_state()
        if switch_state == "on":
            return False
        if usable and switch_state != "off":
            return False
        return True

    async def _restore_manual_selling_after_restart(self) -> None:
        """Reconcile the forced-sell marker after a restart.

        The counterpart of _restore_sell_back_to_grid_after_restart, for the
        sale switch.  Takes _forced_sell_lock so it cannot race the actuator;
        the lock is not reentrant, so callers reach this without holding it.

        Unlike the sell-back restore this one interrupts a running sale when
        its window has closed - turning the *Manual selling* switch off stops
        the sale.  The sell-back prerequisite is NOT withdrawn while a sale
        may be running: the sell-back restore asks
        _may_withdraw_sell_back_prerequisite first, and that keeps the
        prerequisite in place unless the sale is known to be over.
        """
        async with self._forced_sell_lock:
            await self._reconcile_manual_selling_marker_locked(dt_util.now())

    async def _restore_runtime_state(self) -> None:
        """Rehydrate the previous run's plan + snapshot after an HA restart.

        Idempotent. Stale-day payloads (rebuild_runtime returns None) leave the
        coordinator in the normal cold-start state (accuracy needs 2 runs).
        File I/O runs on the executor — never blocks the event loop.
        """
        if self._runtime_state_restored:
            return
        self._runtime_state_restored = True
        data = await self.hass.async_add_executor_job(self._load_runtime_state)
        restored = rebuild_runtime(data, dt_util.now()) if data else None
        if restored is None:
            _LOGGER.info(
                "No usable last-run runtime state — accuracy chain starts fresh"
            )
            return
        self._last_run_slot = restored["last_run_slot"]
        self._last_run_initial_soc = restored["last_run_initial_soc"]
        self._last_result_solar_scale = restored["last_run_scale"]
        self._last_run = dt_util.parse_datetime(restored["last_run"])
        self._last_run_actual_snapshot = dict(restored["snapshot"])
        self._last_result = OptimizationResult(
            slots=[
                SlotPlan(
                    index=e[0],
                    action=e[1],
                    slot_value=0,
                    buy_price=0.0,
                    sell_price=0.0,
                    soc_after=e[2],
                    solar_kw=e[3],
                )
                for e in restored["plan_slots"]
            ]
        )
        # The saved plan starts at the slot of the last run, but every reader
        # indexes slots[] by slot of day: fill the hours before it, as a normal
        # run does with its untouched past slots.
        self._last_result.slots[:0] = [
            SlotPlan(
                index=i,
                action="none",
                slot_value=0,
                buy_price=0.0,
                sell_price=0.0,
                soc_after=restored["last_run_initial_soc"],
            )
            for i in range(self._last_result.slots[0].index)
        ]
        # Last-known SoC guard: the last plan slot's projected end-SoC is the
        # most recent value the optimizer has.  Restoring it lets the SoC guard
        # fall back instead of skipping when Emaldo has not yet published its
        # initial reading at an HA restart (Optimizer boots faster).  The next
        # successful read overwrites it with the measured value.
        self._last_known_soc = restored["plan_slots"][-1][2]
        self._soc_live_read_done = False  # fresh session — no live read yet
        self._ran_this_session = False     # no run completed this session yet
        # Issue #36: the device keeps its schedule across our restart, so the
        # last accepted push is still the last accepted push.  Without this
        # the first unchanged-plan checkpoint after every restart re-pushes
        # for "no_successful_push".
        restored_push = restored.get("last_push_ok_at")
        if restored_push and self._last_push_ok_at is None:
            try:
                self._last_push_ok_at = datetime.fromisoformat(restored_push)
                self._last_push_at = self._last_push_ok_at
            except ValueError:
                pass
        _LOGGER.info(
            "Restored last-run runtime state: slot %d, %d plan slots, scale %.3f",
            self._last_run_slot,
            len(restored["plan_slots"]),
            self._last_result_solar_scale,
        )

    def _prune_accuracy_history(self) -> None:
        """Drop records older than the retention window and cap the list."""
        cutoff = (
            dt_util.now() - timedelta(days=self._ACCURACY_HISTORY_MAX_AGE_DAYS)
        ).isoformat()
        self._accuracy_history = [
            r
            for r in self._accuracy_history
            if r.get("ts", "") >= cutoff
        ][-self._ACCURACY_HISTORY_MAX_RECORDS:]

    def _accuracy_summary(self) -> dict:
        """Rolling summary of planned-vs-actual accuracy over the window.

        ``solar_error_kwh`` sign convention: ``actual - planned``. Negative
        error = actual below forecast (forecast over-optimistic); positive =
        actual above forecast (forecast conservative, e.g. P10).
        """
        hist = self._accuracy_history or []
        if not hist:
            return {"runs": 0, "window_days": 0.0, "mean_solar_error_kwh": None}

        solar_errs = [
            r["solar_error_kwh"]
            for r in hist
            if isinstance(r.get("solar_error_kwh"), (int, float))
        ]
        disch_errs = [
            r["discharge_error_kwh"]
            for r in hist
            if isinstance(r.get("discharge_error_kwh"), (int, float))
        ]
        span_days = 0.0
        timestamps = [r.get("ts", "") for r in hist if r.get("ts")]
        if len(timestamps) >= 2:
            try:
                t0 = dt_util.parse_datetime(timestamps[0])
                t1 = dt_util.parse_datetime(timestamps[-1])
                if t0 and t1:
                    span_days = round((t1 - t0).total_seconds() / 86400, 1)
            except (TypeError, ValueError):
                pass

        summary: dict[str, Any] = {
            "runs": len(hist),
            "window_days": span_days,
            "mean_solar_error_kwh": (
                round(sum(solar_errs) / len(solar_errs), 3) if solar_errs else None
            ),
            "solar_under_forecast_runs": sum(1 for e in solar_errs if e < 0),
            "solar_over_forecast_runs": sum(1 for e in solar_errs if e > 0),
        }
        if disch_errs:
            summary["mean_discharge_error_kwh"] = round(
                sum(disch_errs) / len(disch_errs), 3
            )
        return summary

    async def _record_accuracy(self, accuracy: dict) -> None:
        """Persist one planned-vs-actual record and refresh the summary.

        The summary is injected into ``accuracy["accuracy_history"]`` so the
        Plan Accuracy sensor exposes the rolling trend without extra entities.
        """
        if self._accuracy_history is None:
            self._accuracy_history = await self.hass.async_add_executor_job(
                self._load_accuracy_history
            )
        self._accuracy_history.append(
            {
                "ts": dt_util.now().isoformat(timespec="seconds"),
                "elapsed_slots": accuracy.get("elapsed_slots"),
                "planned_solar_kwh": accuracy.get("planned_solar_kwh"),
                "actual_solar_kwh": accuracy.get("actual_solar_kwh"),
                "solar_error_kwh": accuracy.get("solar_error_kwh"),
                "solar_scale_used": accuracy.get("solar_scale_used"),
                "solar_source": accuracy.get("solar_source"),
                "solar_reset_crossed": accuracy.get("solar_reset_crossed"),
                "planned_discharge_kwh": accuracy.get("planned_discharge_kwh"),
                "actual_discharge_kwh": accuracy.get("actual_discharge_kwh"),
                "discharge_error_kwh": accuracy.get("discharge_error_kwh"),
            }
        )
        self._prune_accuracy_history()
        accuracy["accuracy_history"] = self._accuracy_summary()
        await self.hass.async_add_executor_job(self._save_accuracy_history)

    # ── Realized cost history ───────────────────────────────────────
    def _load_cost_history(self) -> list[dict]:
        """Load the persisted cost-history sidecar (empty list if absent)."""
        try:
            with open(self._cost_history_path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def _save_cost_history(self) -> None:
        """Persist the in-memory cost history to the JSON sidecar."""
        try:
            with open(self._cost_history_path, "w", encoding="utf-8") as fh:
                json.dump(self._cost_history, fh)
        except OSError:
            _LOGGER.warning(
                "Could not write cost history to %s", self._cost_history_path
            )

    async def async_restore_cost_history(self) -> None:
        """Eagerly load the persisted cost-history sidecar (idempotent).

        Called at setup so the realized-cost sensors publish the persisted
        series immediately instead of falling back to 0.0 until the first
        15-minute capture tick reloads the sidecar.
        """
        if self._cost_history is None:
            self._cost_history = await self.hass.async_add_executor_job(
                self._load_cost_history
            )
        if self._savings is None:
            self._savings = await self.hass.async_add_executor_job(
                self._load_savings
            )

    # ── Battery savings ─────────────────────────────────────────────
    def _load_savings(self) -> dict:
        """Load the running savings total (``{total, since, slots}``)."""
        try:
            with open(self._savings_path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("total"), (int, float)):
                return data
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        return {"total": 0.0, "since": None, "slots": 0}

    def _save_savings(self) -> None:
        """Persist the running savings total."""
        try:
            with open(self._savings_path, "w", encoding="utf-8") as fh:
                json.dump(self._savings, fh)
        except OSError:
            _LOGGER.warning("Could not write savings to %s", self._savings_path)

    def _effective_battery_sensors(self) -> tuple[str | None, str | None, bool]:
        """Battery energy counters ``(in, out, is_ac)``.

        A configured pair is an AC meter on the battery circuit, used as is.
        Otherwise the linked Emaldo unit's daily battery counters, which count
        on the battery side (``is_ac`` False: converted with the efficiencies).
        """
        if self._battery_in_sensor and self._battery_out_sensor:
            return self._battery_in_sensor, self._battery_out_sensor, True
        return (
            self._resolve_emaldo_entity("battery_charged_today"),
            self._resolve_emaldo_entity("battery_discharged_today"),
            False,
        )

    def _battery_slot_kwh(
        self, accept_reset: bool = False
    ) -> tuple[float, float] | None:
        """AC energy into and out of the battery since the last capture.

        None when a counter is missing, unreadable or just seeded, or when a
        daily counter reset inside the slot (the slot is then left out of the
        savings rather than guessed).

        ``accept_reset`` is for the first slot of the day: a daily counter
        resets just after midnight, so its value after the reset is that
        slot's energy (#66).
        """
        in_sensor, out_sensor, is_ac = self._effective_battery_sensors()
        if not in_sensor or not out_sensor:
            return None
        in_now = self._read_counter_kwh(in_sensor)
        out_now = self._read_counter_kwh(out_sensor)
        if in_now is None or out_now is None:
            return None
        in_snap, out_snap = self._battery_in_snap, self._battery_out_snap
        self._battery_in_snap, self._battery_out_snap = in_now, out_now
        if in_snap is None or out_snap is None:
            return None
        in_delta, in_reset = counter_delta_kwh(in_snap, in_now)
        out_delta, out_reset = counter_delta_kwh(out_snap, out_now)
        if (in_reset and not reset_delta_usable(in_delta, accept_reset)) or (
            out_reset and not reset_delta_usable(out_delta, accept_reset)
        ):
            return None
        if not is_ac:
            charge_eff = float(self.config.get(CONF_CHARGE_EFFICIENCY, 0.9)) or 1.0
            discharge_eff = float(self.config.get(CONF_DISCHARGE_EFFICIENCY, 0.9))
            in_delta = in_delta / charge_eff
            out_delta = out_delta * discharge_eff
        return in_delta, out_delta

    def _read_counter_kwh(self, entity_id: str) -> float | None:
        """Read a cumulative energy counter entity and normalize to kWh."""
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            value = float(state.state)
        except (ValueError, TypeError):
            return None
        return normalize_to_kwh(value, state.attributes.get("unit_of_measurement"))

    async def _capture_cost_slot(self, now: datetime) -> None:
        """Record the realized cost of the 15-min slot that just elapsed.

        Fires aligned to :00/:15/:30/:45. Reads the import/export energy
        counters, diffs them against the previous snapshot (reset-safe via
        counter_delta_kwh), and prices the delta with the cached buy/sell
        vectors from the last optimizer run.

        The tick at ``now`` closes the slot that started 15 minutes earlier,
        so the record is indexed, priced and timestamped by that slot's
        start. The 00:00 tick therefore books 23:45-24:00 to the previous
        day, priced with the previous day's vectors (still cached until the
        00:01 checkpoint run replaces them).
        """
        import_sensor = self._effective_grid_import_sensor()
        export_sensor = self._effective_grid_export_sensor()
        if not import_sensor or not export_sensor:
            return
        # The slot this tick closes: the one that started 15 min ago. Step
        # back in UTC: wall-clock arithmetic on an aware datetime lands on a
        # non-existent time at the spring DST change and on the wrong 02:45
        # at the autumn one.
        slot_start = (
            now.astimezone(timezone.utc) - timedelta(minutes=15)
        ).astimezone(now.tzinfo)
        # New local day: slot indices restart at 0, so forget the dedupe key.
        # The counter snapshots are kept, so the first slot of the day is
        # recorded instead of being spent on re-seeding.
        slot_day = slot_start.date()
        if slot_day != self._cost_day:
            self._cost_day = slot_day
            self._cost_slot_written = None

        if self._cost_history is None:
            self._cost_history = await self.hass.async_add_executor_job(
                self._load_cost_history
            )

        import_kwh = self._read_counter_kwh(import_sensor)
        export_kwh = self._read_counter_kwh(export_sensor)
        if import_kwh is None or export_kwh is None:
            return

        if self._cost_import_snap is None or self._cost_export_snap is None:
            # First sample after (re)start or midnight — seed, no delta yet.
            self._cost_import_snap = import_kwh
            self._cost_export_snap = export_kwh
            self._battery_slot_kwh()  # seeds the battery counters alongside
            return

        import_delta, import_reset = counter_delta_kwh(
            self._cost_import_snap, import_kwh
        )
        export_delta, export_reset = counter_delta_kwh(
            self._cost_export_snap, export_kwh
        )
        self._cost_import_snap = import_kwh
        self._cost_export_snap = export_kwh
        slot = local_slot_index(slot_start)
        # A daily counter resets a few seconds after midnight, so the 00:15
        # tick sees the drop. The value after the reset is then the energy of
        # 00:00-00:15 (counter_delta_kwh returns it), short only of those few
        # seconds: record it rather than lose the first slot every day (#66).
        first_slot = slot == 0
        # Battery counters move in step with the grid counters, so their
        # delta always covers the same slot (or None if it cannot).
        battery_kwh = self._battery_slot_kwh(accept_reset=first_slot)
        # A reset in any other slot makes the delta unusable: the part before
        # the reset cannot be measured. So does a value too large for one
        # slot, which is a glitching counter and not a midnight restart.
        if (
            import_reset and not reset_delta_usable(import_delta, first_slot)
        ) or (export_reset and not reset_delta_usable(export_delta, first_slot)):
            return

        if slot == self._cost_slot_written:
            # Already recorded this 15-min slot (e.g. a duplicate tick or a
            # restart within the same slot). Never double-write — a second
            # record would both bloat the sensor attribute and double-count
            # the slot's realized cost in day_totals().
            _LOGGER.debug(
                "Cost capture skipped: slot %d already recorded", slot
            )
            return
        if self._cost_buy_prices is None or self._cost_sell_prices is None:
            _LOGGER.debug(
                "Cost capture skipped: no cached prices for slot %d", slot
            )
            return
        if not (0 <= slot < len(self._cost_buy_prices)):
            return
        buy = self._cost_buy_prices[slot]
        sell = self._cost_sell_prices[slot]

        # SoC and planned action for this slot
        soc = self._get_battery_soc()
        action = "unknown"
        if self._last_result is not None and 0 <= slot < len(self._last_result.slots):
            action = self._last_result.slots[slot].action

        # SoC delta (seed on first sample, same pattern as import/export snaps)
        soc_delta = 0.0
        if soc is not None:
            if self._cost_prev_soc is not None:
                soc_delta = round(soc - self._cost_prev_soc, 2)
            self._cost_prev_soc = soc

        cost = slot_cost(import_delta, export_delta, buy, sell)
        battery_fields: dict[str, Any] = {}
        if battery_kwh is not None:
            battery_in, battery_out = battery_kwh
            saving = battery_saving(
                import_delta, export_delta, battery_in, battery_out, buy, sell
            )["saving"]
            battery_fields = {
                "battery_in_kwh": round(battery_in, 4),
                "battery_out_kwh": round(battery_out, 4),
                "saving": saving,
            }
            if self._savings is None:
                self._savings = await self.hass.async_add_executor_job(
                    self._load_savings
                )
            self._savings["total"] = round(self._savings["total"] + saving, 4)
            self._savings["slots"] = int(self._savings.get("slots", 0)) + 1
            if not self._savings.get("since"):
                self._savings["since"] = slot_start.isoformat(timespec="seconds")
            await self.hass.async_add_executor_job(self._save_savings)
        self._cost_history.append(
            {
                "ts": slot_start.isoformat(timespec="seconds"),
                "slot": slot,
                "buy": round(buy, 4),
                "sell": round(sell, 4),
                "import_kwh": round(import_delta, 4),
                "export_kwh": round(export_delta, 4),
                "action": action,
                "soc": round(soc, 1) if soc is not None else None,
                "soc_delta": soc_delta,
                **cost,
                **battery_fields,
            }
        )
        self._cost_slot_written = slot
        self._cost_history = prune_history(self._cost_history, now)
        await self.hass.async_add_executor_job(self._save_cost_history)
        # Push the new record to all coordinator-backed entities (incl. cost sensors).
        self.async_update_listeners()

    async def _capture_run_snapshot(self, snapshot: dict) -> None:
        """Persist the last optimizer-run snapshot (last write wins)."""
        snapshot["_written"] = dt_util.now().isoformat(timespec="seconds")
        self._last_snapshot = snapshot
        if snapshot.get("planned"):
            # Keep a separate copy so a later skip checkpoint can overwrite
            # _last_snapshot without hiding the plan the exporter should use.
            self._last_planned_snapshot = snapshot
        try:
            await self.hass.async_add_executor_job(
                _write_json, self._snapshot_path, snapshot
            )
        except OSError:
            _LOGGER.warning(
                "Could not write run snapshot to %s", self._snapshot_path
            )

    async def export_plan_analysis(self) -> str | None:
        """Render the last run snapshot to a markdown analysis file.

        Prefers the most recent *planned* snapshot, falling back to the last
        snapshot of any kind. Returns the written path, or None when no
        snapshot exists / write fails.
        """
        snapshot = self._last_planned_snapshot or self._last_snapshot
        if snapshot is None:
            _LOGGER.warning(
                "No run snapshot available yet — run the optimizer first"
            )
            return None
        if not snapshot.get("planned"):
            _LOGGER.warning(
                "Last snapshot was a %s run with no schedule; press Run "
                "Optimizer first if you want the plan rendered",
                snapshot.get("state", "skipped"),
            )
        md = render_analysis(
            snapshot,
            currency=self.currency,
        )
        path = self.hass.config.path("battery_optimizer_analysis.md")
        try:
            await self.hass.async_add_executor_job(_write_text, path, md)
        except OSError:
            _LOGGER.exception("Could not write plan analysis to %s", path)
            return None
        _LOGGER.info("Plan analysis exported to %s", path)
        return path

    @property
    def battery_savings(self) -> dict[str, Any]:
        """Running battery savings: total, since, and the recent daily rate."""
        saved = self._savings or {"total": 0.0, "since": None, "slots": 0}
        recent, days = savings_over_days(
            self._cost_history, dt_util.now(), PAYBACK_RATE_DAYS
        )
        return {
            "total": saved["total"],
            "since": saved.get("since"),
            "slots": saved.get("slots", 0),
            "rate_per_day": round(recent / days, 4) if days >= 1 else None,
            "rate_days": days,
        }

    def _grid_rewards_total(self) -> float | None:
        """Grid-rewards income so far, from the configured or Emaldo sensor."""
        entity_id = self.config.get(
            CONF_GRID_REWARDS_SENSOR, DEFAULT_GRID_REWARDS_SENSOR
        ) or self._resolve_emaldo_entity("grid_rewards_total")
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        try:
            return float(state.state)
        except (TypeError, ValueError):
            return None

    @property
    def payback(self) -> dict[str, Any] | None:
        """Payback of the battery investment, or None without an investment.

        ``earned`` is the battery savings plus the grid-rewards income; the
        rate per day combines the savings rate with nothing for the rewards
        (their monthly payouts are too lumpy for a daily rate), so the date
        is a conservative estimate.
        """
        try:
            investment = float(self.config.get(CONF_BATTERY_INVESTMENT) or 0)
        except (TypeError, ValueError):
            investment = 0.0
        if investment <= 0:
            return None
        savings = self.battery_savings
        rewards = self._grid_rewards_total()
        earned = savings["total"] + (rewards or 0.0)
        remaining = max(investment - earned, 0.0)
        rate = savings["rate_per_day"]
        paid_off = None
        if remaining == 0:
            paid_off = dt_util.now().date().isoformat()
        elif rate and rate > 0:
            paid_off = (
                dt_util.now().date() + timedelta(days=round(remaining / rate))
            ).isoformat()
        return {
            "percent": round(earned / investment * 100, 1),
            "investment": investment,
            "earned": round(earned, 2),
            "savings": round(savings["total"], 2),
            "grid_rewards": rewards,
            "remaining": round(remaining, 2),
            "rate_per_day": rate,
            "estimated_paid_off": paid_off,
        }

    @property
    def realized_cost_history(self) -> list[dict]:
        """Full persisted cost-history series (oldest→newest)."""
        return self._cost_history or []

    @property
    def realized_cost_today_records(self) -> list[dict]:
        """Cost-history records for the current local day."""
        return today_records(self._cost_history, dt_util.now().date())

    @property
    def realized_cost_today(self) -> dict[str, float]:
        """Signed net/buy/sell totals for the current local day."""
        return day_totals(self.realized_cost_today_records)

    def currency_override_changed(self) -> bool:
        """True when the configured currency no longer matches the one in use.

        The locale (currency and money defaults) is resolved once at setup, so
        a changed currency takes effect only through a reload.
        """
        return locale_money(
            override=self.config.get(CONF_CURRENCY) or "",
            ha_currency=getattr(self.hass.config, "currency", "") or "",
            time_zone=self.hass.config.time_zone or "",
            country=getattr(self.hass.config, "country", "") or "",
        ).currency != self.currency

    @property
    def currency(self) -> str:
        """The one currency this install operates in."""
        return self._locale.currency

    @property
    def currency_info(self) -> dict[str, Any]:
        """Which input decided the currency, plus the raw inputs (diagnostics)."""
        entry = self.config_entry
        override = (
            {**entry.data, **entry.options}.get(CONF_CURRENCY) or ""
        )
        ha_currency = getattr(self.hass.config, "currency", "") or ""
        time_zone = self.hass.config.time_zone or ""
        return {
            "source": currency_source(
                override=override, ha_currency=ha_currency, time_zone=time_zone
            ),
            "user_override": override or None,
            "home_assistant_currency": ha_currency or None,
            "time_zone": time_zone or None,
            "country": getattr(self.hass.config, "country", None) or None,
        }

    async def _async_check_locale_money(self) -> None:
        """Report locale money problems without changing anything."""
        entry = self.config_entry
        stored = {**entry.data, **entry.options}

        override = stored.get(CONF_CURRENCY) or ""
        sensor_id = stored.get(CONF_SPOT_SENSOR) or ""
        sensor_unit = None
        if sensor_id:
            state = self.hass.states.get(sensor_id)
            if state is not None:
                sensor_unit = state.attributes.get("unit_of_measurement")

        if should_warn_mismatch(
            sensor_unit=sensor_unit,
            currency=self.currency,
            override=override,
        ):
            _LOGGER.warning(
                "Price sensor %s reports %s but this install uses %s; "
                "set the integration's currency to match",
                sensor_id,
                sensor_unit,
                self.currency,
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "price_sensor_currency_mismatch",
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="price_sensor_currency_mismatch",
                translation_placeholders={
                    "sensor": sensor_id,
                    "unit": str(sensor_unit),
                    "currency": self.currency,
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "price_sensor_currency_mismatch")

        flagged = unreviewed_fields(stored, self._locale)
        if flagged:
            _LOGGER.warning(
                "These money settings still hold pre-locale defaults that do not "
                "match this install (%s): %s. Review them in the options flow.",
                self.currency,
                ", ".join(flagged),
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "monetary_defaults_unreviewed",
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="monetary_defaults_unreviewed",
                translation_placeholders={
                    "currency": self.currency,
                    "fields": ", ".join(flagged),
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, "monetary_defaults_unreviewed")

    @property
    def realized_cost_latest(self) -> dict | None:
        """Most recent cost record, or None if none captured yet."""
        if not self._cost_history:
            return None
        return self._cost_history[-1]

    # ── Optimizer entry point ─────────────────────────────────────────

    async def run_optimizer(
        self, reason: str = "manual", force: bool = True
    ) -> OptimizationResult | None:
        """Run the optimizer and push the schedule to Emaldo.

        Args:
            reason: Why this run was triggered.
            force: If False, skip if conditions haven't changed enough.
        """
        # Issue #23: stamp the ATTEMPT before every guard below.  The SoC gate,
        # _should_reoptimize and the no_change_skip return all mean "we looked
        # and the plan in hand still stands" — and during an evening peak a
        # plan that is being followed is skipped, so _last_run (which only
        # advances when a new plan was produced) goes stale in exactly the
        # steady state forced sell depends on.  The forced-sell age gate reads
        # this timestamp instead.  Stamped on entry, so it also advances on a
        # run that bails out below.
        if self._shut_down:
            return None
        self._last_optimizer_attempt = dt_util.now()
        await self._maybe_sweep_expired_rules(reason)
        await self._restore_runtime_state()
        # Issue #23: the real safety net for an unclean restart mid-window —
        # async_shutdown cannot await, so nothing else runs after a power loss.
        await self._restore_sell_back_to_grid_after_restart()
        _LOGGER.info("Optimizer triggered: reason=%s, force=%s", reason, force)

        # Battery SoC guard (issue #16): a failed/unavailable SoC read must
        # never degrade into an all-idle plan pushed over a profitable window.
        # On a fresh restart the restored value is only a stale projection, so
        # wait for a live reading instead of running (the startup watcher
        # retries until Emaldo publishes).  Once a live read has succeeded this
        # session, a later transient failure can reuse the last measured value.
        soc = self._get_battery_soc()
        if soc is None:
            if self._soc_live_read_done and self._last_known_soc is not None:
                soc = self._last_known_soc
                soc_input_flag = "last_known"
                _LOGGER.warning(
                    "Battery SoC unreadable — reusing last known value %.1f%%",
                    soc,
                )
            else:
                # Fresh restart with no live read yet: wait for a real SoC
                # instead of pushing a plan from the stale restored projection.
                # The startup watcher retries until Emaldo publishes.  Keep the
                # noise down — no per-trigger warning — and emit a single
                # warning once the wait exceeds 60s.
                now = dt_util.now()
                if self._soc_wait_start is None:
                    self._soc_wait_start = now
                    _LOGGER.debug(
                        "Battery SoC unreadable — waiting for first live reading"
                    )
                elif (now - self._soc_wait_start).total_seconds() > 60:
                    _LOGGER.warning(
                        "Battery SoC still unreadable after 1 minute — Emaldo has "
                        "not published a reading; optimization will retry on the "
                        "next trigger"
                    )
                await self._capture_run_snapshot(
                    {
                        "state": "soc_guard_skip",
                        "planned": False,
                        "reason": reason,
                        "initial_soc_pct": None,
                        "last_known_soc": self._last_known_soc,
                    }
                )
                return None
        else:
            self._last_known_soc = soc
            self._soc_live_read_done = True
            self._soc_wait_start = None  # live reading acquired — wait over
            soc_input_flag = "read"

        # Gather data
        try:
            prices_today, prices_tomorrow = self._parse_price_data()
        except Exception:
            _LOGGER.exception("Failed to parse price data")
            self._price_data_missing = True
            await self._capture_run_snapshot(
                {
                    "state": "price_parse_error",
                    "planned": False,
                    "reason": reason,
                    "initial_soc_pct": soc,
                }
            )
            return None

        if prices_today is None:
            _LOGGER.error("Cannot optimize: no prices available")
            self._price_data_missing = True
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "no_price_data",
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key="no_price_data",
                translation_placeholders={
                    "source": str(self.config.get(CONF_PRICE_SOURCE, PRICE_SOURCE_EMALDO)),
                },
            )
            await self._capture_run_snapshot(
                {
                    "state": "no_prices",
                    "planned": False,
                    "reason": reason,
                    "initial_soc_pct": soc,
                }
            )
            return None

        _LOGGER.info(
            "Prices parsed: %d slots, range %.4f–%.4f €/kWh",
            len(prices_today), min(prices_today), max(prices_today),
        )
        ir.async_delete_issue(self.hass, DOMAIN, "no_price_data")
        self._price_data_missing = False

        # Solar forecast scale — manual config or auto-tuned from the accuracy
        # sidecar (executor: sync file I/O). Applied inside _get_solcast_forecast.
        self._solar_scale = await self.hass.async_add_executor_job(
            self._resolve_solar_scale
        )
        solar = self._get_solcast_forecast("today")
        self._auto_base_load_value = await self._fetch_auto_base_load_kw()
        cfg = self._build_battery_config()
        # Cache today's buy/sell prices for the 15-min cost-capture task.
        # Must run before the force=False skip (below) and the SoC bail:
        # otherwise the cache stays None after a restart and every captured
        # slot is dropped at the `_cost_buy_prices is None` guard, so the
        # realized-cost sensors never receive a state write.
        buy_prices, sell_prices = compute_prices(prices_today, cfg)
        self._cost_buy_prices = buy_prices
        self._cost_sell_prices = sell_prices
        now_slot = _current_slot_index()

        _LOGGER.info("Battery SoC: %.1f%%, start_slot: %d", soc, now_slot)

        # Record actual SoC for dashboard overlay
        self._actual_soc.append({"t": dt_util.now().isoformat(), "soc": round(soc, 1)})
        if len(self._actual_soc) > 192:  # cap at ~2 days of 15-min readings
            self._actual_soc = self._actual_soc[-192:]

        if not force and self._last_result is not None:
            if not self._should_reoptimize(soc, cfg):
                # Read-only: refresh the planned-vs-actual comparison so the
                # divergence check sees the elapsed slots, not the figure from
                # the last full run (issue #36).
                fresh_accuracy = self._compute_plan_accuracy(now_slot)
                if fresh_accuracy is not None:
                    self._last_plan_accuracy_for_reassert = dict(fresh_accuracy)
                reassert, reassert_reason = self._should_reassert_override()
                if reassert:
                    _LOGGER.info(
                        "Plan unchanged but enforcement unconfirmed (%s) — re-asserting override",
                        reassert_reason,
                    )
                    self._last_reassert_reason = reassert_reason
                    push_overrides = await self._push_schedule(
                        self._last_result, self._last_result_tomorrow
                    )
                    self.async_set_updated_data({
                        "result": self._last_result,
                        "result_tomorrow": self._last_result_tomorrow,
                        "last_run": self._last_run.isoformat() if self._last_run else None,
                        "reason": reason,
                        "activated_time": self._activated_time,
                    })
                    await self._capture_run_snapshot(
                        {
                            "state": "reassert_push",
                            "planned": True,
                            "reason": reason,
                            "initial_soc_pct": soc,
                            "start_slot": now_slot,
                            "push_overrides": push_overrides,
                            "reassert_reason": reassert_reason,
                            "push_fail_streak": self._push_fail_streak,
                        }
                    )
                    return self._last_result
                _LOGGER.info("Skipping optimization — no significant changes")
                await self._capture_run_snapshot(
                    {
                        "state": "no_change_skip",
                        "planned": False,
                        "reason": reason,
                        "initial_soc_pct": soc,
                        "start_slot": now_slot,
                    }
                )
                return self._last_result

        # Compute plan accuracy from the previous result before overwriting
        new_accuracy = self._compute_plan_accuracy(now_slot)
        if new_accuracy is not None:
            self._plan_accuracy = new_accuracy
            self._last_plan_accuracy_for_reassert = dict(new_accuracy)
            await self._record_accuracy(new_accuracy)
            _LOGGER.info(
                "Plan accuracy (%d slots): "
                "discharge planned=%.3f actual=%s kWh, "
                "charge planned=%.3f actual=%s kWh, "
                "solar planned=%.3f actual=%s kWh",
                new_accuracy["elapsed_slots"],
                new_accuracy["planned_discharge_kwh"],
                new_accuracy.get("actual_discharge_kwh", "N/A"),
                new_accuracy["planned_charge_kwh"],
                new_accuracy.get("actual_charge_kwh", "N/A"),
                new_accuracy["planned_solar_kwh"],
                new_accuracy.get("actual_solar_kwh", "N/A"),
            )

        # Durable solar regime — once-per-day EWMA over the scaled-forecast
        # solar fraction; engaged → Case A discharge must beat the cheapest
        # known future recharge (executor: sync file I/O on first load).
        self._solar_regime = await self.hass.async_add_executor_job(
            self._resolve_solar_regime, sum(solar) * SLOT_DURATION_HOURS, cfg
        )

        # Run optimizer — prices_today is already 96 x 15-min in €/kWh
        buy_prices, sell_prices = compute_prices(prices_today, cfg)
        # Cache today's buy/sell prices so the 15-min cost-capture task can
        # price each slot without re-parsing spot data.
        self._cost_buy_prices = buy_prices
        self._cost_sell_prices = sell_prices
        emaldo_modes = self._read_emaldo_internal_modes()

        # ── User schedule layer: apply rules as a mask ──────────────
        user_rules = self._read_user_rules()
        today_date = dt_util.now().date()
        has_user_rules = any(
            r.action != "optimizer" or r.level != LEVEL_DEFAULT
            for r in user_rules
        )
        solar_tomorrow: list[float] | None = None
        previous_result_tomorrow = self._last_result_tomorrow
        if prices_tomorrow is not None:
            solar_tomorrow = self._get_solcast_forecast("tomorrow")
            buy_tom, sell_tom = compute_prices(prices_tomorrow, cfg)
            continuous_result = optimize(
                buy_prices + buy_tom,
                sell_prices + sell_tom,
                solar + solar_tomorrow,
                cfg,
                start_slot=now_slot,
                initial_soc_pct=soc,
                enable_pv_strategy=self._pv_strategy_enabled,
                emaldo_modes=emaldo_modes,
                solar_regime_engaged=bool(
                    self._solar_regime and self._solar_regime["engaged"]
                ),
                total_slots=len(buy_prices) + len(buy_tom),
                solar_confidence_ratio=self._solar_confidence_ratio_for_plan(),
            )
            result, result_tomorrow = _split_result_by_day(continuous_result)
            result.reason = reason
            self._last_result_tomorrow = result_tomorrow
        else:
            result = optimize(
                buy_prices,
                sell_prices,
                solar,
                cfg,
                start_slot=now_slot,
                initial_soc_pct=soc,
                enable_pv_strategy=self._pv_strategy_enabled,
                emaldo_modes=emaldo_modes,
                solar_regime_engaged=bool(
                    self._solar_regime and self._solar_regime["engaged"]
                ),
                future_min_buy=None,
                future_grid_charge_needed=None,
                # Today-only plan: `solar` and `available_soc` are today's
                # forecast only, so the ratio must be today's too. Taking the
                # min across both days let an overcast *tomorrow* inflate
                # today's overnight charge — the waste #26 exists to stop.
                solar_confidence_ratio=self._get_solar_confidence_ratio("today"),
            )
            result.reason = reason
            self._last_result_tomorrow = None

        if has_user_rules:
            self._apply_user_mask(
                result, user_rules, solar, cfg, start_slot=now_slot,
                initial_soc_kwh=cfg.capacity_kwh * soc / 100.0,
                day=today_date,
            )
        else:
            self._last_sources = None
            self._last_user_winners = None

        self._last_result = result
        self._last_run = dt_util.now()
        self._last_reason = reason

        if self.config.get(CONF_PRECHARGE_ENABLED, DEFAULT_PRECHARGE_ENABLED):
            # tail_result/tail_solar make the forecast continuous across the
            # day boundary: the pre-charge rewrites today's trajectory, and
            # tomorrow's copy has to be re-simulated from the SoC that rewrite
            # leaves behind, not from the pre-pre-charge projection.  Both are
            # None on a today-only run, which keeps that path unchanged.
            self._apply_speculative_precharge(
                result, buy_prices, solar, cfg, soc, now_slot,
                tomorrow_available=bool(prices_tomorrow),
                tomorrow_end_soc_pct=(
                    previous_result_tomorrow.slots[-1].soc_after
                    if previous_result_tomorrow and previous_result_tomorrow.slots
                    else None
                ),
                tail_result=(
                    self._last_result_tomorrow
                    if prices_tomorrow is not None
                    else None
                ),
                tail_solar=solar_tomorrow if prices_tomorrow is not None else None,
            )

        if self.config.get(CONF_CHEAP_CHARGE_ENABLED, DEFAULT_CHEAP_CHARGE_ENABLED):
            # Issue #31: nearly free energy before tomorrow's prices exist.
            # Layered after the pre-charge, with the same cross-day tail so
            # the forecast stays continuous at midnight.
            self._apply_cheap_charge(
                result, buy_prices, solar, cfg, soc, now_slot,
                tomorrow_available=bool(prices_tomorrow),
                tail_result=(
                    self._last_result_tomorrow
                    if prices_tomorrow is not None
                    else None
                ),
                tail_solar=solar_tomorrow if prices_tomorrow is not None else None,
            )

        if prices_tomorrow is not None:
            result_tomorrow = self._last_result_tomorrow
            if has_user_rules and result_tomorrow is not None:
                self._apply_user_mask(
                    result_tomorrow, user_rules, solar_tomorrow or [], cfg,
                    start_slot=0,
                    initial_soc_kwh=cfg.capacity_kwh * (
                        result.slots[-1].soc_after if result.slots else cfg.soc_min
                    ) / 100.0,
                    day=(today_date + timedelta(days=1)),
                    store_last=False,
                    store_last_tomorrow=True,
                )
            _LOGGER.info(
                "Tomorrow optimization: savings=%.4f€, C=%d D=%d I=%d",
                result_tomorrow.total_profit,
                result_tomorrow.charge_slots,
                result_tomorrow.discharge_slots,
                result_tomorrow.idle_slots,
            )
        # Retain the scale THIS plan ran under — the next run's accuracy
        # comparison attributes the solar error to it (raw-basis recovery).
        self._last_result_solar_scale = self._solar_scale

        # Snapshot actual values for next accuracy comparison
        self._last_run_slot = now_slot
        self._last_run_initial_soc = soc
        self._last_run_actual_snapshot = {
            "discharge": self._read_emaldo_sensor_float("battery_discharged_today"),
            "charge": self._read_emaldo_sensor_float("battery_charged_today"),
            "solar": self._read_emaldo_sensor_float("solar_energy_today"),
        }
        if self.config.get(CONF_SOLAR_ACTUAL_SENSOR, ""):
            # None when unavailable → accuracy skips the record rather than
            # mixing the Emaldo estimate into the external-source series.
            self._last_run_actual_snapshot["solar_ext"] = (
                self._read_external_solar_kwh()
            )

        # The entry may have been unloaded while this run was waiting.
        if self._shut_down:
            return result

        await self.hass.async_add_executor_job(self._save_runtime_state)
        if self._shut_down:
            return result

        # Push today (+ tomorrow if available) to Emaldo
        push_overrides = await self._push_schedule(result, self._last_result_tomorrow)

        if self._shut_down:
            return result

        # Start/stop emaldo manual selling for the forced-sell window
        await self._manage_manual_selling(result, dt_util.now())
        if self._shut_down:
            return result

        # Apply PV sell strategy (controls Emaldo third-party PV switch)
        await self._apply_pv_strategy(result)
        if self._shut_down:
            return result

        # Compute activated time window
        self._compute_activated_time(result, self._last_result_tomorrow)

        # Update HA state
        self.async_set_updated_data({
            "result": result,
            "result_tomorrow": self._last_result_tomorrow,
            "last_run": self._last_run.isoformat(),
            "reason": reason,
            "activated_time": self._activated_time,
        })

        await self._capture_run_snapshot({
            "state": "planned",
            "planned": True,
            "version": _INTEGRATION_VERSION,
            "entry": self._entry.entry_id,
            "reason": reason,
            "start_slot": now_slot,
            "soc_input": soc_input_flag,
            "initial_soc_pct": soc,
            "emaldo_control_enabled": self._emaldo_control_enabled,
            "config": _config_snapshot(cfg),
            "pv_strategy_enabled": self._pv_strategy_enabled,
            "prices_today_raw": prices_today,
            "prices_tomorrow_raw": prices_tomorrow or [],
            "buy_prices": buy_prices,
            "sell_prices": sell_prices,
            "solar_15min": solar,
            "emaldo_modes": emaldo_modes or [],
            "plan": [
                {
                    "index": sp.index,
                    "action": sp.action,
                    "slot_value": sp.slot_value,
                    "buy_price": sp.buy_price,
                    "sell_price": sp.sell_price,
                    "solar_kw": sp.solar_kw,
                    "load_kw": sp.load_kw,
                    "soc_after": sp.soc_after,
                    "profit": sp.profit,
                    "export_kwh": sp.export_kwh,
                }
                for sp in result.slots
            ],
            "trace": result.trace,
            "push_overrides": push_overrides,
            "outcome": {
                "total_profit": result.total_profit,
                "baseline_cost": result.baseline_cost,
                "actual_cost": round(result.baseline_cost - result.total_profit, 4),
                "net_profit": result.net_profit,
                "wear_cost_total": result.wear_cost_total,
                "cycled_kwh": result.cycled_kwh,
                "charge_slots": result.charge_slots,
                "discharge_slots": result.discharge_slots,
                "idle_slots": result.idle_slots,
            },
            "emaldo_plan_cost": result.emaldo_cost,
            "emaldo_plan": {
                "grid_cost": round(result.emaldo_grid_cost, 4),
                "wear_cost": round(result.emaldo_wear_total, 4),
                "cycled_kwh": round(result.emaldo_cycled_kwh, 3),
                "import_kwh": round(result.emaldo_import_kwh, 3),
                "export_kwh": round(result.emaldo_export_kwh, 3),
            },
            "push_state": {
                **self.enforcement_state,
                "ok_at": self._last_push_ok_at.isoformat() if self._last_push_ok_at else None,
                "fail_streak": self._push_fail_streak,
                "reassert_reason": self._last_reassert_reason,
            },
        })

        self._ran_this_session = True
        return result

    def _device_subentry_id(self) -> str | None:
        """Return the 'device' container subentry id for this entry, if any."""
        for sub in self._entry.subentries.values():
            if sub.subentry_type == SUBENTRY_TYPE_DEVICE:
                return sub.subentry_id
        return None

    def _read_user_rules(self) -> list[UserRule]:
        """Read schedule rules from config subentries."""
        rules: list[UserRule] = []
        try:
            for sub in self._entry.subentries.values():
                if sub.subentry_type != SUBENTRY_TYPE_RULE:
                    continue
                try:
                    rule = rule_from_data(dict(sub.data))
                except Exception:
                    _LOGGER.warning(
                        "Skipping invalid schedule rule subentry %s", sub.subentry_id
                    )
                    continue
                if not rule.enabled:
                    continue
                rules.append(rule)
        except Exception:
            _LOGGER.warning("Could not read schedule rule subentries")
        if not any(r.level == LEVEL_DEFAULT for r in rules):
            rules.append(rule_from_data({
                "level": LEVEL_DEFAULT, "days": [], "start_date": None,
                "end_date": None, "start_time": "00:00", "end_time": "24:00",
                "action": "optimizer", "soc_target": None,
                "pv_sell": "inherit", "label": "Default",
            }))
        return rules

    def _apply_user_mask(
        self,
        result: OptimizationResult,
        rules: list[UserRule],
        solar_15min: list[float],
        cfg: BatteryConfig,
        *,
        start_slot: int,
        initial_soc_kwh: float,
        day: date,
        store_last: bool = True,
        store_last_tomorrow: bool = False,
    ) -> None:
        """Apply user rules to a result in place: bytes, PV, actions, SoC.

        Slots where the winning rule is a manual action or 'original' get
        their byte overwritten; optimizer/empty slots keep the plan.  The
        SoC trajectory is re-simulated from the masked actions so
        soc_after, tomorrow's start SoC, the SoC guard and the dashboard
        forecast all reflect what will actually be pushed.
        """
        winners = expand_day(rules, day)
        masked, masked_pv, sources, pv_sources = mask_plan(
            result.slot_values, result.thirdparty_pv_slots, winners
        )
        if store_last:
            self._last_user_winners = winners
            self._last_sources = sources
            self._last_pv_sources = pv_sources
        if store_last_tomorrow:
            self._last_user_winners_tomorrow = winners
            self._last_sources_tomorrow = sources
            self._last_pv_sources_tomorrow = pv_sources

        n_charge = n_discharge = n_idle = 0
        charge_targets: dict[int, int] = {}
        discharge_targets: dict[int, int] = {}
        for sp in result.slots:
            if sp.index < start_slot:
                continue
            byte = masked[sp.index]
            sp.slot_value = byte
            if byte == 0:
                sp.action = "idle"
                n_idle += 1
            elif byte > 0x80:
                sp.action = "discharge"
                n_discharge += 1
                discharge_targets[sp.index] = 256 - byte
            elif byte == 0x80:
                sp.action = "idle"  # original: AI decides; count as idle
                n_idle += 1
            else:  # 1..100
                sp.action = "charge"
                n_charge += 1
                charge_targets[sp.index] = byte

        plan_actions = {sp.index: sp.action for sp in result.slots}
        net_loads = [cfg.base_load_kw - solar_15min[i] for i in range(96)]
        traj_kwh = _simulate_soc_trajectory(
            plan_actions, net_loads, solar_15min, cfg,
            start_slot=start_slot, initial_soc_kwh=initial_soc_kwh,
            charge_targets=charge_targets,
            discharge_targets=discharge_targets,
            pv_slots=masked_pv,
        )
        for sp in result.slots:
            if sp.index < len(traj_kwh):
                sp.soc_after = round(traj_kwh[sp.index] / cfg.capacity_kwh * 100.0, 1)
        result.thirdparty_pv_slots = masked_pv
        result.charge_slots = n_charge
        result.discharge_slots = n_discharge
        result.idle_slots = n_idle

    def _precharge_publish_cutoff_slot(self) -> int:
        """Local 15-min slot at which next-day prices are expected to publish.

        Nord Pool publishes next-day prices at ~13:00 in its operational
        (CET/CEST) timezone year-round; converting that instant to the HA
        timezone yields the correct slot for any market and season (all Nord
        Pool markets shift DST together — a fixed UTC hour would drift by 1h
        in summer).  A per-install override (precharge_publish_hour, local
        hour) takes precedence.  Falls back to the system local timezone when
        HA has no timezone configured, and only then to PUBLISH_CUTOFF_SLOT
        if even that is unavailable.
        """
        override = self.config.get(
            CONF_PRECHARGE_PUBLISH_HOUR, DEFAULT_PRECHARGE_PUBLISH_HOUR
        )
        local_hour: float | None = None
        if override is not None:
            try:
                local_hour = float(override)
            except (TypeError, ValueError):
                local_hour = None
        if local_hour is None:
            # Nord Pool publishes at a single UTC instant — a fixed hour in
            # its operational timezone.  Derive that instant from the Nord
            # Pool timezone (always loadable, independent of the HA config
            # timezone) so the DST offset is correct, then convert to local
            # time.  A fixed slot would only be right for one market and
            # would drift across DST.
            np_tz = dt_util.get_time_zone(NORD_POOL_PUBLISH_TZ)
            if np_tz is None:
                return PUBLISH_CUTOFF_SLOT
            ref = dt_util.now(np_tz).replace(
                hour=NORD_POOL_PUBLISH_HOUR,
                minute=0,
                second=0,
                microsecond=0,
            )
            publish_utc = ref.astimezone(dt_util.UTC)
            tz = (
                dt_util.get_time_zone(self.hass.config.time_zone)
                if self.hass.config.time_zone
                else None
            )
            if tz is None:
                # HA has no timezone configured — fall back to the system
                # local timezone (DST-correct) rather than a hardcoded
                # easternmost-market slot that only fits Finland.
                tz = datetime.now().astimezone().tzinfo
                if tz is None:
                    return PUBLISH_CUTOFF_SLOT
            local = publish_utc.astimezone(tz)
            local_hour = local.hour + local.minute / 60.0
        slot = int(local_hour * 4)  # 4 slots per hour
        return max(0, min(SLOTS_PER_DAY - 1, slot))

    def _apply_speculative_precharge(
        self,
        result: OptimizationResult,
        buy_prices: list[float],
        solar_15min: list[float],
        cfg: BatteryConfig,
        current_soc_pct: float,
        start_slot: int,
        *,
        tomorrow_available: bool,
        tomorrow_end_soc_pct: float | None = None,
        tail_result: OptimizationResult | None = None,
        tail_solar: list[float] | None = None,
    ) -> None:
        """Force a safety grid-charge on selected cheap slots, in place.

        Mirrors _apply_user_mask: selects slots via the pure
        speculative_precharge_slots(), sets their action to 'charge' with a
        charge target byte (safety SoC%), re-simulates the SoC trajectory so
        soc_after / dashboard forecast stay consistent, and backs off if the
        slot already carries a user discharge rule.

        ``tail_result`` is the already-split second day.  When supplied the
        trajectory is simulated across the day boundary and ``soc_after`` is
        written back into BOTH days, so the published forecast is one
        continuous curve.  Without it the forecast steps by the pre-charge's
        contribution at midnight while both slots read idle — see
        ``tests/test_day_boundary_continuity.py``.
        """
        regime_engaged = bool(
            self._solar_regime and self._solar_regime["engaged"]
        )
        slots = speculative_precharge_slots(
            buy_prices, solar_15min, cfg, current_soc_pct,
            now_slot=start_slot,
            tomorrow_available=tomorrow_available,
            tomorrow_end_soc_pct=tomorrow_end_soc_pct,
            horizon_days=int(self.config.get(
                CONF_PRECHARGE_HORIZON_DAYS, DEFAULT_PRECHARGE_HORIZON_DAYS)),
            safety_soc_frac=float(self.config.get(
                CONF_PRECHARGE_SAFETY_SOC, DEFAULT_PRECHARGE_SAFETY_SOC)),
            price_ceiling=float(self.config.get(
                CONF_PRECHARGE_PRICE_CEILING, self._locale.precharge_price_ceiling)),
            max_kwh_frac=float(self.config.get(
                CONF_PRECHARGE_MAX_KWH_FRAC, DEFAULT_PRECHARGE_MAX_KWH_FRAC)),
            low_solar_frac=float(self.config.get(
                CONF_PRECHARGE_LOW_SOLAR_FRAC, DEFAULT_PRECHARGE_LOW_SOLAR_FRAC)),
            require_low_solar=bool(self.config.get(
                CONF_PRECHARGE_REQUIRE_LOW_SOLAR,
                DEFAULT_PRECHARGE_REQUIRE_LOW_SOLAR)),
            regime_engaged=regime_engaged,
            publish_cutoff_slot=self._precharge_publish_cutoff_slot(),
        )
        if not slots:
            return

        safety_target = (
            cfg.soc_min
            + float(self.config.get(
                CONF_PRECHARGE_SAFETY_SOC, DEFAULT_PRECHARGE_SAFETY_SOC))
            * (cfg.soc_max - cfg.soc_min)
        )
        self._force_charge_slots(
            result, slots, cfg, current_soc_pct, start_slot,
            _soc_to_charge_target(safety_target),
            solar_15min=solar_15min,
            tail_result=tail_result,
            tail_solar=tail_solar,
            suppress_later_discharge=True,
            label="Speculative pre-charge",
            target_pct=safety_target,
        )

    def _apply_cheap_charge(
        self,
        result: OptimizationResult,
        buy_prices: list[float],
        solar_15min: list[float],
        cfg: BatteryConfig,
        current_soc_pct: float,
        start_slot: int,
        *,
        tomorrow_available: bool,
        tail_result: OptimizationResult | None = None,
        tail_solar: list[float] | None = None,
    ) -> None:
        """Charge today's nearly-free slots in place (issue #31).

        Selection is the pure ``cheap_charge_slots``; the rewrite and the
        trajectory re-simulation are shared with the speculative pre-charge.
        Unlike the pre-charge it does not suppress later discharges: the
        cheap energy is meant to be used, by today's plan or tomorrow's.
        """
        threshold = float(self.config.get(
            CONF_CHEAP_CHARGE_PRICE_THRESHOLD,
            self._locale.precharge_price_ceiling * DEFAULT_CHEAP_CHARGE_THRESHOLD_FRACTION,
        ))
        only_unknown = bool(self.config.get(
            CONF_CHEAP_CHARGE_ONLY_WHEN_TOMORROW_UNKNOWN,
            DEFAULT_CHEAP_CHARGE_ONLY_WHEN_TOMORROW_UNKNOWN,
        ))
        slots = cheap_charge_slots(
            buy_prices, solar_15min, cfg, current_soc_pct,
            now_slot=start_slot,
            tomorrow_available=tomorrow_available,
            only_when_tomorrow_unknown=only_unknown,
            price_threshold=threshold,
            plan_actions={sp.index: sp.action for sp in result.slots},
            min_need_kwh=CHEAP_CHARGE_MIN_NEED_KWH,
        )
        if not slots:
            return
        _LOGGER.info(
            "Cheap-price charge: %d slot(s) at or below %.4f %s/kWh "
            "(cheapest %.4f), tomorrow prices %s",
            len(slots), threshold, self.currency,
            min(buy_prices[s] for s in slots),
            "known" if tomorrow_available else "unknown",
        )
        self._force_charge_slots(
            result, slots, cfg, current_soc_pct, start_slot,
            _soc_to_charge_target(cfg.soc_max),
            solar_15min=solar_15min,
            tail_result=tail_result,
            tail_solar=tail_solar,
            suppress_later_discharge=False,
            label="Cheap-price charge",
            target_pct=cfg.soc_max,
        )

    def _force_charge_slots(
        self,
        result: OptimizationResult,
        slots: set[int],
        cfg: BatteryConfig,
        current_soc_pct: float,
        start_slot: int,
        charge_byte: int,
        *,
        solar_15min: list[float],
        tail_result: OptimizationResult | None,
        tail_solar: list[float] | None,
        suppress_later_discharge: bool,
        label: str,
        target_pct: float,
    ) -> None:
        """Rewrite ``slots`` to charge and re-simulate the SoC trajectory.

        Shared by the speculative pre-charge and the cheap-price charge.
        ``suppress_later_discharge`` turns optimizer discharges from the first
        forced slot onward into idle (the pre-charge hedge must not be
        drained straight back down); user-set discharges are always kept.
        """
        suppress: set[int] = set()
        if suppress_later_discharge:
            hold_from = min(slots)
            sources = self._last_sources
            for sp in result.slots:
                if sp.index < hold_from or sp.action != "discharge":
                    continue
                if (
                    sources is not None
                    and sp.index < len(sources)
                    and sources[sp.index] == "user"
                ):
                    continue
                suppress.add(sp.index)

        n_charge = n_discharge = n_idle = 0
        charge_targets: dict[int, int] = {}
        discharge_targets: dict[int, int] = {}
        for sp in result.slots:
            if sp.index < start_slot:
                if sp.action == "discharge":
                    n_discharge += 1
                elif sp.action == "charge":
                    n_charge += 1
                else:
                    n_idle += 1
                continue
            if sp.index in slots and sp.action != "discharge":
                sp.action = "charge"
                sp.slot_value = charge_byte
                charge_targets[sp.index] = charge_byte
                n_charge += 1
            elif sp.index in suppress:
                sp.action = "idle"
                sp.slot_value = SLOT_IDLE
                n_idle += 1
            elif sp.action == "discharge":
                n_discharge += 1
                if sp.slot_value > 0x80:
                    discharge_targets[sp.index] = 256 - sp.slot_value
            elif sp.action == "charge":
                n_charge += 1
            else:
                n_idle += 1

        # Simulate the whole horizon in one pass.  The pre-charge only ever
        # rewrites TODAY's actions (the loops above are bounded by
        # SLOTS_PER_DAY via `slots` / `suppress`, both of which hold only
        # today indices), but tomorrow's already-planned actions must still be
        # carried through the simulation so day 2 continues from wherever day
        # 1 ends rather than from a pre-pre-charge projection.
        tail_slots = tail_result.slots if tail_result is not None else []
        plan_actions = {sp.index: sp.action for sp in result.slots}
        for sp in tail_slots:
            k = SLOTS_PER_DAY + sp.index
            plan_actions[k] = sp.action
            if sp.action == "charge" and 0 < sp.slot_value <= 0x80:
                charge_targets[k] = sp.slot_value
            elif sp.action == "discharge" and sp.slot_value > 0x80:
                discharge_targets[k] = 256 - sp.slot_value
            # Carry day 2's planned target bytes as well, in the encoding the
            # simulator reads.  Without them every day-2 charge slot falls back
            # to "charge to soc_max" and every discharge to "stop at soc_min",
            # so the re-simulated day 2 drifts away from the plan the optimizer
            # actually produced.  Only tail slots are touched — today's targets
            # are left exactly as the loop above built them.

        sim_solar = list(solar_15min) + list(tail_solar or [])
        # Max index, not key count.  plan_actions is built from two
        # independently sourced halves, so len() only equals max_index + 1
        # while the indices are contiguous from 0; a sparse or offset tail
        # would otherwise truncate the trajectory and silently leave the
        # out-of-range day-2 slots holding their stale soc_after.
        n_sim = max(SLOTS_PER_DAY, max(plan_actions, default=-1) + 1)
        net_loads = [
            cfg.base_load_kw - (sim_solar[i] if i < len(sim_solar) else 0.0)
            for i in range(n_sim)
        ]
        pv_slots = list(result.thirdparty_pv_slots) + list(
            tail_result.thirdparty_pv_slots if tail_result is not None else []
        )
        traj_kwh = _simulate_soc_trajectory(
            plan_actions, net_loads, sim_solar, cfg,
            start_slot=start_slot,
            initial_soc_kwh=cfg.capacity_kwh * current_soc_pct / 100.0,
            charge_targets=charge_targets,
            discharge_targets=discharge_targets,
            pv_slots=pv_slots,
            total_slots=n_sim,
        )
        for sp in result.slots:
            if sp.index < len(traj_kwh):
                sp.soc_after = round(traj_kwh[sp.index] / cfg.capacity_kwh * 100.0, 1)
        # Day 2 starts wherever day 1 ended.  Without this the second half of
        # the chart keeps the pre-pre-charge projection and the forecast steps
        # at midnight by exactly the pre-charge's contribution.
        for sp in tail_slots:
            idx = SLOTS_PER_DAY + sp.index
            if idx < len(traj_kwh):
                sp.soc_after = round(traj_kwh[idx] / cfg.capacity_kwh * 100.0, 1)
        result.charge_slots = n_charge
        result.discharge_slots = n_discharge
        result.idle_slots = n_idle
        _LOGGER.info(
            "%s: forcing charge on %d slot(s) to %.1f%% SoC",
            label, len(slots), target_pct,
        )

    @property
    def last_sources(self) -> list[str] | None:
        """Per-slot sources ('user'/'internal'/'optimizer') for today."""
        return self._last_sources

    @property
    def last_pv_sources(self) -> list[str] | None:
        """Per-slot PV sources ('user' where a rule set PV, else 'optimizer')."""
        return self._last_pv_sources

    @property
    def last_sources_tomorrow(self) -> list[str] | None:
        """Per-slot sources for tomorrow's plan."""
        return self._last_sources_tomorrow

    @property
    def last_user_winners_tomorrow(self) -> list[SlotWinner] | None:
        """Winning rule decisions for tomorrow's plan."""
        return self._last_user_winners_tomorrow

    @property
    def last_pv_sources_tomorrow(self) -> list[str] | None:
        """Per-slot PV sources for tomorrow's plan."""
        return self._last_pv_sources_tomorrow

    @property
    def last_user_winners(self) -> list[SlotWinner] | None:
        """Winning rule decisions for today's plan."""
        return self._last_user_winners

    def _should_reoptimize(self, current_soc: float | None, cfg: BatteryConfig) -> bool:
        """Check if conditions changed enough to warrant re-optimization.

        Returns True if SoC deviation > 10% from planned, if no previous
        result exists, or if the previous result was planned on an earlier day.
        """
        if self._last_result is None or current_soc is None:
            return True

        # Issue #64: slots[] is indexed by slot of day, so a plan made on an
        # earlier date answers for yesterday's slots.  Nothing else forces a
        # run after midnight (tomorrow's prices are not known yet), so without
        # this the first plan of the day waited for a 10-point SoC drift.
        last_run = getattr(self, "_last_run", None)
        if last_run is not None and last_run.date() != dt_util.now().date():
            _LOGGER.info(
                "Last plan is from %s — re-optimizing for the new day",
                last_run.date(),
            )
            return True

        now_slot = _current_slot_index()
        if now_slot >= len(self._last_result.slots):
            return True

        planned_soc = self._last_result.slots[now_slot].soc_after
        deviation = abs(current_soc - planned_soc)
        if deviation > 10.0:
            _LOGGER.info(
                "SoC deviation: actual=%.1f%%, planned=%.1f%% — re-optimizing",
                current_soc, planned_soc,
            )
            return True

        # L2 — idle-gap gate: the plan leaves the current slot idle while the
        # grid is actually buying at a price above wear cost and the battery
        # has headroom.  A re-run with the real (possibly higher) SoC lets the
        # discharge allocation open the slot (SPLIT budget / plateau-edge
        # shift) that the plan-time projection kept closed.
        sp = self._last_result.slots[now_slot]
        if (
            sp.action in ("idle", "none")
            and sp.buy_price > cfg.wear_cost_per_kwh
            and sp.load_kw > sp.solar_kw + 0.01  # grid buying this slot
            and current_soc > cfg.soc_min + LOW_SOC_RERUN_MARGIN_PCT
        ):
            now = dt_util.now()
            if (
                self._last_idle_gap_rerun is not None
                and (now - self._last_idle_gap_rerun).total_seconds()
                < IDLE_GAP_RERUN_THROTTLE_MIN * 60
            ):
                return False
            self._last_idle_gap_rerun = now
            _LOGGER.info(
                "Idle-gap: plan idle @ %.1f%% while grid buys %.3f€/kWh "
                "(wear %.3f€/kWh) — re-optimizing",
                current_soc, sp.buy_price, cfg.wear_cost_per_kwh,
            )
            return True

        return False

    async def _evaluate_forced_sell(self) -> None:
        """Start/stop manual selling based on the last plan, on a 5-min tick.

        Issue #23 cause A: _manage_manual_selling() used to run only at the
        tail of a full optimizer run. With optimizer_interval larger than the
        sell window the window opened and closed between runs and nothing was
        ever sold. This is the tick-driven entry point the reconcile timer
        calls; it reads the clock itself so the caller needs no arguments.

        _last_result is only ever assigned, never cleared on a failed run, so
        without an age gate this would reinterpret an hours-old plan's
        sell_slots against today's clock and sell at stale prices.

        The gate is anchored on _last_optimizer_attempt, NOT _last_run.
        _last_run is only assigned when a run actually produced a new plan, and
        _should_reoptimize returns False whenever the SoC deviation is within
        tolerance — i.e. while the plan is being FOLLOWED, which is the normal
        steady state during an evening peak.  A plan that keeps being skipped
        therefore keeps _last_run stale, and gating on it starved the very
        windows this fix exists for: with the default optimizer_interval the
        gate closed after 135 minutes and every later sell window was silently
        skipped.  "When did we last try to run the optimizer" is the liveness
        question the gate is actually asking — if the optimizer has not even
        attempted a run for longer than one interval, its view of the day is
        not current enough to open a sale on.  _last_run remains the fallback
        for the restored-state case, where a restart has rehydrated a plan but
        no attempt has happened yet.

        A sale must still be stoppable when that gate closes, so the stop path
        runs outside it: a plan too old to start from is still the plan that
        describes the running window, and only ever tears down.  The gate
        cannot starve the teardown.

        Disabling forced sell mid-window stops the sale rather than orphaning
        it: a bare ``return`` would leave the manual-selling switch on and the
        Sell back to grid enable un-restored, with the sale running past its
        window and nothing managing it.  So when the feature is off and
        something is still active, tear down.  Deliberately above the
        _last_result/age gates — teardown must work even with no usable plan.
        """
        try:
            if not self._forced_sell_enabled:
                if self._manual_selling_active or self._sell_back_to_grid_saved:
                    # Public entry point on purpose: this coroutine does not
                    # hold _forced_sell_lock, and asyncio.Lock is not reentrant.
                    await self._stop_manual_selling()
                return
            if not self._emaldo_control_enabled or self._last_result is None:
                return
            anchor = self._last_optimizer_attempt or self._last_run
            if anchor is None:
                return
            opt_interval = self._config_int(
                CONF_OPTIMIZER_INTERVAL, DEFAULT_OPTIMIZER_INTERVAL
            )
            plan_too_old = (
                dt_util.now() - anchor > timedelta(minutes=opt_interval + 15)
            )
            if plan_too_old and not (
                self._manual_selling_active or self._sell_back_to_grid_saved
            ):
                _LOGGER.debug("Last plan too old to act on for forced sell")
                return
            # start_allowed=False: too old to open a sale from, but the window
            # still gets its chance to close.  Both flags unset would have
            # taken the early return above, so nothing running is disturbed.
            await self._manage_manual_selling(
                self._last_result, dt_util.now(), start_allowed=not plan_too_old
            )
        finally:
            # The callback sets this before queueing the task (see
            # _forced_sell_tick_callback); released here so the next tick can
            # run, including when the body raised.
            self._forced_sell_tick_in_flight = False

    @callback
    def _forced_sell_tick_callback(self, _now) -> None:
        """Periodic forced-sell evaluation.

        Mirrors _pv_reconcile_callback: a cheap synchronous guard plus a
        scheduled task, so the timer callback never blocks the event loop.
        The _forced_sell_enabled guard (a live read of the config entry, not a
        setup-time snapshot — see the property) keeps the tick free for installs
        that never enabled the feature — but it checks the two active-state
        flags first, so a mid-window disable still queues the teardown instead
        of orphaning the sale, while an install with nothing active still
        allocates no coroutine and no task.

        One tick task at a time: a tick still running (waiting on
        _forced_sell_lock behind a slow restore, say) makes this callback a
        no-op, so a slow restore cannot accumulate one queued coroutine per
        5-minute interval.  The restore scheduling below is deliberately not
        behind that guard — it is the safety net for a switch stranded by a
        power cut and must keep its own cadence.

        Also the retry driver for the post-restart restore (issue #23), and
        deliberately above every other guard: right after a reboot
        _last_result is normally None and the startup watcher may never reach
        run_optimizer at all, so any guard on a usable plan or on forced sell
        being enabled would leave the switch stranded until the next
        checkpoint.  The restore latches itself once settled, so this costs one
        boolean per tick for an install that never uses the feature.
        """
        if not self._sell_back_to_grid_restored:
            # No lock held here: asyncio.Lock is not reentrant and the
            # coroutine below takes it itself.
            self.hass.async_create_task(
                self._restore_sell_back_to_grid_after_restart()
            )
        if not self._manual_sell_reconciled:
            # The forced-sell recovery, on the same footing as the
            # sell-back restore above and deliberately ABOVE every other
            # guard: the startup watcher may never reach run_optimizer
            # after a reboot - precisely the state a reboot during a sell
            # window leaves behind - so a guard on a usable plan, on
            # forced sell being enabled, or on the in-flight tick would
            # leave the sale running until the next checkpoint.  No lock
            # held here either: the coroutine takes _forced_sell_lock
            # itself.
            #
            # Gated on the latch, which means "there is nothing left to
            # reconcile": the marker is gone, or it is a quarantined
            # marker (an undeletable file that was overwritten with a
            # payload meaning "nothing to restore").  An install with no
            # marker settles on its first reconcile and then queues
            # nothing at all, while an install WITH a live sale's marker
            # keeps reconciling until the sale is confirmed stopped.
            self.hass.async_create_task(
                self._restore_manual_selling_after_restart()
            )
        if self._forced_sell_tick_in_flight:
            return  # a tick is still working; never queue a second one
        if not self._forced_sell_enabled:
            if self._manual_selling_active or self._sell_back_to_grid_saved:
                self._forced_sell_tick_in_flight = True
                self.hass.async_create_task(self._evaluate_forced_sell())
            return
        if not self._emaldo_control_enabled or self._last_result is None:
            # No usable plan: the sale-management path is not reached, so
            # the recovery above has to run on its own or a recovered sale
            # stays on until the first plan arrives.
            return
        self._forced_sell_tick_in_flight = True
        self.hass.async_create_task(self._evaluate_forced_sell())

    def _sell_back_to_grid_switch_id(self) -> str:
        """Entity id of Emaldo's Sell back to grid switch.

        Emaldo refuses Manual selling while this is off (issue #23 cause B),
        so forced sell manages it for the duration of the window.  Grid-code,
        anti-islanding and contractual export caps are enforced by the Emaldo
        device itself at the HV layer, below this component, so the switch is
        a user preference rather than a regulatory interlock.
        """
        if self._sell_back_to_grid_switch_id_cached is None:
            resolved = self._resolve_emaldo_entity(
                "sell_back_to_grid", domain="switch"
            )
            if resolved is not None:
                self._sell_back_to_grid_switch_id_cached = resolved
            else:
                # Deliberately not cached: the Emaldo entity registry can still
                # be empty on the first tick after boot, and pinning the
                # fallback for the session would mean a resolved entity_id is
                # never used.
                return "switch.power_store_sell_back_to_grid"
        return self._sell_back_to_grid_switch_id_cached

    async def _restore_sell_back_to_grid(self) -> None:
        """Undo a Sell back to grid enable - only one this component made.

        Issue #23 cause B.  ``_sell_back_to_grid_saved`` is the sole
        permission: the window-open path sets it only when it actually flipped
        the switch, so a switch the user turned on themselves is never taken
        away again.

        The flag is cleared only once the service call has succeeded.  A failed
        restore leaves it set, so the next stop the 5-min tick issues retries
        it; clearing it on failure would discard the only record that a restore
        is owed and strand the switch ON with nothing left to act on.

        Bounded by _SELL_BACK_RESTORE_TIMEOUT_S, exactly like the restart path:
        the caller holds _forced_sell_lock across this call, so an unbounded
        one stalls the optimizer run and every tick queued behind it.  A
        timeout is treated like any other failure — flag and marker both stay,
        so the next tick retries.

        Unlike the RESTART recovery, this one does not hold the prerequisite
        back while a sale may be running: the in-session stop path withdraws
        it as soon as the stop is issued, even when the device ignored the
        stop.  The direction is safe - a sale aborted early exports less, not
        more - and the restart recovery is the one that keeps the
        prerequisite in place for a sale it recovered.
        """
        if not self._sell_back_to_grid_saved:
            return
        sell_back_id = self._sell_back_to_grid_switch_id()
        try:
            await asyncio.wait_for(
                self.hass.services.async_call(
                    "switch", "turn_off", {"entity_id": sell_back_id},
                    blocking=True,
                ),
                timeout=_SELL_BACK_RESTORE_TIMEOUT_S,
            )
        except (TimeoutError, asyncio.TimeoutError) as err:
            _LOGGER.error(
                "Timed out after %ss restoring %s to off; keeping the marker "
                "and retrying on the next forced-sell tick: %s",
                _SELL_BACK_RESTORE_TIMEOUT_S, sell_back_id, err,
            )
            return
        except Exception as err:  # noqa: BLE001
            _LOGGER.error(
                "Failed to restore %s to off, retrying on the next forced-sell "
                "tick: %s", sell_back_id, err,
            )
            return
        self._sell_back_to_grid_saved = None
        # The marker is cleared here, not in the stop path: this is the single
        # place that decides a restore is no longer owed (both exits of
        # _stop_manual_selling_locked route through it), and it does so only on
        # success.  A failure above returns early, so the marker survives and a
        # later restart still knows a restore is pending.
        await self.hass.async_add_executor_job(
            self._clear_sell_back_to_grid_state
        )
        _LOGGER.info("Restored %s to off after the window", sell_back_id)

    async def _manage_manual_selling(
        self,
        result: OptimizationResult,
        now: datetime,
        start_allowed: bool = True,
    ) -> None:
        """Start/stop emaldo manual selling per the forced-sell plan.

        Entry point for both callers (optimizer run tail and the 5-min tick).
        Takes _forced_sell_lock so the two cannot interleave, then delegates.

        start_allowed=False is the tick's stop-only pass: the plan is too old
        to open a sale from, but its stop branches still run, because a sale
        that has to end must not be held hostage by the age gate.
        """
        async with self._forced_sell_lock:
            await self._manage_manual_selling_locked(result, now, start_allowed)

    async def _reconcile_manual_selling_marker_locked(self, now: datetime) -> None:
        """Reconcile the persisted sale marker with the switch state.

        Caller holds _forced_sell_lock.

        A restart loses _manual_selling_active, and every stop path then
        treats the switch as not ours - so no turn_off is sent and the sale
        runs on unmanaged until Emaldo's own staged target runs out.  This
        makes the in-memory state consistent with the switch again, and the
        existing window-end stop can then interrupt the sale.

        Makes no service call of its own beyond the stop path it delegates
        to: re-adopting is enough for the existing stop path to do the
        interrupting.  The sell-back prerequisite is left alone while a sale
        may be running - the sell-back restore asks
        _may_withdraw_sell_back_prerequisite before it withdraws anything.

        Settles only when there is nothing left to reconcile: the marker
        is gone, or it is a quarantined marker (an undeletable file that
        was overwritten with a payload meaning "nothing to restore").
        Then the latch stops the per-tick file read and stops the tick
        from queueing a coroutine per interval for an install that never
        uses the feature.  While a live sale's marker is on disk the latch
        stays down, so every tick reconciles again - RECOVER_STOP has to
        stay reachable for an adopted sale, and a stop whose turn_off
        failed has to be retried.  The latch is likewise NOT set when the
        marker could not be read, could not be parsed, or the switch state
        could not be read - those are retried on the next tick.
        """
        if self._manual_sell_reconciled:
            return
        raw = await self.hass.async_add_executor_job(self._read_manual_sell_marker)
        if raw is None:
            # No marker at all: nothing left to reconcile, so the latch may
            # go down.  A marker written LATER re-arms it - the session
            # writes one when a sale starts - so this cannot strand a
            # marker that appears after the latch was set.
            self._manual_sell_reconciled = True
            return
        if marker_io.is_unreadable(raw):
            _LOGGER.error(
                "Forced-sell marker at %s could not be read; not treating that "
                "as 'nothing to restore' - retrying on the next tick",
                self._manual_sell_state_path,
            )
            return
        marker = sale_state.parse_sale_marker(raw)
        if marker is None:
            _LOGGER.error(
                "Forced-sell marker at %s is not a usable marker; not treating "
                "that as 'nothing to restore' - retrying on the next tick",
                self._manual_sell_state_path,
            )
            return
        if self._is_quarantined_sale_marker(marker):
            # A quarantined marker: the file could not be deleted, so it was
            # overwritten with a payload that means "nothing to restore" (an
            # empty window - a real marker always carries the window the
            # sale was started for, which is never empty).  Nothing to
            # decide and nothing to retry, so the latch may go down: a
            # permanently undeletable file is not re-decided on every boot.
            _LOGGER.info(
                "The forced-sell marker at %s is quarantined; nothing to "
                "restore",
                self._manual_sell_state_path,
            )
            self._manual_sell_reconciled = True
            return
        # Resolve the switch ONCE and read back THAT switch: the entity
        # resolution is deliberately uncached, so resolving it again could
        # land on a different switch - and then the recovery would decide
        # about a sale it did not read.
        switch_id = self._manual_selling_switch_id()
        switch_state = self._manual_selling_switch_state(switch_id)
        decision = sale_state.decide_sale_recovery(marker, now, switch_state)
        if decision == sale_state.RECOVER_UNKNOWN:
            _LOGGER.warning(
                "Forced-sell marker present but the Manual selling switch state "
                "is %s; cannot tell whether the sale is running",
                switch_state,
            )
            return
        if decision == sale_state.RECOVER_COMPLETED:
            # No sale is running any more - it finished on its own, or our
            # own stop took effect late (a stale read left the marker, and
            # this reconcile is the one that sees the settled state).  The
            # completion path could not stamp the window as served, because
            # it returns early when the sale is not active - which is exactly
            # the state a restart leaves.  Without this the next tick would
            # open a SECOND sale for the same window.
            served_date = date.fromisoformat(marker["served_date"])
            self._manual_selling_served = (served_date, tuple(marker["served_window"]))
            await self.hass.async_add_executor_job(self._clear_manual_sell_marker)
            _LOGGER.info(
                "No forced sell is running any more; window %s recorded "
                "as served",
                marker["served_window"],
            )
            self._manual_sell_reconciled = True
            return
        # The switch reads on: a sale is running that we lost track of.
        was_ours = self._manual_selling_ours
        served_date = date.fromisoformat(marker["served_date"])
        self._manual_selling_served = (served_date, tuple(marker["served_window"]))
        # Restore the sale's IDENTITY, not just its served key: the
        # self-completion path stamps _manual_selling_served from
        # _manual_selling_start_window, and without this that is None
        # for an adopted sale, so the fallback would overwrite the
        # correct window with the current plan's -- stripping the sold
        # window of its "already served" protection and letting a later
        # plan open a second sale for it.
        self._manual_selling_start_window = (
            served_date,
            tuple(marker["served_window"]),
        )
        try:
            self._manual_selling_started_at = datetime.fromisoformat(
                marker["started_at"]
            )
        except (TypeError, ValueError):
            # parse_sale_marker already validated the field, so this is
            # unreachable; fall back rather than crash the recovery.
            self._manual_selling_started_at = now
        # The sale runs on the switch the recovery read, so the sale's own
        # read-backs must use that switch and not a fresh resolution of it.
        self._manual_selling_switch_id_cached = switch_id
        self._manual_selling_seen_on = True
        self._manual_selling_active = True
        # This session owns the sale now: it started it, or it has just
        # adopted it.  The flag survives a stop attempt, so the log below
        # can tell a fresh re-adoption from a sale that is merely still
        # running.
        self._manual_selling_ours = True
        # The latch is NOT set here: the marker is still on disk, because
        # the sale is still running.  Latching now would make the marker
        # unreadable for the rest of the session, and RECOVER_STOP - the
        # only path that turns an adopted sale off - could then never
        # fire.  The sibling sell-back restore latches only when its
        # marker is gone, for the same reason.
        if decision == sale_state.RECOVER_STOP:
            # Past the window: re-adopt so the stop path can interrupt it
            # instead of taking its early return.
            _LOGGER.info(
                "Forced sell was still running after the restart but its window "
                "(%s) has closed; stopping it",
                marker["served_window"],
            )
            await self._stop_manual_selling_locked()
            return
        if was_ours:
            # This session already owned the sale - it started it, or adopted
            # it on an earlier tick - and the reconcile runs on every tick
            # while the marker exists, so this is not news.
            _LOGGER.debug(
                "The forced sell is still running (window %s)",
                marker["served_window"],
            )
            return
        _LOGGER.info(
            "Re-adopted the forced sell running across the restart (window %s)",
            marker["served_window"],
        )

    async def _manage_manual_selling_locked(
        self,
        result: OptimizationResult,
        now: datetime,
        start_allowed: bool = True,
    ) -> None:
        """Body of _manage_manual_selling; caller already holds the lock.

        Entity-driven: stages the sell target on the manual_selling_target
        number, then toggles the manual_selling switch (verified write).
        Guards: integration disabled, no device id, plan window over,
        plan without forced sell, PV-only window (no battery target —
        inverter auto-exports surplus), start not allowed (stale plan).
        """
        # First: a restart may have lost track of a running sale.  This has to
        # run BEFORE the start path below, or a recovered sale could be opened
        # a second time for the same window.
        await self._reconcile_manual_selling_marker_locked(now)
        # Ahead of every branch below, including the stop ones: self-completion
        # is the NORMAL end of a sale, and the stop branches would issue the
        # turn_off that only exists to interrupt one still running.
        await self._check_manual_selling_self_completion_locked(result, now)
        if not self._emaldo_control_enabled:
            await self._stop_manual_selling_locked()
            return
        window = result.sell_slots or []
        if result.sell_target_kwh <= 0:
            # PV-only window: the inverter exports on its own.  Stop rather
            # than return — a plan that turns PV-only while a sell window is
            # active must switch the sale off, or the tick re-enters this
            # no-op every 5 minutes forever and the switch stays on.
            await self._stop_manual_selling_locked()
            return
        if not window:
            # The window is never empty here, and that is what keeps the
            # empty window a reliable quarantine discriminator: a real
            # sale marker always carries the window the sale was started
            # for, so the reconcile can tell a quarantined marker (an
            # undeletable file overwritten with an empty-window payload)
            # from a real one by the window alone.
            await self._stop_manual_selling_locked()
            return
        # Deliberately BELOW every stop branch: they need no device, so
        # resolve_emaldo_device() returning False must not strand a sale that is
        # live — losing the binding mid-window used to strand both switches.
        now_slot = int(now.hour * 4 + now.minute // 15)
        if now_slot < window[0] or now_slot > window[-1]:
            await self._stop_manual_selling_locked()
            return
        # It gates opening a new sale only: fail-safe, no selling, device idles.
        if not self.resolve_emaldo_device():
            return
        if not start_allowed:
            # Stale plan (issue #23): outside the window it has already stopped
            # above; inside, the window is still allowed to close but nothing
            # new may be opened from it.
            return
        if self._manual_selling_active:
            return  # already running; re-check handled by plan re-run
        # Issue #23: Emaldo ends a manual sale by itself once the staged target
        # has been exported, so _manual_selling_active goes False on its own
        # with the window still open.  Without this key the next tick would see
        # an open window, no active sale, and open a SECOND one — exporting the
        # battery twice for one window.  Cleared by value: a new date or a
        # different window is a different key, so tomorrow's window sells again.
        if self._manual_selling_served == (now.date(), tuple(window)):
            _LOGGER.debug(
                "Forced-sell window %s on %s already served; not starting "
                "another sale", window, now.date(),
            )
            return
        # Issue #23 cause B: Emaldo refuses Manual selling while Sell back to
        # grid is off, so the window exports nothing.  Enable it for the window
        # and remember that we did, so the stop path can put the user's setting
        # back.  Ahead of the start below because the prerequisite has to be
        # in place for the switch call to mean anything.
        sell_back_id = self._sell_back_to_grid_switch_id()
        sb_state = self.hass.states.get(sell_back_id)
        sb_on: bool | None = None
        if sb_state is not None and sb_state.state in ("on", "off"):
            sb_on = sb_state.state == "on"
        if sb_on is None:
            # Same deference as _ensure_pv_switch_matches_plan: with no real
            # state there is no telling "the user owns it" from "we owe a
            # restore", so no write and nothing remembered.  Return without
            # staging the target either: the sale cannot satisfy its
            # prerequisite without the switch, and _manual_selling_active
            # would short-circuit every later tick at the guard below, leaving
            # the enable unapplied for the rest of the window behind a DEBUG
            # line.  Bailing here leaves the tick's next pass free to retry.
            _LOGGER.debug(
                "Sell back to grid state unknown (entity=%s) - deferring the "
                "forced-sell start to the next tick", sell_back_id,
            )
            return
        elif not sb_on:
            # Issue #23: the in-memory flag below cannot survive a power loss
            # and nothing else records that the switch is ours.  Write the
            # marker BEFORE the enable: a crash in between then leaves a
            # marker, which costs one redundant turn_off at the next startup,
            # instead of an enable nobody recorded, which is what strands the
            # switch.  force=True because the flag is deliberately not set
            # until the switch is verified on below.
            await self.hass.async_add_executor_job(
                self._persist_sell_back_to_grid_state, True
            )
            try:
                await self.hass.services.async_call(
                    "switch", "turn_on", {"entity_id": sell_back_id}, blocking=True,
                )
                self._sell_back_to_grid_saved = True
                _LOGGER.info(
                    "Temporarily enabled %s for the forced-sell window",
                    sell_back_id,
                )
            except Exception as err:  # noqa: BLE001
                # _sell_back_to_grid_saved stays None: nothing was flipped, so
                # nothing is owed this session, and the flag must only claim a
                # restore once the switch is actually on.  The marker written
                # above must therefore go too — it exists to record OUR flip,
                # and no flip happened.  Left in place it would outlive the
                # window and make the next startup issue a turn_off against a
                # switch we never turned on, taking away a setting the user owns.
                # The crash case is unaffected: a power cut between the write
                # and the enable leaves a marker, which is one harmless
                # turn_off.  A prerequisite that will not flip must not skip
                # the sale - the window is time-boxed, so a lost sale is
                # recoverable.
                await self.hass.async_add_executor_job(
                    self._clear_sell_back_to_grid_state
                )
                _LOGGER.error(
                    "Could not enable %s for forced sell: %s", sell_back_id, err
                )
        switch_id = self._manual_selling_switch_id()
        # The sale's own switch, remembered for the read-backs below: the
        # entity resolution is deliberately uncached, so resolving it again
        # could land on a different switch.
        self._manual_selling_switch_id_cached = switch_id
        number_id = self._resolve_emaldo_entity(
            "manual_selling_target", domain="number"
        ) or "number.power_store_manual_selling_target"
        staged_kwh = _stage_sell_target_kwh(result.sell_target_kwh)
        if staged_kwh <= 0.0:
            # D2: the remaining plan cannot be honoured in whole kWh without
            # exporting more than is left (see the helper). Emaldo rounds
            # whatever is staged with int(round(...)), so any value at all
            # here can overshoot. Opening a sale we cannot size correctly is
            # worse than not selling at all -- the window is time-boxed, so
            # the next run re-evaluates it.
            _LOGGER.info(
                "Not starting forced sell: %.2f kWh left cannot be staged "
                "in whole kWh without overshooting the SoC floor",
                result.sell_target_kwh,
            )
            return
        try:
            # Stage target first (number entity merges intended target while
            # switch is off), then enable the verified-write switch.
            await self.hass.services.async_call(
                "number", "set_value",
                {"entity_id": number_id, "value": staged_kwh},
                blocking=True,
            )
            await self.hass.services.async_call(
                "switch", "turn_on", {"entity_id": switch_id}, blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Failed to start manual selling: %s", err)
            return
        # Flag set only after the switch is verified on, so a failed or
        # interrupted start never leaves a flag claiming to be selling.
        self._manual_selling_active = True
        # This session owns the sale from here on.
        self._manual_selling_ours = True
        # A new start, so nothing leaks in from the last one.
        self._manual_selling_seen_on = False
        self._manual_selling_started_at = now
        self._manual_selling_start_window = (now.date(), tuple(window))
        # Counted HERE, where the attempt actually happens, so a retry does
        # not reset its own budget.  The give-up verdict belongs to the
        # reconcile above, which runs before this path and reads the count
        # this line leaves behind.
        self._manual_selling_start_attempts += 1
        # The window is SERVED only once the sale is OBSERVED running, read back
        # right here.  Stamping it on the turn_on call alone was the trap:
        # turn_on does not raise when Emaldo refuses the sale, so a refused start
        # consumed the window with nothing sold and no retry.  _manual_selling_
        # seen_on is what a later reconcile reads, and only this read-back or a
        # tick that caught the sale running can set it.
        # The read-back reads the switch that was commanded, not a fresh
        # resolution: the resolution is deliberately uncached, so resolving
        # it again could land on a different switch.
        if self._manual_selling_is_on(switch_id):
            self._manual_selling_seen_on = True
            self._manual_selling_served = (now.date(), tuple(window))
            # The restart marker is written HERE, with the served stamp, and NOT
            # one line earlier: it records that a sale was OBSERVED running.
            # A start Emaldo refuses does not raise, so a marker written before
            # this read-back would exist for a sale that never ran, and the
            # recovery would consume the window as if it had been served - with
            # nothing exported.
            await self._write_sale_marker(now, tuple(window))
        _LOGGER.info(
            "Manual selling started: %d slots, target %.1f kWh",
            len(window), staged_kwh,
        )

    async def _stop_manual_selling(self) -> None:
        """Stop an active manual sale. Public entry point; takes the lock."""
        async with self._forced_sell_lock:
            await self._stop_manual_selling_locked()

    def _manual_selling_switch_id(self) -> str:
        """Entity id of Emaldo's Manual selling switch.

        Same resolve-or-fallback shape as _sell_back_to_grid_switch_id, and
        deliberately not cached: the Emaldo entity registry can still be empty
        on the first tick after boot.
        """
        return (
            self._resolve_emaldo_entity("manual_selling", domain="switch")
            or "switch.power_store_manual_selling"
        )

    def _manual_selling_switch_state(
        self, switch_id: str | None = None
    ) -> str | None:
        """Raw state of Emaldo's manual-selling switch, or None if unreadable.

        None covers a missing entity as well as unknown/unavailable: the caller
        must change nothing on an unreadable state rather than guess that a
        running sale finished.

        switch_id lets a caller that already resolved the entity read THAT
        switch back: the resolution is deliberately not cached, so resolving
        it again could land on a different switch.
        """
        state = self.hass.states.get(
            switch_id or self._manual_selling_switch_id()
        )
        return state.state if state is not None else None

    def _manual_selling_is_on(self, switch_id: str | None = None) -> bool:
        """Whether Emaldo's manual-selling switch reads a definite on - i.e.
        the sale is running, not merely requested.

        switch_id lets a caller that already resolved the entity read THAT
        switch back: the resolution is deliberately not cached, so resolving
        it again could land on a different switch.
        """
        return self._manual_selling_switch_state(switch_id) == "on"

    def _manual_selling_is_off(self, switch_id: str | None = None) -> bool:
        """Whether Emaldo's manual-selling switch reads a definite off.

        Only "off" counts.  unknown / unavailable / a missing entity all read
        False, because the caller must change nothing on an unreadable state
        rather than guess that a running sale finished.
        """
        return self._manual_selling_switch_state(switch_id) == "off"

    async def _check_manual_selling_self_completion_locked(
        self, result: OptimizationResult, now: datetime
    ) -> None:
        """Notice that Emaldo ended the sale itself; caller holds the lock.

        The manual-selling API takes the planned sell energy as its input and
        stops on its own once that amount has been exported (issue #23, measured:
        a 4 kWh target over 18:30-19:00 finished itself at 18:54).  So while
        _manual_selling_active is True and the switch reads off, the sale has
        ended - but WHICH way it ended is what this has to decide first:

        - Seen on, then off: the planned energy is sold and only this
          component's own bookkeeping is left.
        - Never seen on: the sale was REFUSED, not finished.  turn_on does not
          raise on a refusal (issue #23's measured evidence: the switch read
          back off for three minutes with no export), so "off" here looks
          exactly like a completion.  Treating it as one consumes the window
          with nothing sold and no retry - the same money bug, moved rather
          than removed.  So the window is NOT stamped served and the start is
          retried instead.

        Three consequences of the real completion, all deliberate:

        - Sell back to grid is restored HERE, not at window close.  It is ours
          and it is on for the rest of the window otherwise, i.e. up to ~2 h of
          unrequested grid export after the planned energy is already sold.
        - _manual_selling_active is cleared but the window is recorded as served
          (if it is not already), so the next tick cannot open a second sale for
          the same window.  Turning the flag off is what made this necessary;
          clearing it alone is the double-export bug.
        - No turn_off: that command exists only to interrupt a sale still
          running, and there is nothing left to interrupt.
          _restore_sell_back_to_grid() clears the persisted marker on success,
          so no restart recovery is owed for a sale that already finished.
        """
        if not self._manual_selling_active:
            return
        # Read back the switch the sale was started on, not a fresh
        # resolution of it: the resolution is deliberately uncached, so
        # resolving it again could land on a different switch - and then
        # the read-back would report a state the sale does not have.
        state = self._manual_selling_switch_state(
            self._manual_selling_switch_id_cached
        )
        if state == "on":
            # Provably running, which is the whole point: this is what makes a
            # later "off" mean finished rather than never-started.  The served
            # stamp goes here rather than at the turn_on call for the same reason.
            if not self._manual_selling_seen_on:
                self._manual_selling_seen_on = True
                # The served stamp and the marker both name the window the
                # sale was STARTED for, not the current tick's plan: the
                # plan may have lost its window - a running sale with no
                # marker is the #30 orphan - or moved it, and then the
                # window the sale was actually for would lose its
                # protection against a second sale.
                started_at = self._manual_selling_started_at
                start_window = self._manual_selling_start_window
                if start_window is None or started_at is None:
                    # Cannot happen: only the start path sets the flag, and
                    # it records the sale's identity there.  If it ever
                    # does, fall back to the current plan rather than leave
                    # a running sale with no marker at all - and say so.
                    _LOGGER.error(
                        "Manual selling is running but its start window is "
                        "unknown; falling back to the current plan, so the "
                        "marker written now names a DIFFERENT window than "
                        "the sale was started for"
                    )
                    started_at = now
                    start_window = (now.date(), tuple(result.sell_slots or ()))
                self._manual_selling_served = start_window
                # The sale is OBSERVED running, so the marker is written here
                # too: the start read-back may not have seen "on" yet (the
                # device needed a moment), and a restart in between would
                # orphan the sale.  With both observation sites writing it,
                # "a running sale always has a marker" holds by
                # construction rather than by timing.
                await self._write_sale_marker(started_at, start_window[1])
            return
        if state != "off":
            # unknown / unavailable / missing entity: cannot tell.  Guessing
            # either way is a money bug - one eats the window, the other sells it
            # twice.
            return
        if self._manual_selling_seen_on:
            self._manual_selling_active = False
            await self.hass.async_add_executor_job(
                self._clear_manual_sell_marker
            )
            # Name the window the sale was STARTED for, not the current
            # tick's plan: a plan that moved mid-sale would otherwise strip
            # the sold window of its "already served" protection and let a
            # later plan open a second sale for it.  An adopted sale has a
            # start window of its own - the reconcile restores it - so the
            # plan is only a fallback for a sale whose window is genuinely
            # unknown.
            start_window = self._manual_selling_start_window
            if start_window is not None:
                self._manual_selling_served = start_window
            else:
                plan_window = tuple(result.sell_slots or ())
                if plan_window:
                    self._manual_selling_served = (now.date(), plan_window)
                else:
                    # Neither the sale's own window nor the current plan
                    # names a window, and an EMPTY served key matches no real
                    # window - stamping one would silently disable the
                    # double-export guard.  Keep the previous value.
                    _LOGGER.warning(
                        "Manual selling finished on its own, but no window is "
                        "known for it; keeping the served window %s as it was",
                        self._manual_selling_served,
                    )
            _LOGGER.info(
                "Manual selling finished on its own (planned energy exported); "
                "restoring Sell back to grid without waiting for window end"
            )
            await self._restore_sell_back_to_grid()
            return
        # Reads off and was never seen on: the sale never started.  Issue #23's
        # own measured evidence - turn_on does not raise when Emaldo refuses -
        # makes this the shape a transient or rejected start leaves behind, and
        # it is NOT a completion.
        started_at = self._manual_selling_started_at
        waited = 0.0 if started_at is None else (now - started_at).total_seconds()
        if waited < _MANUAL_SELLING_START_GRACE_S:
            _LOGGER.debug(
                "Manual selling was requested %.0fs ago and its switch still "
                "reads off; inside the start grace, not calling it a failed "
                "start yet",
                waited,
            )
            return
        window = tuple(result.sell_slots or ())
        key = (now.date(), window)
        if self._manual_selling_start_window != key:
            # A different window: its own budget, not the one the previous
            # window exhausted.
            self._manual_selling_start_window = key
            self._manual_selling_start_attempts = 0
        if (
            self._manual_selling_start_attempts
            >= _MANUAL_SELLING_MAX_START_ATTEMPTS
        ):
            _LOGGER.error(
                "Manual selling never started for window %s on %s after %d "
                "attempts (switch stayed off); nothing was exported. Holding "
                "the flag so no further sale is opened for this window.",
                window, now.date(), self._manual_selling_start_attempts,
            )
            return
        _LOGGER.warning(
            "Manual selling did not start for window %s on %s (attempt %d of "
            "%d): the switch reads off and was never seen on, so the sale was "
            "refused rather than completed. Retrying without marking the "
            "window served.",
            window, now.date(), self._manual_selling_start_attempts + 1,
            _MANUAL_SELLING_MAX_START_ATTEMPTS,
        )
        # Cleared WITHOUT stamping _manual_selling_served, so the next tick
        # re-enters the start path and re-issues the staging plus turn_on.  Sell
        # back to grid is deliberately NOT restored: the retry is for this same
        # window and needs the prerequisite still in place.
        self._manual_selling_active = False
        # No marker was written for a sale that never started, so this is a
        # no-op - it keeps the invariant "flag False <=> no marker".
        await self.hass.async_add_executor_job(
            self._clear_manual_sell_marker
        )

    async def _stop_manual_selling_locked(self) -> None:
        """Stop an active manual sale; caller already holds the lock.

        asyncio.Lock is not reentrant, so _manage_manual_selling_locked calls
        this directly instead of re-entering _stop_manual_selling.
        """
        if not self._manual_selling_active:
            # A start that failed after the enable left Sell back to grid on
            # with no sale running, so the restore is keyed on our own flag,
            # not on the sale being active.
            await self._restore_sell_back_to_grid()
            return
        self._manual_selling_active = False
        switch_id = self._manual_selling_switch_id()
        stopped = False
        if self._manual_selling_is_off(switch_id):
            # Emaldo already stopped itself once the staged target was exported;
            # turn_off is for INTERRUPTING a running sale, so there is nothing
            # to interrupt.  _restore_sell_back_to_grid() below is still owed —
            # keyed on our own flag, not on the sale being active.
            _LOGGER.debug(
                "Manual selling already finished by itself; not sending turn_off"
            )
            stopped = True
        else:
            try:
                # Bounded: the forced-sell lock is held across this call and
                # the restore below depends on it returning, so an unbounded
                # turn_off would stall the lock and skip the restore outright.
                await asyncio.wait_for(
                    self.hass.services.async_call(
                        "switch", "turn_off", {"entity_id": switch_id},
                        blocking=True,
                    ),
                    timeout=_MANUAL_SELLING_STOP_TIMEOUT_S,
                )
                # The service call returning is NOT a confirmation:
                # Emaldo's switch never raises when the device ignores
                # the command (emaldo/switch.py:306-314 ->
                # emaldo/coordinator.py:1827-1885 logs a warning and
                # returns the last confirmed value).  The entity state
                # carries the DEVICE's confirmed value, so read it back.
                # If it still reads on, the sale is still running: keep
                # the marker so a later restart still knows, and let the
                # next tick retry.  A stale read right after a successful
                # stop is self-healing - the marker lingers one tick and
                # the reconcile then reads the settled state and clears
                # it.  The read-back uses the switch that was commanded,
                # not a fresh resolution: the resolution is deliberately
                # uncached, so resolving it again could land on a different
                # switch.
                stopped = self._manual_selling_is_off(switch_id)
            except (TimeoutError, asyncio.TimeoutError) as err:
                _LOGGER.error(
                    "Timed out after %ss stopping manual selling on %s; "
                    "withdrawing sell back to grid anyway: %s",
                    _MANUAL_SELLING_STOP_TIMEOUT_S, switch_id, err,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Failed to stop manual selling: %s", err)
        if stopped:
            # The marker is cleared only when the sale is CONFIRMED stopped.
            # If the turn_off failed the sale may still be running, and the
            # marker is the only thing that would tell a later restart to turn
            # it off.  Clearing it here would re-create the very orphan this
            # marker exists to prevent.
            await self.hass.async_add_executor_job(
                self._clear_manual_sell_marker
            )
        else:
            _LOGGER.warning(
                "Manual selling on %s may still be running; keeping the restart "
                "marker so a later restart can turn it off", switch_id,
            )
        # Issue #23 cause B: withdraw the enable we made - after the sale
        # itself has stopped, never before.
        await self._restore_sell_back_to_grid()
        if stopped:
            # Issue #30 (reporter's third point): a plan made while the sale
            # was running used a SoC that was still falling, so its discharge
            # floor was too high and the battery idled through the evening
            # peak.  Re-plan from the settled SoC.  Queued as a task: the
            # forced-sell lock is held here and run_optimizer's tail takes it.
            self._schedule_replan("sale_ended")

    def _schedule_replan(self, reason: str) -> None:
        """Queue a forced optimizer run from a lock-holding or sync context."""
        self.hass.async_create_task(
            self.run_optimizer(reason=reason, force=True)
        )

    async def _push_schedule(
        self,
        result: OptimizationResult,
        result_tomorrow: OptimizationResult | None = None,
    ) -> int | None:
        """Push optimizer schedule to Emaldo using rolling 24h slot mapping.

        The Emaldo E2E override uses a rolling 24-hour window:
        - E2E slots [now_slot..95] → today's remaining slots
        - E2E slots [0..now_slot-1] → tomorrow's early slots

        This allows a single 96-slot push to cover the rest of today plus
        the beginning of tomorrow (up to the current time-of-day).

        Uses smart diffing: compares the optimizer plan against the battery's
        internal AI schedule and only overrides slots that differ.
        """
        if not self._emaldo_control_enabled:
            _LOGGER.debug(
                "Emaldo control disabled — schedule computed but not applied"
            )
            return None

        if not self.hass.services.has_service(EMALDO_DOMAIN, "apply_bulk_schedule"):
            _LOGGER.warning(
                "Emaldo service 'apply_bulk_schedule' not available — "
                "schedule computed but not applied"
            )
            return None

        if self._is_balancing_active():
            _LOGGER.info(
                "Balancing active (%s) — skipping schedule push",
                self.hass.states.get(self._balancing_sensor).state,
            )
            return None

        # #68/#70 storm amplifier guard — superseded by #24 bounded retry.
        # The 21204 reconnect storm used to hard-skip pushing over a wedged
        # stream, but the stream flaps stale<->connected every ~90 s while
        # the optimizer only samples it once per cycle (120 min), so the
        # rolling override never landed in a connected window and the
        # battery idled on its internal AI all night (issue #24). The
        # churn this guard protected against is gated upstream by ha-emaldo
        # beta37+ storm-state holder; a failed push here is a log line only
        # (no teardown/rebuild exists in this repo). Push through the stale
        # stream with a bounded retry + backoff so the override lands in one
        # of the connected windows. Retries are configurable (0 = one-shot
        # push-through, same as pre-storm behavior).
        stream_stale = bool(self._emaldo_stream_stale())
        stale_push_retries = (
            self._config_int(
                CONF_STALE_PUSH_RETRY_COUNT, DEFAULT_STALE_PUSH_RETRY_COUNT
            )
            if stream_stale
            else 0
        )
        if stream_stale:
            _LOGGER.info(
                "Emaldo realtime connection stale — pushing with bounded "
                "retry (%d attempt(s), %ss backoff; issue #24)",
                stale_push_retries + 1, STALE_PUSH_RETRY_BACKOFF_S,
            )

        emaldo_modes = self._read_emaldo_internal_modes()
        now_slot = _current_slot_index()

        idle_strategy = self.config.get(CONF_IDLE_STRATEGY, DEFAULT_IDLE_STRATEGY)

        # Pre-compute solar data for idle strategies that need it
        solar_today: list[float] | None = None
        solar_tomorrow: list[float] | None = None
        if idle_strategy in (IDLE_SOLAR_GUARD, IDLE_SMART_OVERRIDE):
            solar_today = self._get_solcast_forecast("today")
            solar_tomorrow = self._get_solcast_forecast("tomorrow")

        # Build rolling 96-slot array
        slot_values: list[int] = [SLOT_NO_OVERRIDE] * SLOTS_PER_DAY
        overrides_needed = 0

        # --- Today's remaining slots: E2E positions [now_slot..95] ---
        today_plan = {sp.index: sp for sp in result.slots}
        for e2e_pos in range(now_slot, SLOTS_PER_DAY):
            sp = today_plan.get(e2e_pos)
            if sp is None or sp.action == "none":
                # Apply idle strategy instead of leaving SLOT_NO_OVERRIDE
                if self._should_force_idle(
                    idle_strategy, e2e_pos, solar_today,
                    emaldo_modes, e2e_pos,
                ):
                    slot_values[e2e_pos] = SLOT_IDLE
                    overrides_needed += 1
                continue
            # Decide whether to defer this slot to the battery's internal
            # AI schedule (i.e. skip the override).  The internal schedule
            # is volatile: the AI recomputes it continuously, so a slot
            # that "matches" our plan at read time can silently revert to a
            # different mode minutes later — leaving our plan unenforced and
            # the active schedule diverging from the optimization plan.
            # Therefore active actions (charge / charge_floor / discharge)
            # and idle in full_control mode are ALWAYS enforced.  The
            # smart-diff (defer to the AI when modes already agree) is
            # applied only to idle slots under the AI-cooperative idle
            # strategies, where ceding quiet slots to the AI is intended.
            if sp.action == "idle" and idle_strategy != IDLE_FULL_CONTROL:
                if emaldo_modes is not None and e2e_pos < len(emaldo_modes):
                    if _action_to_mode(sp.action) == emaldo_modes[e2e_pos]:
                        continue
            slot_values[e2e_pos] = sp.slot_value
            overrides_needed += 1

        # --- Tomorrow's early slots: E2E positions [0..now_slot-1] ---
        if result_tomorrow is not None and now_slot > 0:
            tomorrow_plan = {sp.index: sp for sp in result_tomorrow.slots}
            for e2e_pos in range(0, now_slot):
                sp = tomorrow_plan.get(e2e_pos)
                if sp is None or sp.action == "none":
                    # Apply idle strategy for tomorrow's slots
                    if self._should_force_idle(
                        idle_strategy, e2e_pos, solar_tomorrow,
                        emaldo_modes, SLOTS_PER_DAY + e2e_pos,
                    ):
                        slot_values[e2e_pos] = SLOT_IDLE
                        overrides_needed += 1
                    continue
                # Same enforcement rule as today's loop: only idle slots
                # under AI-cooperative idle strategies are deferred to the
                # internal schedule; charge/discharge are always enforced.
                if sp.action == "idle" and idle_strategy != IDLE_FULL_CONTROL:
                    if (
                        emaldo_modes is not None
                        and (SLOTS_PER_DAY + e2e_pos) < len(emaldo_modes)
                    ):
                        if _action_to_mode(sp.action) == emaldo_modes[SLOTS_PER_DAY + e2e_pos]:
                            continue
                slot_values[e2e_pos] = sp.slot_value
                overrides_needed += 1

        if overrides_needed == 0:
            _LOGGER.info(
                "Optimizer plan matches battery internal schedule — "
                "no overrides needed"
            )
            await self._refresh_emaldo_schedule()
            return None

        # SoC Guard: remap discharge slot values to use a unified
        # high_marker and send it as a global parameter.  The Emaldo
        # firmware uses the Battery Range (high/low markers) globally —
        # per-slot discharge thresholds are not independently honoured.
        guard_interval = self._config_int(
            CONF_SOC_GUARD_INTERVAL, DEFAULT_SOC_GUARD_INTERVAL
        )
        soc_guard_enabled = guard_interval > 0
        service_data: dict[str, Any] = {"slots": slot_values}
        if self._emaldo_device_id is None:
            self.resolve_emaldo_device()
        if self._emaldo_device_id:
            service_data["device_id"] = self._emaldo_device_id

        if soc_guard_enabled:
            cfg = self._build_battery_config()
            high_marker = self._compute_soc_guard_marker()
            # Remap all discharge bytes to match the guard marker
            for i, val in enumerate(slot_values):
                if val > 0x80:  # discharge byte (129-255)
                    slot_values[i] = (256 - high_marker) & 0xFF
            low_marker = self._resolved_low_marker(cfg, high_marker)
            service_data["high_marker"] = high_marker
            service_data["low_marker"] = low_marker
            self._current_guard_marker = high_marker
            _LOGGER.info(
                "SoC guard active: high_marker=%d%%, low_marker=%d%%",
                high_marker, low_marker,
            )
        else:
            # Issue #38: with the guard off the planner's per-slot stop
            # levels used to go out raw.  They match neither Battery Range
            # marker, the app then shows no option selected for the slot and
            # the battery can sit at 0 W instead of discharging.  Send the
            # optimizer's discharge slots at the low marker and state that
            # marker explicitly, so slot and marker always agree.
            low_marker = self._normalise_discharge_bytes(slot_values, now_slot)
            if low_marker is not None:
                service_data["low_marker"] = low_marker

        self._last_sent_slots = list(slot_values)

        _LOGGER.info(
            "Pushing rolling 96-slot schedule to Emaldo: %d overrides "
            "(now_slot=%d, idle_strategy=%s, today remaining=%d, tomorrow wrapped=%d)",
            overrides_needed, now_slot, idle_strategy,
            SLOTS_PER_DAY - now_slot, now_slot,
        )

        push_attempts = stale_push_retries + 1
        # Issue #36: ask for a service response when ha-emaldo offers one.
        # Today the service returns None whether or not the device accepted
        # the schedule; a version that answers {"success": false, ...} is
        # treated as a failed attempt and retried like an exception.
        want_response = self._emaldo_push_supports_response()
        call_kwargs: dict[str, Any] = {"blocking": True}
        if want_response:
            call_kwargs["return_response"] = True
        pushed_at = dt_util.now()
        self._last_push_at = pushed_at
        self._last_push_overrides = overrides_needed
        accepted = False
        for attempt in range(1, push_attempts + 1):
            try:
                response = await self.hass.services.async_call(
                    EMALDO_DOMAIN,
                    "apply_bulk_schedule",
                    service_data,
                    **call_kwargs,
                )
                if (
                    want_response
                    and isinstance(response, dict)
                    and response.get("success") is False
                ):
                    raise RuntimeError(
                        "device rejected the schedule: "
                        f"{response.get('failure_reason') or 'no reason given'}"
                    )
                accepted = True
                _LOGGER.info(
                    "Rolling schedule applied to Emaldo successfully%s",
                    f" (attempt {attempt}/{push_attempts})" if stream_stale else "",
                )
                break
            except Exception as err:  # noqa: BLE001
                _LOGGER.error(
                    "Failed to push schedule to Emaldo (attempt %d/%d): %s",
                    attempt, push_attempts, err,
                )
                if attempt < push_attempts:
                    _LOGGER.info(
                        "Retrying schedule push in %ss (%d/%d)",
                        STALE_PUSH_RETRY_BACKOFF_S, attempt + 1, push_attempts,
                    )
                    await asyncio.sleep(STALE_PUSH_RETRY_BACKOFF_S)

        # Issue #36: record the outcome.  _should_reassert_override and the
        # run snapshot's push_state read these; before v0.3.29 they were
        # declared but never written, so every unchanged-plan checkpoint
        # re-pushed for "no_successful_push" and the diagnostics were empty.
        if accepted:
            self._last_push_ok_at = pushed_at
            self._push_fail_streak = 0
        else:
            self._push_fail_streak += 1
            self._last_push_fail_at = pushed_at
            _LOGGER.error(
                "Schedule push to Emaldo failed on all %d attempt(s) "
                "(failure streak %d) — the override is re-sent at the next "
                "checkpoint or enforcement check",
                push_attempts, self._push_fail_streak,
            )

        return overrides_needed

    def _configured_low_marker(self) -> float | None:
        """Return the configured Battery Range low marker, or None (issue #42).

        None means "not set": the marker then follows the planned floor, which
        is what Flexible Grid Rewards installs want.
        """
        return self.config.get(CONF_BATTERY_RANGE_LOW_MARKER)

    def _resolved_low_marker(
        self, cfg: BatteryConfig, high_marker: int | None
    ) -> int:
        """Return the Battery Range low marker to push (issue #42).

        Three paths send this marker pair - the rolling schedule with the SoC
        guard on, the rolling schedule with it off, and the periodic guard
        update - so one resolver keeps them identical.
        """
        requested = resolve_low_marker(cfg.soc_min, self._configured_low_marker())
        low_marker = clamp_marker_to_high(requested, high_marker)
        warning = None
        if low_marker != requested:
            warning = (
                "Battery Range low marker %d%% is above the SoC guard "
                "high marker %d%%; sending %d%% instead (issue #42)"
                % (requested, high_marker, low_marker)
            )
        if warning and warning != getattr(
            self, "_low_marker_clamp_warning", None
        ):
            _LOGGER.warning(warning)
        self._low_marker_clamp_warning = warning
        return low_marker

    def _normalise_discharge_bytes(
        self, slot_values: list[int], now_slot: int
    ) -> int | None:
        """Rewrite optimizer discharge bytes to the low marker (issue #38).

        ``slot_values`` is the rolling 96-slot array, edited in place:
        positions from ``now_slot`` on are today's slots, earlier positions
        are tomorrow's.  Discharge slots set by a user rule keep the level
        the user asked for.  Returns the low marker to send with the push
        (configured Battery Range marker, or the planned floor when unset —
        issue #42), or None when no byte was rewritten.
        """
        today_sources = getattr(self, "_last_sources", None)
        tomorrow_sources = getattr(self, "_last_sources_tomorrow", None)
        low_marker: int | None = None
        for pos, val in enumerate(slot_values):
            if val <= 0x80:  # not a discharge byte (129-255)
                continue
            sources = today_sources if pos >= now_slot else tomorrow_sources
            if (
                sources is not None
                and pos < len(sources)
                and sources[pos] == "user"
            ):
                continue
            if low_marker is None:
                # At least 1: a marker of 0 would encode as byte 0, which is
                # the idle byte, so soc_min = 0 would stop every discharge.
                low_marker = self._resolved_low_marker(
                    self._build_battery_config(), None
                )
            slot_values[pos] = (256 - low_marker) & 0xFF
        return low_marker

    def _should_reassert_override(self) -> tuple[bool, str | None]:
        """Force re-push even if plan unchanged (issue #36).

        The decision itself lives in the pure ``push_state`` module; this
        only gathers the coordinator's bookkeeping and thresholds.
        """
        if not self._emaldo_control_enabled:
            return False, None
        return push_state.decide_reassert(
            now=dt_util.now(),
            last_push_at=self._last_push_at,
            last_push_ok_at=self._last_push_ok_at,
            last_push_fail_at=self._last_push_fail_at,
            fail_streak=self._push_fail_streak,
            accuracy=self._last_plan_accuracy_for_reassert,
            push_fail_window_s=PUSH_FAIL_REASSERT_WINDOW_S,
            push_settle_s=PUSH_SETTLE_S,
            stale_after_s=self._enforcement_reassert_min_s,
            accuracy_cooldown_s=self._accuracy_reassert_cooldown_s,
            accuracy_shortfall_kwh=self._accuracy_reassert_shortfall_kwh,
            accuracy_ratio=self._accuracy_reassert_ratio,
        )

    def _emaldo_push_supports_response(self) -> bool:
        """Whether apply_bulk_schedule can return a response (issue #36).

        Detected at call time through the service registry rather than a
        ha-emaldo version, so a future service that answers is used as soon
        as it exists.  Anything unexpected reads as "no".
        """
        supports = getattr(self.hass.services, "supports_response", None)
        if not callable(supports):
            return False
        try:
            answer = supports(EMALDO_DOMAIN, "apply_bulk_schedule")
        except Exception:  # noqa: BLE001
            return False
        value = getattr(answer, "value", answer)
        return isinstance(value, str) and value.lower() in ("optional", "only")

    def _device_slot_source_now(self, now: datetime) -> str | None:
        """The Emaldo chart's ``source`` for the current slot, or None."""
        sensor_id = self._resolve_emaldo_entity("schedule_chart")
        if not sensor_id:
            return None
        state = self.hass.states.get(sensor_id)
        if state is None:
            return None
        return push_state.current_slot_source(
            state.attributes.get("schedule"), now
        )

    @callback
    def _enforcement_tick_callback(self, _now) -> None:
        """5-minute read-back of the device against the last push (issue #36)."""
        if not self._emaldo_control_enabled or self._last_result is None:
            return
        if self._last_sent_slots is None or self._last_push_at is None:
            return
        self.hass.async_create_task(self._check_enforcement())

    async def _check_enforcement(self) -> None:
        """Re-push when the device reports the current slot as not overridden.

        Issue #36: the checkpoint is the wrong cadence for an enforcement
        check (up to two hours), and ``plan_source`` cannot serve as the
        health signal because it keeps the last override read-back.  The
        Emaldo schedule chart reports per slot whether the device runs an
        override or its internal schedule; if an override was sent for the
        current slot and the device says internal, enforcement has been
        lost.  Rate limited so a relay that is genuinely down is not fought
        every tick, and silent when the chart carries no usable source.
        """
        if not self._emaldo_control_enabled or self._last_result is None:
            return
        if self._last_sent_slots is None or self._last_push_at is None:
            return
        now = dt_util.now()
        since_push = push_state.age_seconds(now, self._last_push_at)
        # Too fresh: the device has not had time to reflect the push.  Too
        # old: the rolling 24 h window of that push has passed.
        if since_push < ENFORCEMENT_CHECK_SETTLE_S or since_push > 24 * 3600:
            return
        now_slot = _current_slot_index()
        sent = (
            self._last_sent_slots[now_slot]
            if 0 <= now_slot < len(self._last_sent_slots) else None
        )
        source = self._device_slot_source_now(now)
        decision = push_state.decide_enforcement(sent_value=sent, source=source)
        if decision == push_state.ENFORCEMENT_CONFIRMED:
            self._enforcement_confirmed_at = now
            return
        if decision != push_state.ENFORCEMENT_LOST:
            return
        self._enforcement_lost_at = now
        last = self._last_enforcement_repush_at
        if last is not None and push_state.age_seconds(now, last) < ENFORCEMENT_REPUSH_MIN_S:
            return
        _LOGGER.warning(
            "Override not enforced: Emaldo reports slot %d as %r although "
            "override 0x%02X was pushed at %s — re-pushing the rolling "
            "schedule (issue #36)",
            now_slot, source, sent, self._last_push_at.isoformat(),
        )
        self._last_enforcement_repush_at = now
        self._enforcement_repush_count += 1
        self._last_reassert_reason = "enforcement_lost"
        await self._push_schedule(self._last_result, self._last_result_tomorrow)
        self._notify_listeners()

    def _notify_listeners(self) -> None:
        """Refresh entities after a state change outside a full run."""
        notify = getattr(self, "async_update_listeners", None)
        if callable(notify):
            notify()

    @property
    def enforcement_state(self) -> dict[str, Any]:
        """Push and read-back bookkeeping for the schedule chart sensor."""
        def _iso(value: datetime | None) -> str | None:
            return value.isoformat() if value else None

        return {
            "last_push_at": _iso(self._last_push_at),
            "last_push_ok_at": _iso(self._last_push_ok_at),
            "push_fail_streak": self._push_fail_streak,
            "confirmed_at": _iso(self._enforcement_confirmed_at),
            "lost_at": _iso(self._enforcement_lost_at),
            "repush_count": self._enforcement_repush_count,
            "last_reassert_reason": self._last_reassert_reason,
        }

    def _compute_activated_time(
        self,
        result: OptimizationResult,
        result_tomorrow: OptimizationResult | None = None,
    ) -> None:
        """Compute the time window that has been sent to the battery as overrides.

        With the rolling 24h slot model, the pushed window covers:
        - Today from now_slot to end of day
        - Tomorrow from midnight to now_slot (if tomorrow result available)
        """
        now_slot = _current_slot_index()

        active_today = [
            sp for sp in result.slots
            if sp.index >= now_slot and sp.action != "none"
        ]
        active_tomorrow = []
        if result_tomorrow is not None and now_slot > 0:
            active_tomorrow = [
                sp for sp in result_tomorrow.slots
                if sp.index < now_slot and sp.action != "none"
            ]

        if not active_today and not active_tomorrow:
            self._activated_time = None
            return

        # Build time string showing the rolling coverage
        parts = []
        if active_today:
            first = active_today[0]
            last = active_today[-1]
            h1, m1 = (first.index * 15) // 60, (first.index * 15) % 60
            h2, m2 = (last.index * 15) // 60, (last.index * 15) % 60
            parts.append(f"Today {h1:02d}:{m1:02d}–{h2:02d}:{m2:02d}")
        if active_tomorrow:
            first = active_tomorrow[0]
            last = active_tomorrow[-1]
            h1, m1 = (first.index * 15) // 60, (first.index * 15) % 60
            h2, m2 = (last.index * 15) // 60, (last.index * 15) % 60
            parts.append(f"Tomorrow {h1:02d}:{m1:02d}–{h2:02d}:{m2:02d}")

        self._activated_time = " + ".join(parts)

    @staticmethod
    def _first_solar_slot(solar_forecast: list[float] | None) -> int | None:
        """Return the first slot index with significant solar (> 0.1 kW)."""
        if not solar_forecast:
            return None
        for i, val in enumerate(solar_forecast):
            if val > 0.1:
                return i
        return None

    def _should_force_idle(
        self,
        strategy: str,
        slot_index: int,
        solar_forecast: list[float] | None,
        emaldo_modes: list[int] | None,
        emaldo_index: int,
    ) -> bool:
        """Decide whether an idle slot should be forced to SLOT_IDLE.

        Args:
            strategy: Idle strategy from config.
            slot_index: Time-of-day slot index (0-95).
            solar_forecast: 96 × 15-min solar kW for that day, or None.
            emaldo_modes: Internal AI schedule modes, or None.
            emaldo_index: Index into emaldo_modes for this slot.
        """
        if strategy == IDLE_FULL_CONTROL:
            return True

        first_solar = self._first_solar_slot(solar_forecast)

        if strategy == IDLE_SOLAR_GUARD:
            # Force idle for slots before solar production starts
            return first_solar is not None and slot_index < first_solar

        if strategy == IDLE_SMART_OVERRIDE:
            # Force idle when internal AI plans to charge AND solar is coming
            if first_solar is None or slot_index >= first_solar:
                return False
            if emaldo_modes is not None and emaldo_index < len(emaldo_modes):
                return emaldo_modes[emaldo_index] == 1  # AI plans charge
            return False

        return False

    def _read_emaldo_internal_modes(self) -> list[int] | None:
        """Read the battery's internal AI schedule modes from the Emaldo integration.

        Returns a list of mode values (1=charge, -1=discharge, 0=idle)
        for all available slots (96 or 192), or None if unavailable.
        """
        emaldo_data = self.hass.data.get(EMALDO_DOMAIN)
        if not emaldo_data:
            _LOGGER.debug("Emaldo integration data not available for smart diff")
            return None

        entries = (
            [(self._emaldo_entry_id, emaldo_data[self._emaldo_entry_id])]
            if self._emaldo_entry_id and self._emaldo_entry_id in emaldo_data
            else emaldo_data.items()
        )
        for entry_id, entry_data in entries:
            sched_coord = entry_data.get("schedule")
            if sched_coord is None or sched_coord.data is None:
                continue
            schedule = sched_coord.data.get("schedule") or {}
            slots = schedule.get("hope_charge_discharges", [])
            if not slots:
                continue
            modes: list[int] = []
            for v in slots:
                if v == 100:
                    modes.append(1)   # charge
                elif v < 0:
                    modes.append(-1)  # discharge
                else:
                    modes.append(0)   # idle
            return modes

        _LOGGER.debug("No Emaldo schedule data found for smart diff")
        return None

    async def _refresh_emaldo_schedule(self) -> None:
        """Trigger a refresh of the Emaldo schedule coordinator."""
        emaldo_data = self.hass.data.get(EMALDO_DOMAIN)
        if not emaldo_data:
            return
        entries = (
            [(self._emaldo_entry_id, emaldo_data[self._emaldo_entry_id])]
            if self._emaldo_entry_id and self._emaldo_entry_id in emaldo_data
            else emaldo_data.items()
        )
        for entry_id, entry_data in entries:
            sched_coord = entry_data.get("schedule")
            if sched_coord is not None:
                await sched_coord.async_request_refresh()
                return

    async def _maybe_sweep_expired_rules(self, reason: str) -> None:
        """Delete date rules past their retention window.

        No-op when retention is 0.  Scarce: scans at most once per calendar
        day, except when ``reason == "config_change"`` (option/rule edited —
        sweep immediately so newly-enabled retention is retroactive).
        """
        retention = self._config_int(
            CONF_RULE_RETENTION_DAYS, DEFAULT_RULE_RETENTION_DAYS
        )
        if retention <= 0:
            return
        today = dt_util.now().date()
        if reason != "config_change" and self._last_rule_sweep_day == today:
            return
        self._last_rule_sweep_day = today
        ids = expired_rule_ids(self._entry.subentries.values(), today, retention)
        if not ids:
            return
        _LOGGER.info(
            "Sweeping %d expired date rule(s) [%s]",
            len(ids), ", ".join(ids),
        )
        removed = 0
        for sub_id in ids:
            try:
                # @callback returning bool, not a coroutine: never await it.
                if self.hass.config_entries.async_remove_subentry(
                    self._entry, sub_id
                ):
                    removed += 1
            except Exception:
                _LOGGER.exception("Failed to remove expired rule %s", sub_id)
        # No re-run here: the sweep runs at the start of run_optimizer, before
        # the rules are read, so the current run already plans without them,
        # and each removal fires the entry's update listener (config_change).
        if removed:
            _LOGGER.info("Removed %d expired date rule(s)", removed)

    # ── Listeners ─────────────────────────────────────────────────────

    @callback
    def async_setup_listeners(self) -> None:
        """Set up time-based and event-based triggers."""
        # Cancel any existing listeners (except one-time HA startup listener)
        for unsub in self._unsub_listeners:
            unsub()
        self._unsub_listeners.clear()

        # 0) Track HA startup completion — only register once, ever
        if not self._ha_started and self._unsub_ha_started is None:
            self._unsub_ha_started = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, self._on_ha_started
            )

        # 1) Fixed midnight checkpoint (always runs at 00:01)
        hour, minute = MIDNIGHT_CHECKPOINT
        unsub = async_track_time_change(
            self.hass,
            self._checkpoint_callback,
            hour=hour,
            minute=minute,
            second=0,
        )
        self._unsub_listeners.append(unsub)

        # 2) Configurable periodic optimizer re-run
        opt_interval = self._config_int(
            CONF_OPTIMIZER_INTERVAL, DEFAULT_OPTIMIZER_INTERVAL
        )
        unsub = async_track_time_interval(
            self.hass,
            self._checkpoint_callback,
            timedelta(minutes=opt_interval),
        )
        self._unsub_listeners.append(unsub)

        # 3) Price-source state change — re-run when tomorrow's prices arrive
        if self.config.get(CONF_PRICE_SOURCE, PRICE_SOURCE_EMALDO) == PRICE_SOURCE_EMALDO:
            # Watch Emaldo schedule_chart for tomorrow price updates
            emaldo_chart = self._resolve_emaldo_entity("schedule_chart")
            if emaldo_chart:
                unsub = async_track_state_change_event(
                    self.hass,
                    [emaldo_chart],
                    self._nordpool_state_change,
                )
                self._unsub_listeners.append(unsub)
                # NOTE: the Emaldo chart entity's state is a constant -1, so
                # next-day prices arrive as a `slot_count` attribute change
                # (96 -> 192) that a state-only watcher never sees.  The
                # attribute-specific tracker used to watch this directly
                # passed attribute=... to async_track_state_change_event,
                # which does not accept it (TypeError at setup, issue #20) —
                # and is no longer needed: the periodic checkpoint forces a
                # rebuild whenever tomorrow's prices are available but the
                # tomorrow plan is missing (issue #18).  See issue #18.
                price_watcher_label = emaldo_chart
            else:
                price_watcher_label = "(emaldo chart not found)"
        else:
            spot_sensor = self.config.get(CONF_SPOT_SENSOR, "")
            if spot_sensor:
                unsub = async_track_state_change_event(
                    self.hass,
                    [spot_sensor],
                    self._nordpool_state_change,
                )
                self._unsub_listeners.append(unsub)
                price_watcher_label = spot_sensor
            else:
                price_watcher_label = "(no sensor configured)"

        # 4a) Balancing state watcher — replan when balancing ends
        self._balancing_sensor = self._find_balancing_sensor()
        if self._balancing_sensor:
            unsub = async_track_state_change_event(
                self.hass,
                [self._balancing_sensor],
                self._on_balancing_state_change,
            )
            self._unsub_listeners.append(unsub)
            _LOGGER.info(
                "Balancing watcher registered on %s", self._balancing_sensor
            )
        else:
            _LOGGER.debug("Balancing sensor not found — balancing replan disabled")

        # 4b) Low-SoC watcher — forced replan when actual SoC approaches the
        #     floor and the current plan has no imminent charge slot.  The
        #     replan lets the SoC safeguard insert a keep-alive charge.
        soc_sensor = self._resolve_emaldo_entity("battery_soc")
        if soc_sensor:
            unsub = async_track_state_change_event(
                self.hass,
                [soc_sensor],
                self._on_soc_state_change,
            )
            self._unsub_listeners.append(unsub)
            _LOGGER.info("Low-SoC watcher registered on %s", soc_sensor)
        else:
            _LOGGER.debug("Battery SoC sensor not found — low-SoC replan disabled")

        _LOGGER.info(
            "Listeners set up: midnight checkpoint + %d-min interval + price watcher on %s",
            opt_interval, price_watcher_label,
        )

        # 4c) SoC Guard periodic timer
        guard_interval = self._config_int(
            CONF_SOC_GUARD_INTERVAL, DEFAULT_SOC_GUARD_INTERVAL
        )
        if guard_interval > 0:
            if self._unsub_guard is not None:
                self._unsub_guard()
            self._unsub_guard = async_track_time_interval(
                self.hass,
                self._soc_guard_callback,
                timedelta(minutes=guard_interval),
            )
            _LOGGER.info(
                "SoC guard timer set up: every %d minutes", guard_interval
            )
        else:
            if self._unsub_guard is not None:
                self._unsub_guard()
                self._unsub_guard = None

        # 5) Delayed startup run — populate sensors after restart.  Short
        #    grace period + retry while the battery SoC is unreadable
        #    (Emaldo stream not yet established) — replaces the old blanket
        #    90s delay that burned a run during slow boots.
        self._startup_attempts = 0
        self._schedule_startup_run(self._STARTUP_GRACE_S)

        # 6) PV switch reconciliation — checks every 5 min that the switch
        #    matches the plan, catching restarts that lost transition timers
        unsub = async_track_time_interval(
            self.hass,
            self._pv_reconcile_callback,
            timedelta(minutes=5),
        )
        self._unsub_listeners.append(unsub)

        # 6b) Forced sell window evaluation — every 5 min so a sell window
        #     shorter than optimizer_interval still fires (issue #23 cause A).
        #     Independent of the PV reconcile timer: forced sell and PV sell
        #     are different features with different config flags.
        unsub = async_track_time_interval(
            self.hass,
            self._forced_sell_tick_callback,
            timedelta(minutes=5),
        )
        self._unsub_listeners.append(unsub)

        # 6c) Override enforcement read-back — every 5 min (issue #36): if
        #     the device reports the current slot as internal although an
        #     override was pushed, re-push now instead of at the checkpoint.
        unsub = async_track_time_interval(
            self.hass,
            self._enforcement_tick_callback,
            timedelta(minutes=5),
        )
        self._unsub_listeners.append(unsub)

        # 6d) Forced-sell restart recovery runs once now, not only from the
        #     first 5-min tick, so a sale whose window closed during the
        #     restart is stopped at once (issue #30).  Safe before Emaldo is
        #     up: an unreadable switch answers "unknown" and the tick retries.
        self.hass.async_create_task(self._restore_manual_selling_after_restart())

        # 7) Realized cost capture — every 15 min aligned to :00/:15/:30/:45.
        # Registered unconditionally; _capture_cost_slot skips until a grid
        # sensor (explicit override or auto-discovered from the linked Emaldo
        # unit) is available, then retries auto-discovery until it resolves.
        unsub = async_track_time_change(
            self.hass,
            self._capture_cost_slot,
            minute="/15",
            second=0,
        )
        self._unsub_listeners.append(unsub)
        import_sensor = self._effective_grid_import_sensor()
        export_sensor = self._effective_grid_export_sensor()
        if import_sensor and export_sensor:
            _LOGGER.info(
                "Realized cost capture registered on %s / %s",
                import_sensor,
                export_sensor,
            )
        else:
            _LOGGER.debug(
                "Realized cost capture registered; grid sensors pending "
                "(set grid_import_sensor/grid_export_sensor or link an Emaldo unit)"
            )

        # 8) Expired date-rule sweep — daily at 00:00 (retention cleanup).
        unsub = async_track_time_change(
            self.hass,
            self._maybe_sweep_expired_rules,
            hour="0",
            minute="0",
            second=0,
        )
        self._unsub_listeners.append(unsub)

    @callback
    def _on_ha_started(self, _event) -> None:
        """Mark that HA has fully started — enables startup-suppressed warnings."""
        self._ha_started = True
        self._unsub_ha_started = None

    @callback
    def _schedule_startup_run(self, delay_s: int) -> None:
        """Arm the one-shot startup run timer; cancels any prior arm."""
        if self._unsub_startup is not None:
            self._unsub_startup()
        self._unsub_startup = async_call_later(
            self.hass, delay_s, self._startup_callback
        )

    @callback
    def _startup_callback(self, _now) -> None:
        """Run optimizer once after startup to restore sensor state.

        Retry while the battery SoC is unreadable (Emaldo stream still
        establishing), backing off to at most five minutes between attempts.
        Skip retries if another trigger has already completed a run this session.
        """
        self._unsub_startup = None
        if self._ran_this_session:
            return  # Already ran this session (e.g. Nordpool triggered first)
        self._startup_attempts += 1
        if self._get_battery_soc() is None:
            delay_s = self._next_startup_delay()
            _LOGGER.info(
                "Startup run attempt %d — battery SoC not ready, retrying in %ds",
                self._startup_attempts, delay_s,
            )
            self._schedule_startup_run(delay_s)
            return
        _LOGGER.info("Startup delayed run — populating optimizer sensors")
        task = self.hass.async_create_task(
            self.run_optimizer(reason="startup", force=True)
        )
        task.add_done_callback(self._startup_run_done)

    def _next_startup_delay(self) -> int:
        """Return the current startup retry delay and advance the backoff."""
        delay_s = self._startup_retry_delay_s
        self._startup_retry_delay_s = min(
            delay_s * 2, self._STARTUP_MAX_RETRY_DELAY_S
        )
        return delay_s

    @callback
    def _startup_run_done(self, task) -> None:
        """Keep retrying when the startup run ended without a plan (#34).

        The SoC check in ``_startup_callback`` only covers a sensor that is
        unreadable when the timer fires.  ``run_optimizer`` can still return
        without producing a plan after that point — no prices yet, a price
        parse error, or the SoC dropping out again — and nothing else re-arms
        the startup timer, so the battery would wait for the next checkpoint.
        Re-arm with the same backoff until a run completes, unless another
        trigger already did or the coordinator is shutting down.
        """
        if task.cancelled():
            return
        err = task.exception()
        if err is not None:
            _LOGGER.error("Startup optimizer run failed: %s", err, exc_info=err)
        if self._ran_this_session or self._startup_stopped:
            return
        self._startup_failed_runs += 1
        if self._startup_failed_runs >= self._STARTUP_MAX_FAILED_RUNS:
            _LOGGER.warning(
                "Startup run produced no plan in %d attempts — giving up on the "
                "startup retry; the periodic checkpoint and the price watcher "
                "take over. Check the price source and the Emaldo integration.",
                self._startup_failed_runs,
            )
            return
        delay_s = self._next_startup_delay()
        _LOGGER.info(
            "Startup run did not produce a plan — retrying in %ds", delay_s
        )
        self._schedule_startup_run(delay_s)

    @callback
    def _checkpoint_callback(self, now: datetime) -> None:
        """Checkpoint trigger — conditional re-optimization.

        Force a re-run when Emaldo now has tomorrow's prices but the tomorrow
        plan is not yet built.  The periodic checkpoint is the reliable,
        interval-bounded path: the ``slot_count`` attribute watcher can miss
        the 96 -> 192 transition (element state is a constant -1), leaving
        the tomorrow sensors `unknown` until the next manual press.  Holding
        ``force=False`` otherwise lets ``_should_reoptimize`` skip the rebuild
        when SoC is stable.
        """
        force_tomorrow = (
            self._last_result_tomorrow is None
            and self._has_tomorrow_prices()
        )
        _LOGGER.debug(
            "Checkpoint: force_tomorrow=%s (tomorrow planned=%s)",
            force_tomorrow, self._last_result_tomorrow is not None,
        )
        self.hass.async_create_task(
            self.run_optimizer(reason="checkpoint", force=force_tomorrow)
        )

    @callback
    def _nordpool_state_change(self, event) -> None:
        """Nordpool sensor changed — check if tomorrow's prices are now available."""
        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in ("unknown", "unavailable"):
            return
        tomorrow = self._has_tomorrow_prices()
        if tomorrow:
            _LOGGER.info("Nordpool tomorrow prices detected — running optimizer")
        # Also replan at once when the last run had no prices to plan from.
        if tomorrow or self._price_data_missing:
            self.hass.async_create_task(
                self.run_optimizer(reason="nordpool_update", force=True)
            )
        self.hass.async_create_task(self._async_check_locale_money())

    # ── SoC Guard ─────────────────────────────────────────────────────

    def _compute_soc_guard_marker(self) -> int:
        """Compute the SoC guard high_marker for the current window.

        Looks forward by the guard interval and finds the lowest planned
        discharge SoC in that window.  This prevents the battery from
        discharging below the planned level — even if unexpected loads
        (e.g. sauna) appear, the battery stops at the guard marker.

        Returns an integer percentage (1-100).
        """
        cfg = self._build_battery_config()
        if self._last_result is None:
            return max(MARKER_MIN, int(cfg.soc_min))

        guard_interval = self._config_int(
            CONF_SOC_GUARD_INTERVAL, DEFAULT_SOC_GUARD_INTERVAL
        )
        if guard_interval <= 0:
            return max(MARKER_MIN, int(cfg.soc_min))

        now_slot = _current_slot_index()
        interval_slots = max(guard_interval // 15, 1)
        end_slot = min(now_slot + interval_slots, SLOTS_PER_DAY - 1)
        plan = self._last_result.slots

        # Find the lowest discharge SoC target in this window
        min_soc: float | None = None
        for i in range(now_slot, min(end_slot + 1, len(plan))):
            if plan[i].action == "discharge":
                if min_soc is None or plan[i].soc_after < min_soc:
                    min_soc = plan[i].soc_after

        if min_soc is not None:
            marker = max(int(min_soc), int(cfg.soc_min))
        else:
            # No discharge in this window — use soc_min (most permissive).
            # This is safe because non-discharge slots (idle/charge) don't
            # draw from the battery via grid, so the marker is a no-op.
            marker = int(cfg.soc_min)

        # User rule floors: a user discharge@N rule in the look-ahead
        # window is authoritative — never drain below it.  The user's
        # floor is a "never below N" constraint, so it RAISES the marker
        # (the optimizer-derived floor is only a lower bound).  Using
        # min() here would let an optimizer discharge@15 elsewhere in the
        # window pull the marker down and the guard's global remap would
        # rewrite the user's discharge@40 byte to discharge-to-15.
        winners = getattr(self, "_last_user_winners", None)
        if winners is not None:
            guard_interval = self._config_int(
                CONF_SOC_GUARD_INTERVAL, DEFAULT_SOC_GUARD_INTERVAL
            ) or 120
            window_end = min(now_slot + max(guard_interval, 15) // 15, 96)
            for s in range(now_slot, window_end):
                w = winners[s] if s < len(winners) else None
                if w is not None and w.action == "discharge" and w.soc_target is not None:
                    marker = max(marker, w.soc_target)
        return max(MARKER_MIN, int(marker))

    @callback
    def _soc_guard_callback(self, now: datetime) -> None:
        """Periodic SoC guard timer — recompute and push updated marker."""
        if self._last_result is None or self._last_sent_slots is None:
            return
        self.hass.async_create_task(self._push_guard_update())

    async def _push_guard_update(self) -> None:
        """Recompute the SoC guard marker and resend if changed."""
        if not self._emaldo_control_enabled:
            return
        if self._last_sent_slots is None or self._last_result is None:
            return

        if not self.hass.services.has_service(EMALDO_DOMAIN, "apply_bulk_schedule"):
            return

        new_marker = self._compute_soc_guard_marker()
        if new_marker == self._current_guard_marker:
            _LOGGER.debug("SoC guard: high_marker unchanged at %d%%", new_marker)
            return

        cfg = self._build_battery_config()
        low_marker = self._resolved_low_marker(cfg, new_marker)
        old_marker = self._current_guard_marker

        # Rebuild slot values with the new discharge byte
        slot_values = list(self._last_sent_slots)
        for i, val in enumerate(slot_values):
            if val > 0x80:  # discharge byte
                slot_values[i] = (256 - new_marker) & 0xFF

        self._current_guard_marker = new_marker
        self._last_sent_slots = slot_values

        _LOGGER.info(
            "SoC guard update: high_marker %d%% → %d%%",
            old_marker or 0, new_marker,
        )

        try:
            guard_data: dict[str, Any] = {
                "slots": slot_values,
                "high_marker": new_marker,
                "low_marker": low_marker,
            }
            if self._emaldo_device_id is None:
                self.resolve_emaldo_device()
            if self._emaldo_device_id:
                guard_data["device_id"] = self._emaldo_device_id
            await self.hass.services.async_call(
                EMALDO_DOMAIN,
                "apply_bulk_schedule",
                guard_data,
                blocking=True,
            )
        except Exception as err:
            _LOGGER.error("SoC guard push failed: %s", err)

    async def set_pv_strategy_enabled(self, enabled: bool, rerun: bool = True) -> None:
        """Set PV sell strategy enabled state.  Called by the switch entity.

        When rerun=True and the state changes, immediately re-runs the optimizer
        so the new strategy is reflected in the schedule and PV switch state.
        When rerun=False (e.g. called during HA startup restore), only updates
        the flag without triggering an optimizer run.
        """
        changed = self._pv_strategy_enabled != enabled
        self._pv_strategy_enabled = enabled
        if changed:
            _LOGGER.info("PV sell strategy %s", "enabled" if enabled else "disabled")
        if rerun and changed:
            await self.run_optimizer(reason="pv_strategy_changed", force=True)

    async def set_emaldo_control_enabled(self, enabled: bool, rerun: bool = True) -> None:
        """Set Emaldo control enabled state. Called by the switch entity.

        When enabled: optimizer can push schedules to the battery via apply_bulk_schedule.
        When disabled: optimizer runs but does not send any commands to Emaldo.

        When rerun=True and the state changes, immediately re-runs the optimizer.
        When rerun=False (e.g. called during HA startup restore), only updates
        the flag without triggering an optimizer run.
        """
        changed = self._emaldo_control_enabled != enabled
        self._emaldo_control_enabled = enabled
        if changed:
            _LOGGER.info("Emaldo control %s", "enabled" if enabled else "disabled")
        if rerun and changed:
            await self.run_optimizer(reason="emaldo_control_changed", force=True)

    async def set_rule_enabled(self, subentry_id: str, enabled: bool) -> None:
        """Enable/disable a single User Schedule rule (Pause/Resume).

        Persists the flag onto the rule subentry (merge, not overwrite),
        refreshes the subentry title (disabled rules show "(disabled)"). The
        schedule is recomputed by the update listener the change fires.
        """
        sub = self._entry.subentries.get(subentry_id)
        if sub is None:
            return
        data = {**dict(sub.data), "enabled": bool(enabled)}
        title = rule_title(rule_from_data(data))
        # @callback (returns bool, not a coroutine): awaiting it raised
        # TypeError after the update.
        changed = self.hass.config_entries.async_update_subentry(
            self._entry, sub, data=data, title=title
        )
        # A changed subentry fires the entry's update listener, which re-runs
        # the optimizer (config_change) once HA has started. A second run here
        # would overlap it: run_optimizer is not serialized.
        if changed and not self._ha_started:
            await self.run_optimizer(reason="rule_enabled_changed", force=True)

    async def _set_pv_switch(self, turn_on: bool) -> None:
        """Turn the Emaldo third-party PV switch on or off.

        The Emaldo unique_id key for the PV switch is ``thirdparty_pv_on``
        (domain: switch).  Falls back to ``switch.power_store_third_party_pv``
        if auto-discovery fails.
        """
        entity_id = self._resolve_emaldo_entity("thirdparty_pv_on", domain="switch")
        if entity_id is None:
            entity_id = "switch.power_store_third_party_pv"
            _LOGGER.debug(
                "PV switch auto-discovery failed — using fallback '%s'", entity_id
            )
        service = "turn_on" if turn_on else "turn_off"
        try:
            await self.hass.services.async_call(
                "switch", service, {"entity_id": entity_id}, blocking=True,
            )
            self._pv_switch_state = turn_on
            self._pv_switch_owned = turn_on
            _LOGGER.debug("PV switch %s: %s", entity_id, service)
        except Exception as err:
            _LOGGER.error(
                "Failed to %s PV switch '%s': %s", service, entity_id, err
            )

    def _pv_cut_active(self, result: OptimizationResult) -> bool:
        """Whether the full-battery third-party PV cut is active (issue #28).

        Latched: once it fires at soc_max it stays on until SoC drops below
        pv_cut_resume_soc, so the switch does not toggle as the battery hovers
        at full. Returns False (and clears the latch) when the feature is
        disabled, on a cloudy day (no surplus, so no pulses), or when the
        current slot is a charge -- the battery needs third-party PV then.

        Cutting PV at full SoC cannot deprive the house of energy: a full
        battery cannot absorb another kWh, so the surplus is exported via the
        other path regardless. The only open question (issue #28) is whether
        Emaldo still discharges to cover house load while PV is off at 100 %
        SoC; the SoC-threshold resume is the part that depends on it.
        """
        if not self.config.get(
            CONF_ENABLE_PV_CUT_WHEN_FULL, DEFAULT_ENABLE_PV_CUT_WHEN_FULL
        ):
            self._pv_cut_latch = False
            return False
        if result is None:
            return False
        # Cloudy day: no surplus, no pulses -- never cut.
        solar_today = self._get_solcast_forecast("today")
        total_solar_kwh = sum(solar_today) * 0.25  # SLOT_DURATION_HOURS
        min_forecast = self.config.get(
            CONF_SOLAR_SELL_MIN_FORECAST_KWH, DEFAULT_SOLAR_SELL_MIN_FORECAST_KWH
        )
        if total_solar_kwh < min_forecast:
            self._pv_cut_latch = False
            return False
        now_slot = _current_slot_index()
        if now_slot >= len(result.slots):
            return self._pv_cut_latch
        action = result.slots[now_slot].action
        if action in ("charge", "charge_floor"):
            # Battery needs third-party PV to charge -- do not cut.
            self._pv_cut_latch = False
            return False
        soc_max = self.config.get(CONF_SOC_MAX, DEFAULT_SOC_MAX)
        resume_soc = self.config.get(CONF_PV_CUT_RESUME_SOC, DEFAULT_PV_CUT_RESUME_SOC)
        soc = self._last_known_soc
        if soc is None:
            soc = result.slots[now_slot].soc_after
        if not self._pv_cut_latch:
            if soc >= soc_max:
                self._pv_cut_latch = True
        elif soc < resume_soc:
            self._pv_cut_latch = False
        return self._pv_cut_latch

    def _desired_pv_state_now(self, result: OptimizationResult | None) -> bool:
        """Return the effective desired PV switch state for the current slot.

        This folds in all runtime guards (strategy disabled, cloudy-day guard,
        full-battery PV cut) so both immediate apply and periodic reconciliation
        use identical logic.
        """
        if not self._pv_strategy_enabled or result is None:
            return True

        # Solar forecast guard: skip strategy on cloudy days.
        solar_today = self._get_solcast_forecast("today")
        total_solar_kwh = sum(solar_today) * 0.25  # SLOT_DURATION_HOURS
        min_forecast = self.config.get(
            CONF_SOLAR_SELL_MIN_FORECAST_KWH, DEFAULT_SOLAR_SELL_MIN_FORECAST_KWH
        )
        if total_solar_kwh < min_forecast:
            return True

        now_slot = _current_slot_index()
        pv_slots = result.thirdparty_pv_slots
        if self._pv_cut_active(result):
            return False
        return pv_slots[now_slot] if now_slot < len(pv_slots) else True

    async def _ensure_pv_switch_matches_plan(self, desired_on: bool) -> None:
        """Ensure actual Emaldo third-party PV switch state matches desired state."""
        entity_id = self._resolve_emaldo_entity("thirdparty_pv_on", domain="switch")
        if entity_id is None:
            entity_id = "switch.power_store_third_party_pv"

        state_obj = self.hass.states.get(entity_id)
        actual_on: bool | None = None
        if state_obj is not None and state_obj.state in ("on", "off"):
            actual_on = state_obj.state == "on"

        # Keep cache aligned with authoritative HA state when available.
        if actual_on is not None:
            self._pv_switch_state = actual_on

        # Defer when the switch entity is missing or its state is unknown
        # (unavailable/unknown). No correction is possible without an actual
        # state, and forcing one risks writing to the wrong entity volume.
        if actual_on is None:
            _LOGGER.debug(
                "PV switch state unknown (entity=%s) — deferring state sync",
                entity_id,
            )
            return

        if actual_on != desired_on:
            _LOGGER.warning(
                "PV switch mismatch: actual=%s, desired=%s — correcting",
                "on" if actual_on else "off",
                "on" if desired_on else "off",
            )
            await self._set_pv_switch(desired_on)

    async def _apply_pv_strategy(self, result: OptimizationResult) -> None:
        """Apply the PV sell strategy by controlling the Emaldo PV switch.

        Reads result.thirdparty_pv_slots for the current slot, applies the
        desired PV switch state immediately, then schedules async_call_later
        callbacks for each upcoming slot-boundary state transition.

        Guard: if today's total Solcast forecast < CONF_SOLAR_SELL_MIN_FORECAST_KWH,
        the strategy is skipped (keep PV on — cloudy day).
        """
        # Cancel all pending transition timers from the previous run.
        for unsub in self._unsub_pv_transitions:
            unsub()
        self._unsub_pv_transitions.clear()

        if not self._emaldo_control_enabled:
            return

        if not self._pv_strategy_enabled:
            # Strategy is off — hand the switch back, but only if we were the one
            # that took it.  Asserting "third-party PV on" on a unit that has no
            # third-party PV writes a switch the user owns and changes the
            # Emaldo's control model, so it must never happen.
            owned_by_us_off = self._pv_switch_owned is False
            self._pv_cut_latch = False
            self._pv_switch_owned = None
            if owned_by_us_off:
                await self._ensure_pv_switch_matches_plan(True)
                # The hand-back write itself re-marked the switch as ours; we are
                # done with it, so the invariant "after this branch we own
                # nothing" has to be restored explicitly.
                self._pv_switch_owned = None
            return

        # Solar forecast guard: skip on cloudy days.
        solar_today = self._get_solcast_forecast("today")
        total_solar_kwh = sum(solar_today) * 0.25  # SLOT_DURATION_HOURS
        min_forecast = self.config.get(
            CONF_SOLAR_SELL_MIN_FORECAST_KWH, DEFAULT_SOLAR_SELL_MIN_FORECAST_KWH
        )
        if total_solar_kwh < min_forecast:
            # Cloudy day: no surplus, no pulses — clear the cut latch.
            self._pv_cut_latch = False
            _LOGGER.debug(
                "PV strategy: solar forecast %.1f kWh < %.1f kWh threshold — "
                "strategy inactive today",
                total_solar_kwh, min_forecast,
            )
            await self._ensure_pv_switch_matches_plan(True)
            return

        now_slot = _current_slot_index()
        pv_slots = result.thirdparty_pv_slots

        # Apply current slot's desired state. This is cut-aware (issue #28): when the
        # battery is full the cut overrides the sell strategy so PV stays off.
        current_pv_on = self._desired_pv_state_now(result)
        await self._ensure_pv_switch_matches_plan(current_pv_on)

        # Schedule transition callbacks for each upcoming state change.
        now = dt_util.now()
        n_transitions = 0
        for s in range(now_slot + 1, SLOTS_PER_DAY):
            desired = pv_slots[s] if s < len(pv_slots) else True
            prev_desired = pv_slots[s - 1] if (s - 1) < len(pv_slots) else True
            if desired == prev_desired:
                continue  # No state change at this boundary

            slot_start_hour = (s * 15) // 60
            slot_start_min = (s * 15) % 60
            target_dt = now.replace(
                hour=slot_start_hour,
                minute=slot_start_min,
                second=0,
                microsecond=0,
            )
            if target_dt <= now:
                continue  # Already past (shouldn't happen for s > now_slot)

            delay_seconds = (target_dt - now).total_seconds()
            pv_on = desired

            def _make_transition_cb(switch_on: bool) -> CALLBACK_TYPE:
                @callback
                def _transition(_now) -> None:
                    # Local copy: assigning switch_on directly would make it
                    # local to this function and raise UnboundLocalError (#33).
                    on = switch_on
                    # Full-battery cut overrides the sell-strategy transition
                    # (issue #28): if the battery is full when this boundary
                    # fires, keep PV off so Emaldo stops its top-off pulses.
                    if self._last_result is not None and self._pv_cut_active(
                        self._last_result
                    ):
                        on = False
                    self.hass.async_create_task(self._set_pv_switch(on))
                return _transition

            unsub = async_call_later(
                self.hass, delay_seconds, _make_transition_cb(pv_on)
            )
            self._unsub_pv_transitions.append(unsub)
            n_transitions += 1
            _LOGGER.debug(
                "PV transition at slot %d (%02d:%02d): PV %s",
                s, slot_start_hour, slot_start_min,
                "on" if pv_on else "off",
            )

        if n_transitions:
            _LOGGER.info(
                "PV sell strategy: %d transitions scheduled", n_transitions
            )

    @callback
    def _pv_reconcile_callback(self, _now) -> None:
        """Periodic check: correct the PV switch if it diverged from the plan."""
        if not self._pv_strategy_enabled or self._last_result is None:
            return
        self.hass.async_create_task(self._reconcile_pv_switch())

    async def _reconcile_pv_switch(self) -> None:
        """Verify the PV switch state matches the current plan and fix if not.

        Reads the actual entity state from HA rather than relying on the internal
        _pv_switch_state cache.  This catches cases where the service call was
        accepted by HA but the Emaldo device did not apply it (e.g. dropped
        connection), which would leave _pv_switch_state out of sync with reality.
        """
        if not self._emaldo_control_enabled or self._last_result is None:
            return
        desired = self._desired_pv_state_now(self._last_result)
        await self._ensure_pv_switch_matches_plan(desired)

    @callback
    def async_shutdown(self) -> None:
        """Clean up listeners."""
        # A run already in flight must not push, sell or arm timers after this:
        # after a reload a new coordinator owns the battery.
        self._shut_down = True
        for unsub in self._unsub_pv_transitions:
            unsub()
        self._unsub_pv_transitions.clear()
        for unsub in self._unsub_listeners:
            unsub()
        self._unsub_listeners.clear()
        if self._unsub_guard is not None:
            self._unsub_guard()
            self._unsub_guard = None
        if self._unsub_ha_started is not None:
            self._unsub_ha_started()
            self._unsub_ha_started = None
        self._startup_stopped = True
        if self._unsub_startup is not None:
            self._unsub_startup()
            self._unsub_startup = None
        # Issue #23: best-effort for a clean unload only.  This is a synchronous
        # @callback and cannot await, so the stop is handed to the event loop as
        # a task and may not finish before HA exits — nothing may depend on it.
        # Correctness rests on _restore_sell_back_to_grid_after_restart(), which
        # runs off the persisted marker.  Public entry point on purpose: the
        # lock is not held here, and asyncio.Lock is not reentrant.
        if self._sell_back_to_grid_saved:
            self.hass.async_create_task(self._stop_manual_selling())

    async def _async_update_data(self) -> dict[str, Any]:
        """DataUpdateCoordinator callback — returns current state."""
        return {
            "result": self._last_result,
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "reason": self._last_reason,
            "activated_time": self._activated_time,
        }
