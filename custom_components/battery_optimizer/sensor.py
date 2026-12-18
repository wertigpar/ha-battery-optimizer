"""Sensor platform for Battery Optimizer."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_WEAR_COST,
    CONF_SALES_COMMISSION,
    CONF_TRANSFER_FEE_BUY,
    CONF_VAT_MULTIPLIER,
    DEFAULT_BATTERY_CAPACITY_KWH,
    DEFAULT_BATTERY_WEAR_COST,
    DEFAULT_SALES_COMMISSION,
    DEFAULT_TRANSFER_FEE_BUY,
    DEFAULT_VAT_MULTIPLIER,
    DOMAIN,
    SLOTS_PER_DAY,
    SLOT_DURATION_HOURS,
    SOLAR_REGIME_ENGAGE,
    SOLAR_REGIME_DISENGAGE,
    SOLAR_REGIME_DEBOUNCE_DAYS,
    currency_for_timezone,
)
from .solar_balance import solar_balance_report
from .coordinator import BatteryOptimizerCoordinator, _current_slot_index
from .cost_history import compact_records
from .optimizer import (
    OptimizationResult,
    baseline_cost_breakdown,
    emaldo_plan_cost_breakdown,
    optimizer_plan_cost_breakdown,
)
from .rules import sources_summary

_LOGGER = logging.getLogger(__name__)

# Noise floor for a per-slot grid import reading, in kWh. Below this the
# slot carries no usable import signal. Shared by grid_charge (which also
# requires a SoC rise) and solar_charge (which requires no import), so the
# two accumulators stay complementary.
GRID_IMPORT_NOISE_FLOOR_KWH = 0.001


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Battery Optimizer sensors from a config entry."""
    coordinator: BatteryOptimizerCoordinator = hass.data[DOMAIN][entry.entry_id]

    async_add_entities([
        OptimizerStatusSensor(coordinator, entry),
        LastRunSensor(coordinator, entry),
        CurrentActionSensor(coordinator, entry),
        EstimatedSavingsSensor(coordinator, entry),
        BaselineCostSensor(coordinator, entry),
        EmaldoPlanCostSensor(coordinator, entry),
        OptimizerPlanCostSensor(coordinator, entry),
        TomorrowEstimatedSavingsSensor(coordinator, entry),
        TomorrowBaselineCostSensor(coordinator, entry),
        TomorrowEmaldoPlanCostSensor(coordinator, entry),
        TomorrowOptimizerPlanCostSensor(coordinator, entry),
        EmaldoScheduleChartSensor(coordinator, entry),
        ScheduleChartSensor(coordinator, entry),
        ManualSellChartSensor(coordinator, entry),
        UserScheduleChartSensor(coordinator, entry),
        AutoBaseLoadSensor(coordinator, entry),
        PlanAccuracySensor(coordinator, entry),
        SolarRegimeSensor(coordinator, entry),
        SolarBalanceSensor(coordinator, entry),
        RealizedCostHistorySensor(coordinator, entry),
        RealizedCostTodaySensor(coordinator, entry),
        BatterySavingsSensor(coordinator, entry),
        PaybackSensor(coordinator, entry),
        VatMultiplierSensor(coordinator, entry),
        GridTransferFeeSensor(coordinator, entry),
        FeedInSalesCommissionSensor(coordinator, entry),
        BatteryWearCostSensor(coordinator, entry),
        ActiveCurrencySensor(coordinator, entry),
    ], config_subentry_id=coordinator._device_subentry_id())


class _BaseOptimizerSensor(CoordinatorEntity[BatteryOptimizerCoordinator], SensorEntity):
    """Base class for battery optimizer sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BatteryOptimizerCoordinator,
        entry: ConfigEntry,
        key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._key = key
        self._currency = coordinator.currency

    @property
    def device_info(self):
        """Return device info for the virtual Battery Optimizer device."""
        return self.coordinator.device_info

    @property
    def _result(self) -> OptimizationResult | None:
        return self.coordinator.last_result


class OptimizerStatusSensor(_BaseOptimizerSensor):
    """Shows the current optimizer status: idle, active, error."""


    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "status")
        self._attr_icon = "mdi:battery-sync"

    @property
    def native_value(self) -> str:
        if self._result is None:
            return "idle"
        now_slot = _current_slot_index()
        plan = self._result.slots
        if now_slot < len(plan) and plan[now_slot].action not in ("none", "idle"):
            return "active"
        return "scheduled"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"reason": self.coordinator.last_reason}
        if self._result:
            attrs["charge_slots"] = self._result.charge_slots
            attrs["discharge_slots"] = self._result.discharge_slots
            attrs["idle_slots"] = self._result.idle_slots
            attrs["safeguard_slots"] = self._result.safeguard_slots
        guard = self.coordinator.soc_guard_marker
        if guard is not None:
            attrs["soc_guard_marker"] = guard
        attrs["balancing_active"] = self.coordinator._is_balancing_active()
        return attrs


class LastRunSensor(_BaseOptimizerSensor):
    """Timestamp of the last optimization run."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "last_run")
        self._attr_icon = "mdi:clock-check-outline"

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.last_run


class CurrentActionSensor(_BaseOptimizerSensor):
    """Current slot action: charge, discharge, idle, etc."""


    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "current_action")
        self._attr_icon = "mdi:battery-arrow-up"

    @property
    def native_value(self) -> str:
        if self._result is None:
            return "unknown"
        now_slot = _current_slot_index()
        if now_slot < len(self._result.slots):
            return self._result.slots[now_slot].action
        return "unknown"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        now_slot = _current_slot_index()
        if now_slot >= len(self._result.slots):
            return {}
        sp = self._result.slots[now_slot]
        return {
            "slot_index": now_slot,
            "slot_value": sp.slot_value,
            "buy_price": round(sp.buy_price, 4),
            "sell_price": round(sp.sell_price, 4),
            "solar_kw": round(sp.solar_kw, 3),
            "soc_after": round(sp.soc_after, 1),
        }


class _TomorrowBaseOptimizerSensor(_BaseOptimizerSensor):
    """Base for tomorrow-preview sensors using last_result_tomorrow."""

    @property
    def _result(self) -> OptimizationResult | None:
        return self.coordinator.last_result_tomorrow


class EstimatedSavingsSensor(_BaseOptimizerSensor):
    """Rest-of-day estimated savings/profit from optimized schedule.

    Value is NET savings: gross savings minus battery wear cost, so the
    headline number reflects what is actually gained.  Gross savings and
    the wear breakdown are exposed as attributes.
    """

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "estimated_savings")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:currency-eur"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.net_profit, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return {
            "gross_savings": round(self._result.total_profit, 4),
            "wear_cost": round(self._result.wear_cost_total, 4),
            "cycled_kwh": round(self._result.cycled_kwh, 3),
        }


class _RealizedCostBaseSensor(_BaseOptimizerSensor):
    """Base for realized-cost sensors (currency measurement, signed, resets daily)."""

    _attr_device_class = None  # signed/non-monotonic/daily-reset: not a monetary total
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, entry, key: str) -> None:
        super().__init__(coordinator, entry, key)
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:currency-eur"


class RealizedCostHistorySensor(_RealizedCostBaseSensor):
    """Per-15-min realized grid cost for elapsed slots (billed minus refunded).

    Native value is the latest slot's signed net cost (negative = refund), so
    HA's own history graph charts the cost wave directly. The ``slots``
    attribute carries today's per-slot records as JSON for an ApexCharts card.
    """

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "realized_cost_history")

    @property
    def native_value(self) -> float | None:
        latest = self.coordinator.realized_cost_latest
        if latest is None:
            return None
        return latest["net"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        today = self.coordinator.realized_cost_today
        latest = self.coordinator.realized_cost_latest
        attrs: dict[str, Any] = {
            "today_net": today["net"],
            "today_buy": today["buy"],
            "today_sell": today["sell"],
        }
        if latest is not None:
            attrs["slot"] = latest.get("slot")
            attrs["buy_price"] = latest.get("buy")
            attrs["sell_price"] = latest.get("sell")
            attrs["import_kwh"] = latest.get("import_kwh")
            attrs["export_kwh"] = latest.get("export_kwh")
        # Today's per-slot records for an ApexCharts history card, compacted
        # and bounded so the attribute stays under the recorder's 16384-byte
        # per-attribute cap (a full day near that cap would otherwise get the
        # attribute dropped from long-term statistics).
        attrs["slots"] = json.dumps(
            compact_records(self.coordinator.realized_cost_today_records),
            separators=(",", ":"),
        )
        return attrs


class BatterySavingsSensor(_BaseOptimizerSensor):
    """Running total of what the battery saved on the grid bill.

    Per slot: the grid cost without the battery minus the real grid cost,
    from the battery's energy counters (see ``battery_saving``). A lifetime
    total (no daily reset), so it can carry long-term statistics. It can go
    down: energy bought into the battery is a cost until it is used.
    """

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery_savings")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:piggy-bank"

    @property
    def native_value(self) -> float:
        return round(self.coordinator.battery_savings["total"], 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self.coordinator.battery_savings
        return {
            "since": s["since"],
            "slots": s["slots"],
            "rate_per_day": s["rate_per_day"],
            "rate_days": s["rate_days"],
        }


class PaybackSensor(_BaseOptimizerSensor):
    """Share of the battery investment earned back (savings + grid rewards)."""

    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "payback")
        self._attr_icon = "mdi:cash-check"

    @property
    def native_value(self) -> float | None:
        payback = self.coordinator.payback
        return None if payback is None else payback["percent"]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        payback = self.coordinator.payback
        if payback is None:
            return None
        return {k: v for k, v in payback.items() if k != "percent"} | {
            "currency": self._currency
        }


class RealizedCostTodaySensor(_RealizedCostBaseSensor):
    """Signed net grid cost realized so far today (billed minus refunded)."""

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "realized_cost_today")

    @property
    def native_value(self) -> float:
        return self.coordinator.realized_cost_today["net"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        today = self.coordinator.realized_cost_today
        records = self.coordinator.realized_cost_today_records
        import_kwh = sum(r.get("import_kwh", 0.0) for r in records)
        export_kwh = sum(r.get("export_kwh", 0.0) for r in records)

        # Energy breakdown from per-slot SoC deltas + action classification.
        # soc_delta is in percent (from the SoC sensor); convert to kWh via
        # the configured battery capacity.
        capacity = self.coordinator.config.get(
            CONF_BATTERY_CAPACITY_KWH, DEFAULT_BATTERY_CAPACITY_KWH)

        grid_charge = 0.0
        solar_charge = 0.0
        discharge = 0.0
        idle_drain = 0.0

        for r in records:
            act = r.get("action", "")
            sd = r.get("soc_delta", 0.0)
            ik = r.get("import_kwh", 0.0)
            sd_kwh = sd / 100.0 * capacity

            # Measured, not planned.  The planner's action label says nothing
            # about whether the battery actually gained charge, so the SoC
            # delta decides and the import meter supplies the quantity.
            # Import in a slot with no SoC rise is house load, and is not
            # booked as battery charge.
            if ik > GRID_IMPORT_NOISE_FLOOR_KWH and sd_kwh > 0:
                grid_charge += ik

            if act in ("charge", "charge_floor"):
                # Reached only when there was NO import, so a battery rise
                # here is solar.  Nothing changes for the other actions.
                if ik <= GRID_IMPORT_NOISE_FLOOR_KWH and sd_kwh > 0:
                    solar_charge += sd_kwh
            elif act == "discharge":
                if sd_kwh < 0:
                    discharge += abs(sd_kwh)
            elif act == "idle":
                if sd_kwh < 0:
                    idle_drain += abs(sd_kwh)

        return {
            "buy_total": today["buy"],
            "sell_total": today["sell"],
            "import_kwh": round(import_kwh, 3),
            "export_kwh": round(export_kwh, 3),
            "grid_charge_kwh": round(grid_charge, 3),
            "solar_charge_kwh": round(solar_charge, 3),
            "discharge_kwh": round(discharge, 3),
            "idle_drain_kwh": round(idle_drain, 3),
        }


class BaselineCostSensor(_BaseOptimizerSensor):
    """Rest-of-day estimated cost without any battery (pure grid purchase)."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "baseline_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:cash-remove"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.baseline_cost, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return baseline_cost_breakdown(self._result)


class EmaldoPlanCostSensor(_BaseOptimizerSensor):
    """Rest-of-day estimated cost following Emaldo's internal AI schedule."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "emaldo_plan_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:robot"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.emaldo_cost, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return emaldo_plan_cost_breakdown(self._result)


class OptimizerPlanCostSensor(_BaseOptimizerSensor):
    """Rest-of-day estimated cost following the optimizer's schedule."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "optimizer_plan_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:battery-arrow-up"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        # Net plan cost: baseline minus NET savings (wear included).
        return round(self._result.baseline_cost - self._result.net_profit, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return optimizer_plan_cost_breakdown(self._result)


class TomorrowEstimatedSavingsSensor(_TomorrowBaseOptimizerSensor):
    """Tomorrow estimated savings/profit from optimized schedule."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "tomorrow_estimated_savings")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:currency-eur"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.net_profit, 4)


class TomorrowBaselineCostSensor(_TomorrowBaseOptimizerSensor):
    """Tomorrow estimated cost without any battery (pure grid purchase)."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "tomorrow_baseline_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:cash-remove"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.baseline_cost, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return baseline_cost_breakdown(self._result)


class TomorrowEmaldoPlanCostSensor(_TomorrowBaseOptimizerSensor):
    """Tomorrow estimated cost following Emaldo's internal AI schedule."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "tomorrow_emaldo_plan_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:robot"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        return round(self._result.emaldo_cost, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return emaldo_plan_cost_breakdown(self._result)


class TomorrowOptimizerPlanCostSensor(_TomorrowBaseOptimizerSensor):
    """Tomorrow estimated cost following the optimizer's schedule."""

    _attr_device_class = SensorDeviceClass.MONETARY

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "tomorrow_optimizer_plan_cost")
        self._attr_native_unit_of_measurement = self._currency
        self._attr_icon = "mdi:battery-arrow-up"

    @property
    def native_value(self) -> float | None:
        if self._result is None:
            return None
        # Net plan cost: baseline minus NET savings (wear included).
        return round(self._result.baseline_cost - self._result.net_profit, 4)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        return optimizer_plan_cost_breakdown(self._result)


class EmaldoScheduleChartSensor(_BaseOptimizerSensor):
    """Exposes the Emaldo AI's original schedule for dashboard visualization.

    Shows what Emaldo's internal AI planned before the optimizer overrides it.
    The state is a summary string; the full plan lives in attributes.
    """

    _unrecorded_attributes = frozenset({"schedule"})
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "emaldo_schedule_chart")
        self._attr_icon = "mdi:chart-timeline-variant"

    @staticmethod
    def _mode_to_state(mode: int) -> str:
        """Convert Emaldo mode integer to chart state label."""
        if mode == 1:
            return "Charge"
        if mode == -1:
            return "Discharge"
        return "Idle"

    @property
    def native_value(self) -> str:
        if self._result is None or not self._result.emaldo_modes:
            return "no_schedule"
        modes = self._result.emaldo_modes
        n_charge = sum(1 for m in modes if m == 1)
        n_discharge = sum(1 for m in modes if m == -1)
        n_idle = len(modes) - n_charge - n_discharge
        return f"{n_charge}C {n_discharge}D {n_idle}I"

    def _mode_window(self) -> list[int]:
        """Emaldo's plan modes across the full 48 h window.

        ``_split_result_by_day`` truncates ``emaldo_modes`` to one day on each
        half of the 192-slot result, so ``last_result`` only ever carries
        today and the second day has to come from ``last_result_tomorrow``.
        Emitted as-is: a one-day upstream payload is never padded, because a
        fabricated idle day would misreport Emaldo's intent.
        """
        if self._result is None:
            return []
        modes = list(self._result.emaldo_modes)
        tomorrow = self.coordinator.last_result_tomorrow
        if tomorrow is not None and tomorrow.emaldo_modes:
            modes.extend(tomorrow.emaldo_modes)
        return modes

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None or not self._result.emaldo_modes:
            return {}
        modes = self._mode_window()
        today_modes = self._result.emaldo_modes
        tomorrow_modes = (
            self.coordinator.last_result_tomorrow.emaldo_modes
            if self.coordinator.last_result_tomorrow is not None
            else []
        )
        slots_data = []
        # Up to 192 slots (today + tomorrow), bounded by what Emaldo returned.
        max_slots = min(len(modes), SLOTS_PER_DAY * 2)
        now_ha = dt_util.now()
        today_midnight = now_ha.replace(hour=0, minute=0, second=0, microsecond=0)
        for s, mode in enumerate(modes[:max_slots]):
            slot_of_day = s % SLOTS_PER_DAY
            h = (slot_of_day * 15) // 60
            m = (slot_of_day * 15) % 60
            day = 0 if s < SLOTS_PER_DAY else 1
            state = self._mode_to_state(mode)
            slot_dt = today_midnight + timedelta(days=day, minutes=slot_of_day * 15)
            # Pull price/solar from optimizer slots
            if day == 0:
                op = self._result.slots[s] if s < len(self._result.slots) else None
            else:
                tomorrow = self.coordinator.last_result_tomorrow
                idx = s - SLOTS_PER_DAY
                op = tomorrow.slots[idx] if tomorrow and idx < len(tomorrow.slots) else None
            slots_data.append({
                "slot": slot_of_day,
                "time": f"{h:02d}:{m:02d}",
                "t": slot_dt.isoformat(),
                "day": day,
                "state": state,
                "mode": mode,
                "buy": round(op.buy_price, 4) if op else 0.0,
                "sell": round(op.sell_price, 4) if op else 0.0,
                "solar": round(op.solar_kw, 3) if op else 0.0,
            })

        return {
            "schedule": slots_data,
            # Emaldo mode counts as received upstream. A one-day payload leaves
            # emaldo_slots_tomorrow at 0 and the second day stays empty -- that
            # is an upstream condition, not a sensor fault.
            "emaldo_slots": len(modes),
            "emaldo_slots_today": len(today_modes),
            "emaldo_slots_tomorrow": len(tomorrow_modes),
        }


class UserScheduleChartSensor(_BaseOptimizerSensor):
    """Exposes the user's schedule rules as a dashboard chart.

    Emits the full 48 h plan (today + tomorrow, 192 slots) so the chart
    overlays the other schedule charts on the same time axis. Slots a user
    rule governs carry source='user'; untouched slots carry source='optimizer'
    (drawn as zero bars by the dashboard generators, absent from the summary).
    """

    _unrecorded_attributes = frozenset({"schedule"})
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "user_schedule_chart")
        self._attr_icon = "mdi:calendar-clock"

    @property
    def native_value(self) -> str:
        if self.coordinator.last_sources is None:
            return "no_schedule"
        result = self._result
        bytes_ = result.slot_values if result is not None else []
        return sources_summary(self.coordinator.last_sources, bytes_)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        # No active custom user rule (state == "no_schedule"): emit the full
        # schedule with every slot sourced as "optimizer" so dashboards render
        # the baseline timeline (empty of user overrides) instead of a blank /
        # loading placeholder. This is the intended "no custom timings" view:
        # it surfaces the default/optimizer schedule, not fabricated user
        # activity (no slot carries source="user").
        result = self._result
        sources = self.coordinator.last_sources or ["optimizer"] * len(result.slots)
        winners = self.coordinator.last_user_winners or []
        pv = result.thirdparty_pv_slots
        pvs = self.coordinator.last_pv_sources or []
        now_ha = dt_util.now()
        today_midnight = now_ha.replace(hour=0, minute=0, second=0, microsecond=0)
        slots_data = []
        for sp in result.slots:
            idx = sp.index
            h, m = (idx * 15) // 60, (idx * 15) % 60
            state, target_soc = ScheduleChartSensor._slot_state_and_target(sp)
            w = winners[idx] if idx < len(winners) else None
            slot_dt = today_midnight + timedelta(minutes=idx * 15)
            slots_data.append({
                "slot": idx,
                "time": f"{h:02d}:{m:02d}",
                "t": slot_dt.isoformat(),
                "day": 0,
                "action": sp.action,
                "state": state,
                "target_soc": target_soc,
                "source": sources[idx] if idx < len(sources) else "optimizer",
                "soc_target": w.soc_target if w else None,
                "pv_sell": (not pv[idx]) if idx < len(pv) else False,
                "pv_source": pvs[idx] if idx < len(pvs) else "optimizer",
            })

        tomorrow = self.coordinator.last_result_tomorrow
        if tomorrow is not None:
            tom_sources = (
                self.coordinator.last_sources_tomorrow
                or ["optimizer"] * len(tomorrow.slots)
            )
            tom_winners = self.coordinator.last_user_winners_tomorrow or []
            tom_pv = tomorrow.thirdparty_pv_slots
            tom_pvs = self.coordinator.last_pv_sources_tomorrow or []
            for sp in tomorrow.slots:
                idx = sp.index
                h, m = (idx * 15) // 60, (idx * 15) % 60
                state, target_soc = ScheduleChartSensor._slot_state_and_target(sp)
                w = tom_winners[idx] if idx < len(tom_winners) else None
                slot_dt = today_midnight + timedelta(days=1, minutes=idx * 15)
                slots_data.append({
                    "slot": idx,
                    "time": f"{h:02d}:{m:02d}",
                    "t": slot_dt.isoformat(),
                    "day": 1,
                    "action": sp.action,
                    "state": state,
                    "target_soc": target_soc,
                    "source": tom_sources[idx] if idx < len(tom_sources) else "optimizer",
                    "soc_target": w.soc_target if w else None,
                    "pv_sell": (not tom_pv[idx]) if idx < len(tom_pv) else False,
                    "pv_source": tom_pvs[idx] if idx < len(tom_pvs) else "optimizer",
                })

        return {"schedule": slots_data}


class ScheduleChartSensor(_BaseOptimizerSensor):
    """Exposes the full schedule for dashboard visualization.

    The state is a summary string; the full plan lives in attributes.
    """

    _unrecorded_attributes = frozenset({"schedule", "soc_history"})
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "schedule_chart")
        self._attr_icon = "mdi:chart-timeline-variant"

    @staticmethod
    def _slot_state_and_target(sp) -> tuple[str, int | None]:
        """Derive chart state label and target SoC % from a SlotPlan."""
        if sp.action in ("charge", "charge_floor") and 1 <= sp.slot_value <= 100:
            return "Charge", sp.slot_value
        if sp.action == "discharge" and sp.slot_value > 128:
            return "Discharge", 256 - sp.slot_value
        return "Idle", None

    @property
    def native_value(self) -> str:
        if self._result is None:
            return "no_schedule"
        return (
            f"{self._result.charge_slots}C "
            f"{self._result.discharge_slots}D "
            f"{self._result.idle_slots}I"
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        slots_data = []
        pv_slots = self._result.thirdparty_pv_slots
        now_ha = dt_util.now()
        today_midnight = now_ha.replace(hour=0, minute=0, second=0, microsecond=0)
        for sp in self._result.slots:
            h = (sp.index * 15) // 60
            m = (sp.index * 15) % 60
            state, target_soc = self._slot_state_and_target(sp)
            pv_on = pv_slots[sp.index] if sp.index < len(pv_slots) else True
            slot_dt = today_midnight + timedelta(minutes=sp.index * 15)
            slots_data.append({
                "slot": sp.index,
                "time": f"{h:02d}:{m:02d}",
                "t": slot_dt.isoformat(),
                "day": 0,
                "action": sp.action,
                "state": state,
                "target_soc": target_soc,
                "value": None if sp.action == "none" else sp.slot_value,
                "past": sp.action == "none",
                "buy": round(sp.buy_price, 4),
                "sell": round(sp.sell_price, 4),
                "solar": round(sp.solar_kw, 3),
                "soc": round(sp.soc_after, 1),
                "profit": round(sp.profit, 4),
                "export_kwh": round(sp.export_kwh, 4),
                "pv_sell": not pv_on,
                "manual_sell": sp.sell_kwh > 0,
                "sell_source": sp.sell_source or None,
            })

        tomorrow = self.coordinator.last_result_tomorrow
        if tomorrow is not None:
            tom_pv_slots = tomorrow.thirdparty_pv_slots
            for sp in tomorrow.slots:
                h = (sp.index * 15) // 60
                m = (sp.index * 15) % 60
                state, target_soc = self._slot_state_and_target(sp)
                pv_on = tom_pv_slots[sp.index] if sp.index < len(tom_pv_slots) else True
                slot_dt = today_midnight + timedelta(days=1, minutes=sp.index * 15)
                slots_data.append({
                    "slot": sp.index,
                    "time": f"{h:02d}:{m:02d}",
                    "t": slot_dt.isoformat(),
                    "day": 1,
                    "action": sp.action,
                    "state": state,
                    "target_soc": target_soc,
                    "value": None if sp.action == "none" else sp.slot_value,
                "past": sp.action == "none",
                    "buy": round(sp.buy_price, 4),
                    "sell": round(sp.sell_price, 4),
                    "solar": round(sp.solar_kw, 3),
                    "soc": round(sp.soc_after, 1),
                    "profit": round(sp.profit, 4),
                    "export_kwh": round(sp.export_kwh, 4),
                    "pv_sell": not pv_on,
                    "manual_sell": sp.sell_kwh > 0,
                    "sell_source": sp.sell_source or None,
                })

        total = self._result.total_profit
        baseline = self._result.baseline_cost
        if tomorrow is not None:
            total += tomorrow.total_profit
            baseline += tomorrow.baseline_cost
        attrs: dict[str, Any] = {
            "schedule": slots_data,
            "total_profit": round(total, 4),
            "baseline_cost": round(baseline, 4),
            "activated_time": self.coordinator.activated_time,
        }
        guard = self.coordinator.soc_guard_marker
        if guard is not None:
            attrs["soc_guard_marker"] = guard
        attrs["soc_history"] = self.coordinator.actual_soc_history
        # Issue #36: push and device read-back bookkeeping, so a dashboard can
        # alarm on a lost override (plan_source cannot: it keeps the last
        # override read-back).
        attrs["enforcement"] = self.coordinator.enforcement_state
        return attrs


class ManualSellChartSensor(_BaseOptimizerSensor):
    """Exposes the forced-sell schedule for dashboard visualization.

    Shows which slots are planned for manual selling, the source
    (battery discharge vs PV surplus release), and profit estimates.
    """

    _unrecorded_attributes = frozenset({"manual_sell"})
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "manual_sell_chart")
        self._attr_icon = "mdi:chart-timeline"

    @property
    def native_value(self) -> str:
        if self._result is None:
            return "no_schedule"
        sell = self._result.sell_slots
        if not sell:
            return "no_schedule"
        bat_kwh = sum(
            sp.sell_kwh for sp in self._result.slots
            if sp.sell_kwh > 0 and sp.sell_source == "battery"
        )
        parts: list[str] = []
        if bat_kwh > 0:
            parts.append(f"battery {bat_kwh:.1f}")
        detail = f" ({' · '.join(parts)})" if parts else ""
        return f"{len(sell)} slots · {bat_kwh:.1f} kWh{detail}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._result is None:
            return {}
        sell_slots = self._result.sell_slots
        now_ha = dt_util.now()
        today_midnight = now_ha.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        sell_set = set(sell_slots)
        manual_sell: list[dict[str, Any]] = []
        bat_n = 0
        pv_n = 0
        for sp in self._result.slots:
            if sp.index not in sell_set:
                continue
            h = (sp.index * 15) // 60
            m = (sp.index * 15) % 60
            slot_dt = today_midnight + timedelta(minutes=sp.index * 15)
            entry = {
                "slot": sp.index,
                "time": f"{h:02d}:{m:02d}",
                "t": slot_dt.isoformat(),
                "source": sp.sell_source or None,
                "kwh": round(sp.sell_kwh, 3),
                "sell": round(sp.sell_price, 4),
                "buy": round(sp.buy_price, 4),
                "profit_est": round(sp.profit, 4),
            }
            manual_sell.append(entry)
            if sp.sell_source == "battery":
                bat_n += 1
        attrs: dict[str, Any] = {
            "manual_sell": manual_sell,
            "sell_target_kwh": round(self._result.sell_target_kwh, 3),
            "sell_revenue": round(self._result.sell_revenue, 4),
            "sell_profit": round(self._result.sell_profit, 4),
            "sources": {"battery": bat_n, "pv": pv_n},
        }
        return attrs


class AutoBaseLoadSensor(_BaseOptimizerSensor):
    """Exposes the auto-tuned base load kW for dashboard visibility.

    When auto-tune is disabled the value mirrors the configured
    ``base_load_kw``.  When enabled it shows the recorder-derived
    weekly average used by the optimizer.
    """

    _attr_native_unit_of_measurement = "kW"
    _attr_icon = "mdi:home-lightning-bolt-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "auto_base_load")

    @property
    def native_value(self) -> float | None:
        val = self.coordinator.auto_base_load_value
        return round(val, 3) if val is not None else None


class PlanAccuracySensor(_BaseOptimizerSensor):
    """Exposes plan-vs-actual accuracy for the window since the last optimizer run.

    State = discharge error (kWh): positive means battery discharged more than
    planned, negative means less.  Attributes contain the full breakdown.
    """

    _attr_native_unit_of_measurement = "kWh"
    _attr_icon = "mdi:chart-bell-curve-cumulative"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 3
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "plan_accuracy")

    @property
    def native_value(self) -> float | None:
        acc = self.coordinator.plan_accuracy
        if acc is None:
            return None
        return acc.get("discharge_error_kwh")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.plan_accuracy or {}


class SolarRegimeSensor(_BaseOptimizerSensor):
    """Durable no-refill regime: gate flag + EWMA trend for the discharge floor.

    State = ``engaged`` / ``not_engaged`` (or ``unknown`` before the first
    optimizer run).  Attributes expose the EWMA trend, today's raw
    scaled-forecast fraction, the debounce counters and the tuning thresholds
    — so the winter/snow discharge gate is explainable and its
    engagement/disengagement is predictable (counters count down to the flip).
    """

    _attr_icon = "mdi:sun-snowflake"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "solar_regime")

    @property
    def native_value(self) -> str:
        regime = self.coordinator._solar_regime
        if regime is None:
            return "unknown"
        return "engaged" if regime.get("engaged") else "not_engaged"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        regime = self.coordinator._solar_regime
        attrs: dict[str, Any] = {
            "engage_threshold": SOLAR_REGIME_ENGAGE,
            "disengage_threshold": SOLAR_REGIME_DISENGAGE,
            "debounce_days": SOLAR_REGIME_DEBOUNCE_DAYS,
        }
        if regime is None:
            return attrs
        attrs["ewma"] = regime.get("ewma")
        attrs["forecast_fraction"] = self.coordinator._solar_regime_fraction
        attrs["low_days"] = regime.get("low_days")
        attrs["high_days"] = regime.get("high_days")
        attrs["last_updated"] = regime.get("date") or None
        attrs["band_kwh"] = self.coordinator._solar_regime_band_kwh
        return attrs


class SolarBalanceSensor(_BaseOptimizerSensor):
    """Self-sufficiency context: avg daily solar production vs base load.

    State = average daily solar production (kWh) over the trailing 7 days,
    derived from the persisted accuracy records (per-run external-counter
    deltas summed per calendar date — display/context only, never gates
    planning).  Unknown before ≥5 sampled days exist.  Attributes expose the
    base-load comparison and the usable band, so dashboards can answer "is
    the home a structural net importer/exporter and how long could a full
    battery alone cover base load?".
    """

    _attr_native_unit_of_measurement = "kWh"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:solar-power"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "solar_balance")

    @property
    def native_value(self) -> float | None:
        report = self._report
        return report.get("avg_daily_solar_kwh") if report else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"solar_source": None}
        hist = self.coordinator._accuracy_history
        if hist:
            attrs["solar_source"] = hist[-1].get("solar_source")
        report = self._report
        if not report:
            return attrs
        attrs.update(report)
        return attrs

    @property
    def _report(self) -> dict | None:
        opts = self.coordinator.config_entry.options
        band = None
        try:
            capacity = float(opts.get("battery_capacity_kwh") or 0.0)
            soc_max = float(opts.get("soc_max") or 0.0)
            soc_min = float(opts.get("soc_min") or 0.0)
            if capacity > 0.0:
                band = round(capacity * (soc_max - soc_min) / 100.0, 1)
        except (TypeError, ValueError):
            band = None
        return solar_balance_report(
            self.coordinator._accuracy_history,
            self.coordinator.auto_base_load_value,
            band,
        )


class VatMultiplierSensor(_BaseOptimizerSensor):
    """Diagnostic: configured VAT multiplier applied to import energy cost."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "vat_multiplier")

    @property
    def native_value(self) -> float:
        return float(
            self.coordinator.config_entry.options.get(
                CONF_VAT_MULTIPLIER, self.coordinator._locale.vat_multiplier
            )
        )


class GridTransferFeeSensor(_BaseOptimizerSensor):
    """Diagnostic: configured grid transfer fee (€/kWh) on imported energy."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "grid_transfer_fee")

    @property
    def native_unit_of_measurement(self) -> str:
        return f"{self._currency}/kWh"

    @property
    def native_value(self) -> float:
        return float(
            self.coordinator.config_entry.options.get(
                CONF_TRANSFER_FEE_BUY, self.coordinator._locale.transfer_fee_buy
            )
        )


class FeedInSalesCommissionSensor(_BaseOptimizerSensor):
    """Diagnostic: configured retailer sales commission (€/kWh) on feed-in."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "feed_in_sales_commission")

    @property
    def native_unit_of_measurement(self) -> str:
        return f"{self._currency}/kWh"

    @property
    def native_value(self) -> float:
        return float(
            self.coordinator.config_entry.options.get(
                CONF_SALES_COMMISSION, self.coordinator._locale.sales_commission
            )
        )


class BatteryWearCostSensor(_BaseOptimizerSensor):
    """Diagnostic: configured battery wear cost (€/kWh cycled) used by the optimizer."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery_wear_cost")

    @property
    def native_unit_of_measurement(self) -> str:
        return f"{self._currency}/kWh"

    @property
    def native_value(self) -> float:
        return float(
            self.coordinator.config_entry.options.get(
                CONF_BATTERY_WEAR_COST, self.coordinator._locale.battery_wear_cost
            )
        )


class ActiveCurrencySensor(_BaseOptimizerSensor):
    """Diagnostic: the currency in use, and which input decided it."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:cash-multiple"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "active_currency")

    @property
    def native_value(self) -> str:
        return self.coordinator.currency

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.currency_info
