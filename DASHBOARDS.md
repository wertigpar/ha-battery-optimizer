# Dashboard Cards

Example dashboard cards for the Battery Optimizer sensors. Back to the [README](README.md).

## Before copying a card

Most charts use [ApexCharts Card](https://github.com/RomRider/apexcharts-card) from HACS.
The native Home Assistant `history-graph` example under [Realized Grid Cost](#realized-grid-cost)
works without it.

Open **Developer Tools → States** and find the entities used by the card.
IDs can vary with the configuration entry name and installation history.
For example, the User Schedule sensor may end in `_user_schedule` or
`_user_schedule_chart`. Look for the `schedule` attribute and use the matching
entity ID throughout the card, including any JavaScript references.

## Contents

- [Optimized Schedule](#optimized-schedule)
- [Manual Sell Schedule](#manual-sell-schedule)
- [Price, SoC & Solar](#price-soc--solar)
- [Realized Grid Cost](#realized-grid-cost)
- [Battery Savings and Payback](#battery-savings-and-payback)
- [Third-Party PV Schedule](#third-party-pv-schedule)
- [Internal Schedule](#internal-schedule)
- [Schedule Source](#schedule-source)
- [User Schedule](#user-schedule)
- [Active Schedule (AI vs Optimizer)](#active-schedule-ai-vs-optimizer)
- [Plan vs Actual](#plan-vs-actual)
- [SoC and Emaldo Reserves](#soc-and-emaldo-reserves)

## Optimized Schedule

![Optimized Schedule](images/dashboards/optimized-schedule.png)

Shows the optimizer's planned battery schedule for every 15-minute slot as
uniform-height colored bars. Three states: **Charge** (from grid), **Discharge**,
and **Idle** (holds battery; excess solar charges naturally during idle).

```yaml
type: custom:apexcharts-card
header:
  title: Optimized Schedule
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 150px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 1.1
series:
  - entity: sensor.battery_optimizer_schedule_chart
    name: Charge
    type: column
    color: "#2ecc71"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Charge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: Discharge
    type: column
    color: "#e74c3c"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Discharge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: Idle
    type: column
    color: "#bdc3c7"
    opacity: 0.5
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Idle' ? 1 : null
      ]);
```

- **Green** = charge from grid at cheap rates
- **Red** = discharge to self-consume (avoid grid purchase)
- **Gray** = idle — hold battery, excess solar charges naturally

## Manual Sell Schedule

Shows the forced-sell (price-peak arbitrage) window: **battery**-tier slots
(service-driven discharge via emaldo manual selling) vs **pv**-tier slots
(solar surplus released to idle so the inverter auto-exports). Only present
when forced sell is enabled and a profitable window clears the gate. Otherwise
`manual_sell` is empty and the chart draws a clean empty (zero) area — the
zero-fallback point keeps apexcharts-card from hanging on its `Loading...`
overlay.

```yaml
type: custom:apexcharts-card
header:
  title: Manual Sell Schedule
  show: true
  show_states: false
graph_span: 24h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 120px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
yaxis:
  - show: false
    min: 0
    max: 1.1
series:
  - entity: sensor.battery_optimizer_configuration_manual_sell_schedule
    name: Battery sell
    type: column
    color: "#e67e22"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.manual_sell || [];
      if (schedule.length === 0) return [[new Date().getTime(), 0]];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'battery' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_configuration_manual_sell_schedule
    name: PV sell
    type: column
    color: "#f1c40f"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.manual_sell || [];
      if (schedule.length === 0) return [[new Date().getTime(), 0]];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'pv' ? 1 : null
      ]);
```

- **Orange** = battery-tier sell (emaldo manual-selling service, wear + round-trip priced in)
- **Yellow** = PV-tier sell (release-to-idle, inverter auto-exports, no wear)
- State/attributes: `manual_sell` list (slot, time, `source`, `kwh`, `sell`, `buy`, `profit_est`), `sell_target_kwh`, `sell_revenue`, `sell_profit`, `sources` split

## Price, SoC & Solar

![Price, SoC & Solar](images/dashboards/price-soc-solar.png)

Shows electricity prices, the planned SoC trajectory, and solar forecast to explain *why*
the optimizer chose each action.

```yaml
type: custom:apexcharts-card
header:
  title: Total Price, SoC Estimate & Solar Forecast
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
yaxis:
  - id: soc
    min: 0
    max: 100
    apex_config:
      decimalsInFloat: 0
      title:
        text: "SoC %"
  - id: price
    opposite: true
    min: ~0
    apex_config:
      decimalsInFloat: 1
      title:
        text: "c/kWh"
  - id: solar
    show: false
    min: 0
    max: 7
    apex_config:
      title:
        text: "kW"
apex_config:
  chart:
    height: 250px
  legend:
    show: true
series:
  - entity: sensor.battery_optimizer_schedule_chart
    name: Battery SoC Forecast
    type: area
    yaxis_id: soc
    stroke_width: 2
    opacity: 0.15
    color: "#9b59b6"
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      const now = Date.now();
      return schedule
        .filter(s => new Date(s.t).getTime() >= now)
        .map(s => [new Date(s.t).getTime(), s.soc]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: Buy Total Cost
    type: line
    yaxis_id: price
    stroke_width: 2
    color: "#3498db"
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        Math.round(s.buy * 10000) / 100
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: Sell Total Profit
    type: line
    yaxis_id: price
    stroke_width: 2
    color: "#e67e22"
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        Math.round(s.sell * 10000) / 100
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: Solar Forecast
    type: area
    yaxis_id: solar
    stroke_width: 1
    opacity: 0.2
    color: "#f1c40f"
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.solar
      ]);
  - entity: sensor.power_store_battery_soc
    name: Actual SoC History
    type: line
    yaxis_id: soc
    stroke_width: 2
    color: "#e74c3c"
    extend_to: false
    show:
      in_header: false
      legend_value: false
```

## Realized Grid Cost

![Realized Grid Cost](images/dashboards/realized-grid-cost.png)

The chart shows the whole household’s net grid cost in the configured currency.
For example, if imports cost 4 SEK and exports earn 10 SEK, the net cost is
**−6 SEK**. Direct solar exports alone can produce this result even if the
battery sold no energy.

The chart uses two sensors:

- `sensor.battery_optimizer_configuration_realized_cost_today` — signed net grid cost realized so far today; import spend minus export refund.
- `sensor.battery_optimizer_configuration_realized_cost_history` — latest 15-minute slot's signed net cost, with a `slots` attribute carrying today's per-slot records as JSON.

Both depend on the **Grid import sensor** / **Grid export sensor** config options (cumulative kWh counters). Left empty, they auto-detect the linked Emaldo unit's grid counters (any model). Values accrue per 15-minute slot — the first ~30 minutes after a restart only seeds the counter, then recording begins. The Battery dashboard ships with a `history-graph` card using these two entities.

Both sensors also publish a per-slot breakdown of the day's energy:

| Attribute | Meaning |
|---|---|
| `grid_charge_kwh` | Energy that reached the battery from the grid. Measured from the **grid import meter** and attributed to the battery only when the SoC actually rose over the slot — not a sum of planned charge slots. Energy imported in a slot the plan happened to label `idle` is still counted here, which is why this can exceed the planned charge sum. |
| `idle_drain_kwh` | The battery's own standby draw (`idle_power_kw × 0.25` h per slot). A physical loss that no plan can avoid, so it is reported but deliberately **not** costed into the realized cost total — costing it would penalise every plan for an unavoidable loss. |

**Native `history-graph` (no HACS required):**

```yaml
type: history-graph
title: Realized grid cost
hours_to_show: 24
entities:
  - entity: sensor.battery_optimizer_configuration_realized_cost_today
    name: Realized cost today (net)
  - entity: sensor.battery_optimizer_configuration_realized_cost_history
    name: Latest 15-min slot net
```

**ApexCharts — per-slot bars from the `slots` attribute:**

```yaml
type: custom:apexcharts-card
header:
  title: Realized Grid Cost (per 15-min slot)
  show: true
graph_span: 24h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 200px
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: false
series:
  - entity: sensor.battery_optimizer_configuration_realized_cost_history
    type: column
    color: "#3498db"
    data_generator: |
      const slots = JSON.parse(entity.attributes.slots || "[]");
      return slots.map(s => [new Date(s.ts).getTime(), s.net]);
```

Negative bars (refunds, when feed-in exceeds purchase in a slot) plot below zero. Replace the entity IDs with your integration's actual ones if you used a custom config-entry name.

## Battery Savings and Payback

The **Battery Savings** and **Payback** sensors in a native entities card, no HACS card needed. See
[how they are calculated](README.md#battery-savings-and-payback).

```yaml
type: entities
title: Battery payback
entities:
  - entity: sensor.battery_optimizer_configuration_payback
  - entity: sensor.battery_optimizer_configuration_battery_savings
  - type: attribute
    entity: sensor.battery_optimizer_configuration_payback
    attribute: estimated_paid_off
    name: Estimated paid off
```

## Third-Party PV Schedule

![Third-Party PV Schedule](images/dashboards/third-party-pv-schedule.png)

Shows three states per 15-minute slot over 48 hours:
- **Green** (`PV → Battery`): solar production present, PV switch ON — charging battery
- **Orange** (`PV → Grid`): solar production present, PV switch OFF — selling to grid
- **Grey** (`No Solar`): solar ≤ 0.05 kW — night or overcast

```yaml
type: custom:apexcharts-card
header:
  title: Third-Party PV Schedule
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 150px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 1.1
series:
  - entity: sensor.battery_optimizer_schedule_chart
    name: PV → Battery
    type: column
    color: "#2ecc71"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.solar > 0.05 && !s.pv_sell ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: PV → Grid
    type: column
    color: "#f39c12"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.solar > 0.05 && s.pv_sell ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_schedule_chart
    name: No Solar
    type: column
    color: "#bdc3c7"
    opacity: 0.3
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.solar <= 0.05 ? 1 : null
      ]);
```

## Internal Schedule

![Internal Schedule](images/dashboards/internal-schedule.png)

Shows the battery's **internal AI schedule** — what the Emaldo device originally planned *before* the optimizer overrides it. Useful for comparing the optimizer's decisions against the device's own strategy.

```yaml
type: custom:apexcharts-card
header:
  title: Internal Schedule
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 150px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 1.1
series:
  - entity: sensor.battery_optimizer_emaldo_schedule_chart
    name: Charge
    type: column
    color: "#2ecc71"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Charge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_emaldo_schedule_chart
    name: Discharge
    type: column
    color: "#e74c3c"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Discharge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_emaldo_schedule_chart
    name: Idle
    type: column
    color: "#bdc3c7"
    opacity: 0.5
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.state === 'Idle' ? 1 : null
      ]);
```

- **Green** = device AI plans to charge
- **Red** = device AI plans to discharge
- **Gray** = device AI plans idle

**48-hour window.** The chart covers today *and* tomorrow (`graph_span: 48h`), but
only as far as the device's own schedule reaches. Emaldo's backend returns 96 or 192
15-minute slots; when it returns **96**, tomorrow has no data and the second half of
the card stays empty. The sensor never pads a missing day, because a fabricated idle
day would misreport what the device actually planned.

Check the three count attributes to see which case you are in:

| Attribute | Meaning |
| --- | --- |
| `emaldo_slots` | Total slots in the chart (today + tomorrow) |
| `emaldo_slots_today` | Slots received for today (normally 96) |
| `emaldo_slots_tomorrow` | Slots received for tomorrow — `0` means the device sent a one-day plan |

If `emaldo_slots_tomorrow` is `0`, an empty tomorrow is an **upstream** condition
(the Emaldo backend returned only today), not a chart bug.

Compare this chart side-by-side with the "Optimized Schedule" chart to see where the optimizer overrides the internal schedule.

## Schedule Source

![Schedule Source](images/dashboards/schedule-source.png)

Shows which slots are governed by the device's internal AI plan, the optimizer's overrides, and user schedule rules. The first two series read the live device schedule (`sensor.power_store_schedule_chart`): each slot's `source` field is either `internal` (device AI plan, pre-override) or `override` (pushed by the optimizer). The user rule layer reads `sensor.battery_optimizer_user_schedule_chart` (`source: 'user'`) and stacks on top. `yaxis.max` is `2.2` because an optimizer override slot with an active user rule stacks to full height.

- **Gray** = device AI plan slot (source: `internal`)
- **Blue** = optimizer override slot (source: `override`)
- **Orange** = user schedule rule slot (source: `user`, from `battery_optimizer_user_schedule_chart`)

```yaml
type: custom:apexcharts-card
header:
  title: Schedule Source
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 150px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 2.2
series:
  - entity: sensor.power_store_schedule_chart
    name: Internal
    type: column
    color: "#95a5a6"
    opacity: 0.5
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'internal' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: Optimizer
    type: column
    color: "#3498db"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'override' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_user_schedule_chart
    name: User Rule
    type: column
    color: "#f39c12"
    opacity: 1.0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'user' ? 1 : null
      ]);
```

## User Schedule

Shows the slots governed by persistent user schedule rules, read from
`sensor.battery_optimizer_user_schedule_chart`. Each slot's `source`
field is `user` where a rule applies and `optimizer` elsewhere; this
chart draws only the `user` slots, colored by the rule's action. The
sensor spans 48 h (today + tomorrow) so the bars align with the other
schedule charts.

- **Green** = charge rule (e.g. `charge@80`)
- **Red** = discharge rule (e.g. `discharge@40`)
- **Orange** = idle rule

```yaml
type: custom:apexcharts-card
header:
  title: User Schedule
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 150px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 1.1
series:
  - entity: sensor.battery_optimizer_user_schedule_chart
    name: Charge
    type: column
    color: "#2ecc71"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'user' && s.state === 'Charge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_user_schedule_chart
    name: Discharge
    type: column
    color: "#e74c3c"
    opacity: 0.9
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'user' && s.state === 'Discharge' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_user_schedule_chart
    name: Idle
    type: column
    color: "#f39c12"
    opacity: 1.0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'user' && s.state === 'Idle' ? 1 : null
      ]);
```

Compare this chart side-by-side with the "Schedule Source" chart to see
where user rules override the optimizer plan.

## Active Schedule (AI vs Optimizer)

![Active Schedule (AI vs Optimizer)](images/dashboards/active-schedule-ai-vs-optimizer.png)

This chart shows the device’s current schedule. Blank earlier slots do not prove
the battery was idle. Check recorded battery power and state of charge in
[Plan vs Actual](#plan-vs-actual) or Home Assistant History to see what happened.

The schedule combines the internal AI plan with the optimizer’s overrides. Each slot is colored by **mode** (charge/discharge/idle) and shaded by **source**: muted bars are device AI plan slots, vivid bars are optimizer override slots, and an orange top layer marks slots governed by a user schedule rule. `yaxis.max` is `3.2` because an optimizer override slot with an active user rule stacks to full height.

- **Green** = charge
- **Red** = discharge
- **Gray** = idle
- Muted (≈50% opacity) = device AI plan (source: `internal`)
- Vivid (full opacity) = optimizer override (source: `override`)
- Full-height bar = both sources active in the slot; half-height = one source only
- **Orange** = user schedule rule slot (source: `user`, from `sensor.battery_optimizer_user_schedule`)

```yaml
type: custom:apexcharts-card
header:
  title: Active Schedule (AI vs Optimizer)
  show: true
  show_states: false
graph_span: 48h
span:
  start: day
now:
  show: true
  label: Now
  color: red
apex_config:
  chart:
    height: 220px
    stacked: true
  plotOptions:
    bar:
      columnWidth: "100%"
  legend:
    show: true
  yaxis:
    - show: false
      min: 0
      max: 3.2
series:
  - entity: sensor.power_store_schedule_chart
    name: AI Charge
    type: column
    color: "#27ae60"
    opacity: 0.5
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'internal' && s.state === 'Charge' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: AI Discharge
    type: column
    color: "#c0392b"
    opacity: 0.5
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'internal' && s.state === 'Discharge' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: AI Idle
    type: column
    color: "#bdc3c7"
    opacity: 0.4
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'internal' && s.state === 'Idle' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: Optimizer Charge
    type: column
    color: "#2ecc71"
    opacity: 1.0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'override' && s.state === 'Charge' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: Optimizer Discharge
    type: column
    color: "#e74c3c"
    opacity: 1.0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'override' && s.state === 'Discharge' ? 1 : null
      ]);
  - entity: sensor.power_store_schedule_chart
    name: Optimizer Idle
    type: column
    color: "#95a5a6"
    opacity: 1.0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [
        new Date(s.t).getTime(),
        s.source === 'override' && s.state === 'Idle' ? 1 : null
      ]);
  - entity: sensor.battery_optimizer_user_schedule
    name: User Rule
    type: column
    color: "#f39c12"
    opacity: 1.0
    stroke_width: 0
    show:
      in_header: false
      legend_value: false
    data_generator: |
      const schedule = entity.attributes.schedule || [];
      return schedule.map(s => [new Date(s.t).getTime(), s.source === 'user' ? 1 : 0]);
```

## Plan vs Actual

![Plan vs Actual](images/dashboards/plan-vs-actual.png)

Compares what the optimizer decided with what the battery actually did over the last
48 hours. The blue band is the recorded **Current Slot Action** (up = discharge, down =
charge, flat = idle); the green line is battery power, the blue line grid power and the
shaded area SoC. A discharge band where the battery stays at 0 kW usually means the
battery had already reached that slot's discharge target (see the
[FAQ](README.md#a-discharge-slot-is-planned-but-the-battery-does-not-discharge-why)).
The Emaldo sensors are named `power_store_*` here; rename them if your unit has another name.

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Plan vs Actual (48 h)
  show_states: true
  colorize_states: true
graph_span: 48h
update_interval: 5min
now:
  show: true
  label: Now
yaxis:
  - id: kw
    decimals: 1
    apex_config:
      title:
        text: kW
  - id: mask
    min: -1
    max: 1
    show: false
  - id: soc
    opposite: true
    min: 0
    max: 100
    decimals: 0
    apex_config:
      title:
        text: SoC %
series:
  - entity: sensor.battery_optimizer_current_slot_action
    name: Plan (up = discharge, down = charge)
    type: area
    color: "#3949ab"
    opacity: 0.3
    stroke_width: 0
    curve: stepline
    yaxis_id: mask
    transform: "return x === 'discharge' ? 1 : (x === 'charge' ? -1 : 0);"
    show:
      legend_value: false
      in_header: false
  - entity: sensor.power_store_battery_power
    name: Battery (+ discharge)
    type: line
    color: "#43a047"
    stroke_width: 2
    transform: return x / 1000;
    unit: kW
    yaxis_id: kw
    group_by:
      func: avg
      duration: 5min
  - entity: sensor.power_store_grid_power
    name: Grid (+ import)
    type: line
    color: "#1e88e5"
    stroke_width: 1.5
    transform: return x / 1000;
    unit: kW
    yaxis_id: kw
    group_by:
      func: avg
      duration: 5min
  - entity: sensor.power_store_battery_soc
    name: SoC
    type: area
    color: "#2e7d32"
    opacity: 0.12
    stroke_width: 1
    unit: "%"
    yaxis_id: soc
    group_by:
      func: avg
      duration: 5min
apex_config:
  chart:
    height: 320
  legend:
    show: true
  tooltip:
    shared: true
```

## SoC and Emaldo Reserves

![SoC and Emaldo Reserves](images/dashboards/soc-and-emaldo-reserves.png)

Actual SoC for the last 24 hours, the planned SoC for the next 24 hours, and Emaldo's
**AI Smart reserve** and **AI Emergency reserve**. Spikes in the reserve lines mean the
reserves were changed outside the optimizer (see
[Troubleshooting](README.md#ai-smart-reserve-or-emergency-reserve-changes-by-itself)).

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: SoC — Actual, Planned and Emaldo Reserves
  show_states: false
graph_span: 48h
span:
  offset: +24h
update_interval: 5min
now:
  show: true
  label: Now
yaxis:
  - id: soc
    min: 0
    max: 100
    decimals: 0
    apex_config:
      title:
        text: SoC %
series:
  - entity: sensor.power_store_battery_soc
    name: SoC (actual)
    type: line
    color: "#43a047"
    stroke_width: 2
    extend_to: now
    yaxis_id: soc
  - entity: sensor.battery_optimizer_schedule_chart
    name: SoC (plan)
    type: line
    color: "#1e88e5"
    stroke_width: 2
    yaxis_id: soc
    extend_to: false
    show:
      legend_value: false
    data_generator: |
      const s = entity.attributes.schedule || [];
      return s.filter(x => !x.past && x.soc != null)
              .map(x => [new Date(x.t).getTime(), x.soc]);
  - entity: number.power_store_ai_smart_reserve
    name: AI Smart reserve
    type: line
    color: "#fb8c00"
    stroke_width: 1
    stroke_dash: 6
    curve: stepline
    yaxis_id: soc
  - entity: number.power_store_ai_emergency_reserve
    name: AI Emergency reserve
    type: line
    color: "#6d4c41"
    stroke_width: 1
    stroke_dash: 6
    curve: stepline
    yaxis_id: soc
apex_config:
  chart:
    height: 260
  legend:
    show: true
```
