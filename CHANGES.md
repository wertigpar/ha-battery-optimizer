# Changes

## Unreleased

### Fix: the first slot of the day is recorded in the cost history and Battery Savings (#66)

A daily energy counter resets a few seconds after midnight, so the 00:15 capture saw the
counter drop and skipped the slot, as it does for any reset. 00:00-00:15 was therefore
missing from the cost history every day, and its battery saving was never added to
*Battery Savings*. For the first slot of the day the reset is now expected: the counter's
value after the reset is that slot's energy, for the grid counters and the battery counters
alike. A reset in any other slot is still skipped, and so is 23:45-24:00 when a counter has
already reset before the 00:00 capture.

A value above 15 kWh after the drop (60 kW for the whole quarter hour) is not treated as a
midnight reset: that is a lifetime counter glitching, and the slot is skipped as before. The
cap comes from @GeneralTgul's #67, which fixed the same issue.

## v0.3.39

### Fix: the first checkpoint after midnight builds the new day's plan (#64)

After midnight tomorrow's prices are no longer known, so since #47 a price update does not
force a run, and the 00:01 and interval checkpoints run unforced. The unforced check read
the current slot from the last plan without looking at the day it was made for: yesterday's
plan answered with a past slot, and a new plan was only built once the SoC had drifted more
than 10 points or the idle-gap check fired. That could take hours, and a night charge
planned for those hours was missed.

- A plan made on an earlier date now always counts as stale, so the first checkpoint after
  midnight replans.

### Tests run in CI (#63, #65)

The `Validate` workflow now runs the unit tests on every push and pull request, on Python
3.14 with the current Home Assistant. The tests that no longer matched the code were brought
up to date (weekday names in the rule form, the per-entry device identity, the `enabled`
field, and the form serialisation current Home Assistant uses); no integration code changed.

## v0.3.38

### Fixes from merged pull requests (#57, #58, #59, #60, #61, #62)

- **Restored plan indexed by slot of day (#57).** The runtime state saves the plan from
  the slot of the last run, so after a restart `slots[0]` was that slot, while every
  reader (current action, SoC divergence check, SoC guard, cost capture, PV cut) indexes
  by slot of day. Until the first new run they read a slot hours ahead, or nothing late in
  the day. The restore now fills the earlier slots with `action="none"`.
- **In-flight runs stop after unload (#58).** `async_shutdown` removed the listeners, but
  a run already awaiting something carried on and could push a schedule, start a forced
  sell and arm PV transition timers on a coordinator that no longer exists, next to the
  new one after a reload. `run_optimizer` now returns once the coordinator is shut down.
- **Solar surplus counted once in the grid-charge need (#59).** A discharge slot with
  solar surplus has a negative net load; the surplus is already credited through the
  solar-absorbed energy, but the slot was also summed into the discharge demand as a
  negative value, so the plan could buy too little. Such a slot now counts as no demand.
  This changes one-day plans too; the differential test against v0.3.21 applies the same
  fix to the release source.
- **An emptied text option stays empty (#60).** Currency, the load, solar, grid import
  and export sensors, the battery in/out sensors and the grid rewards sensor were offered
  as `default`, so an emptied field was filled in again, or fell back to the value entered
  at install. They are now offered as a suggested value and stored as `""`; the optional
  numbers (price publish hour, low marker, battery investment) are stored as `None` when
  emptied.
- **Changing the currency reloads the entry (#61).** Currency and the money defaults are
  resolved once at setup, so a currency change in the options did nothing until a restart.
- **PV selling planned for each day of a two-day horizon (#62).** The PV sell strategy
  treats noon as slot 48 of the horizon, so with tomorrow's prices known tomorrow never got
  sell slots, and its plan, SoC curve and cost assumed all solar charges the battery. The
  strategy now runs once per day, each day starting from the SoC the previous one ends at.
  Two-day plans change for installs with the PV sell strategy on.

## v0.3.37

The manifest in this release still reported version 0.3.36; the release tag is v0.3.37.

### Fix: a day-1 SoC dip no longer removes the next day's discharge (#50)

With tomorrow's prices known the optimizer plans 192 slots. When the planned SoC dipped
below the floor, the over-commit correction un-committed the cheapest discharge slot of
the *whole horizon*, including slots after the dip. Those cannot raise the SoC at the dip,
so they were removed one by one with no effect until an earlier slot finally came up: a
plan starting the afternoon at a low SoC lost most of its next-day discharge, kept the
night charge that was meant to feed it, and ended the horizon nearly full at a loss.

- The correction now only trims discharge slots at or before the violation.
- With the reporter's battery (15 kWh, 1.1 kW base load, 20 % SoC at 15:00) the plan goes
  from 35 dropped discharge slots, 4 next-day discharge slots and a net of −6.5 to 15
  dropped, 24 next-day slots and +6.6.
- One-day (96-slot) plans are unchanged: they stay pinned to the validated single-horizon
  planner by the release differential test.

### Fix: first-install form shows labels for every field (#40)

The first-install form and the options form show the same fields, but 25 of them had a
label and help text in the options form only: the pre-charge group (including
`precharge_publish_hour`), the cheap-price charge group, `vat_multiplier`,
`solcast_tomorrow_sensor` and `solar_actual_sensor`. On a fresh install they appeared as
raw keys. The labels are now present for the first-install form in all languages, and a
test keeps the two sets in step.

### Merged pull requests (#51, #52, #54, #55)

- **Diagnostic sensors read data and options (#51).** The VAT, transfer fee, sales
  commission, wear cost and solar balance sensors read `entry.options` only, so values
  from the initial setup showed as the locale default until the options had been saved once.
- **PV-sell SoC passes credit only the solar surplus (#52).** An idle slot credited the
  battery with all solar instead of what is left after the house load, and a discharge
  slot with a solar surplus subtracted the idle drain twice.
- **README restructure (#54).** Contents, quick start, FAQ and troubleshooting; the
  dashboard cards moved to `DASHBOARDS.md`.
- **Battery Savings and Payback sensors (#55, #53).** Measured savings per 15-minute slot
  against the cost without the battery, and the share of the battery investment earned back.

## v0.3.36

### Fixes from merged pull requests (#45, #46, #47, #48, #49)

- **Realized cost booked to the slot that just elapsed (#45).** The cost-capture tick at
  :00/:15/:30/:45 indexed, priced and timestamped its delta with the slot that was
  *starting* instead of the one that had just closed (10:15 booked 10:15–10:30 as slot 41
  rather than 10:00–10:15 as slot 40), and the midnight re-seed discarded the 23:45–24:00
  slot. The slot start is now derived in UTC (DST-correct on both transitions), and the
  midnight tick keeps the counter snapshots and merely forgets the dedupe key.
- **Do not await the subentry update/remove callbacks (#46).** `ConfigEntries.async_update_subentry`
  and `async_remove_subentry` are synchronous callbacks returning `bool`; awaiting them
  raised `TypeError` *after* the change had already been applied. The rule-retention sweep
  logged every removal as a failure and kept its removal count at 0, and Pause/Resume
  failed after writing the subentry. Neither is awaited now, and the duplicate optimizer
  run they used to trigger is dropped — the entry update listener already re-runs it.
- **Only force a replan on a price update when it can change the plan (#47).** A price
  source state change unconditionally forced `run_optimizer(force=True)`, bypassing
  `_should_reoptimize`: with an external spot sensor that meant a replan plus cloud push
  every 15 minutes. The forced run is back under the tomorrow-prices condition, and a new
  `_price_data_missing` flag makes the first valid price update after a run that found no
  prices replan at once instead of waiting for the next interval.
- **Weekday selector translations keyed by option value (#48).** The weekday
  `SelectSelector` offers `monday`..`sunday`, but every translation file keyed
  `selector.weekday.options` as `"0"`..`"6"`, so the frontend fell back to the raw value
  and the chips showed `monday`, `tuesday`, … in every language. The keys now match the
  option values.
- **Test stubs repaired (#49).** `render_analysis()` requires a keyword-only `currency`
  argument and the `test_optimizer_soc_guard` coordinator stub lacked fields added since
  it was written; both test files pass again.

## v0.3.35

### Fix: DeviceRegistry compatibility on Home Assistant Core < 2026.8 (#44)

- `_resolve_emaldo_registry_device_id()` in `coordinator.py` called
  `DeviceRegistry.async_get_device_by_identifier()`, which was introduced in Home
  Assistant Core 2026.8. On older supported Core versions (e.g. 2026.7.4), this
  raised `AttributeError` inside `device_info` and prevented all sensors, switches,
  and buttons from initializing.
- Added an `hasattr(dev_reg, "async_get_device_by_identifier")` check with a
  fallback to `dev_reg.async_get_device(identifiers=...)` on HA Core `< 2026.8`.

## v0.3.34

### Stale or missing price data now raises a repair issue (#43)

The Emaldo price feed can decay and serve an old schedule window; previously that only
produced a log line while the optimizer kept planning on whatever it could read. A window
whose start date is not today, or that carries fewer than 96 of today's slots, now raises
**Emaldo price feed looks stale** under Settings → Repairs, and a run that cannot read any
prices raises **No price data available**. Both clear themselves when the feed is healthy
again, and both point at switching Price data source to a Nordpool sensor. Switching to a
sensor source also clears a lingering stale-feed issue, since that is the recommended remedy.

### Fix: transient `unavailable` price-sensor blips no longer trigger false errors (#43)

- **Ignore `unknown` / `unavailable` price-sensor transitions:** `_nordpool_state_change`
  now skips `None`, `"unknown"`, and `"unavailable"` states instead of launching an
  optimizer run on a ~150 ms sensor refresh blip, stopping the 15-minute
  `Cannot optimize: no prices available` log errors.
- **Avoid repair-issue race on recovery:** `no_price_data` is now raised before awaiting
  the run snapshot, so a concurrent recovery run cannot have its `async_delete_issue`
  overwritten after the `await`.

## v0.3.33

### Fix: the optional number fields disappeared from the options form

Fields built as `vol.Optional(key, default=None)` serialise to a form field with
`"default": null`, and the Home Assistant frontend drops such fields entirely
(frontend#26101). Both optional number fields were affected: **Battery Range low
marker (%)** (new in v0.3.32) and **Next-day price publish hour** (since v0.3.26,
where a blank save stores `None` and the field then never rendered again).

An unset value now contributes no default, and a set value is offered as
`suggested_value`, so both fields render empty and still pre-fill when they hold a
value. A blank value is no longer stored in the entry options.

## v0.3.32

### Added

- **PV forecast source — the Emaldo unit's own solar forecast** — **PV forecast
  source** now offers `emaldo`: the planner runs on the per-slot `solar` field
  (watts, AC side) of the Emaldo `schedule_chart` sensor the price path already
  reads, so no forecast integration, third-party account or API quota is needed.
  New pure module `emaldo_solar.py` maps the unit's rolling ISO window onto the
  96 x 15-min local day (timestamps converted through HA's local timezone — not
  string-sliced, or a `+00:00` late-evening slot lands in the wrong day) and
  converts W to kW.  `_get_solcast_forecast` dispatches on the option, so all
  seven planner call sites, the PV-sell cutover, the solar guards and the
  accuracy accounting work on either source unchanged; the whole-day
  `solar_forecast_scale` applies to both.  Whether the field carries data
  depends on the unit model / third-party-PV setting — a Store with third-party
  PV off reports `solar: 0` for every slot — so an entirely zero day logs a
  one-time warning naming the sensor instead of planning on an empty forecast
  silently.  A single estimate has no percentile spread, so
  `_get_solar_confidence_ratio` reports "no confidence data" for this source
  rather than reading Solcast keys such a config never stored (that would have
  been a `KeyError` on the solar-aware grid-charge path).  The two Solcast
  sensor fields become optional in the form when `emaldo` is selected; `solcast`
  stays the default, so existing entries keep behaving as before.
  Tests: `tests/test_emaldo_solar.py` (pure mapping/unknown-data contract),
  `tests/test_emaldo_solar_coord.py` (source dispatch, one-shot warning,
  confidence ratio).  Files: `emaldo_solar.py`, `coordinator.py`,
  `config_flow.py`, `const.py`, `strings.json`, `translations/en.json`.

- **Grid Rewards contracts get their own Battery Range marker and a
  reserve-aware SoC band (#42)** — Guaranteed Grid Rewards (GGR) contracts
  reserve part of the pack and give the Emaldo app's Battery Range slider its
  own scale: a percentage of the capacity left after the reserve, not of the
  whole pack the SoC sensor reports. Since the #38 fix the low marker was sent
  as `soc_min`, which on GGR either raised the real floor by several kWh (with
  `soc_min` set to the real floor) or planned energy the battery would never
  release (with `soc_min` set to the slider value). Three new optional
  settings, all inert when left alone:
  - **Battery Range low marker (%)** — the slider value to push. Empty keeps
    the previous behaviour and sends the planned floor, which is correct for
    Flexible Grid Rewards contracts.
  - **Reserved at bottom (kWh)** — capacity the contract holds back at the
    bottom. When the reserve exceeds Min SoC, the planned floor is raised to
    cover it (max()), so the optimizer never schedules discharge into it.
    Defaults to 0.
  - **Reserved at top (kWh)** — capacity the contract holds back at the top.
    When the reserve lowers the ceiling below Max SoC, the planned ceiling is
    lowered to respect it (min()). Defaults to 0.
  A reserve that only narrows the band is accepted and the effective band is
  shown in the options form; impossible values (a reserve larger than the
  pack, or a band with no room left) are rejected. The band only moves when a
  reserve exceeds the configured Min/Max SoC (it uses max()/min()), so a
  reserve that stays inside the band changes nothing. Flexible Grid Rewards
  installs see no change for normal installs with `1 <= Min SoC <= 99`: with
  0 reserves and an empty marker the pushed schedule is unchanged. Min SoC 0
  now sends marker 1 and Min SoC 100 sends 99 (the marker must stay in 1..99;
  0 would be the idle byte).

  **Caveat — SoC guard on Guaranteed Grid Rewards:** with the SoC guard
  enabled, the guard's high marker is still computed on the whole-pack scale
  while the device reads the Battery Range markers on the usable-capacity
  scale, so on a Guaranteed contract discharge may stop above the planned
  floor. This change does not alter the guard; run GGR with the SoC guard
  disabled until a follow-up converts it.

### Fixed

- **The optimizer switched Third-party PV on for installs that have none** — with
  **PV Sell Strategy** off (the default) every run reached
  `_apply_pv_strategy`, which called `_ensure_pv_switch_matches_plan(True)`
  unconditionally.  That reads the real switch state, and on a unit whose
  third-party PV is off it logged `PV switch mismatch: actual=off, desired=on —
  correcting` and issued `switch.turn_on`.  The switch then belongs to the user,
  and forcing it on changes the Emaldo's own control model — top-off charge
  pulses and the cooling fan — on a system that has no third-party PV to sell.
  The restore is now gated on a new `_pv_switch_owned` marker: a state may only
  be handed back if this integration wrote it, and the marker is dropped once it
  has been handed back.  A cut left in place by an earlier process across a
  restart is deliberately not undone (the flag is process-local); the next
  strategy-enabled run re-asserts its own plan. Test:
  `tests/test_pv_switch_ownership.py`. File: `coordinator.py`.

## v0.3.31

### Fixed

- **Discharge slots could fail to start discharging when the SoC guard is
  off** — with the guard off, the planner's per-slot stop level
  (`max(soc_after, soc_min)`) went out as the slot byte unchanged. That level
  matches neither Battery Range marker, so the Emaldo app showed no option
  selected for the slot and the battery could sit at 0 W with plenty of
  energy, typically right after a re-plan from idle or solar charging.
  Optimizer discharge slots are now sent at the low marker (`soc_min`) and the
  push states that marker explicitly, so slot and marker always agree. A
  discharge slot set by a user schedule rule keeps the level the user asked
  for, and with the guard on nothing changes. The plan, charts and sensors
  still show the planned level. Reported in #38. File: `coordinator.py`.

  Also reported in #38: ha-emaldo re-sent its cached Battery Range markers
  on every write, reverting a marker changed in the app until the integration
  was reloaded. That is fixed on the ha-emaldo side (1.0.0-beta54), not here.

## v0.3.30

### Fixed

- **The add and Configure forms no longer fail with a 500 on Home Assistant
  2026.9** (v0.3.27 - v0.3.29) — the currency field validated its value with
  `vol.Match`. Home Assistant converts every flow schema to JSON for the
  frontend and has no converter for `vol.Match`, so the whole form raised
  `ValueError: unable to serialize schema` instead of rendering. The field is
  now a plain string and the 3-letter check happens when the form is
  submitted: a bad code shows a field error ("Currency must be a 3-letter
  code such as EUR, SEK, NOK or DKK, or empty"), a valid one is stored
  upper-cased, and blank still means "no override". The error is translated
  in en/fi/sv/da/nb. Reported in #37. File: `config_flow.py`.

  The existing schema-serialisation test only runs where Home Assistant is
  installed, which is why it never caught this. A new test walks the schema
  without Home Assistant and rejects any validator Home Assistant cannot
  serialise.

## v0.3.29

### Fixed

- **The v0.3.28 push bookkeeping for #36 was declared but never written** —
  `_last_push_at`, `_last_push_ok_at`, `_push_fail_streak` and
  `_last_push_fail_at` were initialised and never assigned, so
  `_should_reassert_override` answered "no successful push" at every
  unchanged-plan checkpoint (re-pushing every `optimizer_interval` by
  accident), the `stale_push`, `push_failed_recently` and
  `accuracy_divergence` triggers could never fire, and the run snapshot's
  `push_state` always read empty. `_push_schedule` now records every
  outcome: the push time and override count before the call, the accepted
  time and a reset streak on success, the failure time and an incremented
  streak when every attempt failed (with one summary ERROR). The last
  accepted push time is persisted in the runtime-state sidecar so a restart
  does not re-push for "no successful push". The decision itself moved to
  the pure `push_state.py` module, and its thresholds to `const.py`.
  Files: `coordinator.py`, `push_state.py` (new), `runtime_state.py`,
  `const.py`. Tests: `tests/test_push_state.py`, `tests/test_push_retry.py`.

- **Override enforcement is now verified by reading the device back** — the
  checkpoint (up to two hours) was the only cadence at which a lost override
  could be noticed, and `plan_source` cannot serve as the health signal
  because it keeps the last override read-back. Every 5 minutes the
  coordinator now compares the byte it last sent for the current slot with
  the `source` the Emaldo schedule chart reports for that slot. An override
  that the device reports as `internal` is re-pushed at once (rate limited
  to one re-push per 10 minutes, not sooner than 2 minutes after a push, and
  never when the chart carries no usable source). The schedule chart sensor
  gains an `enforcement` attribute (`last_push_at`, `last_push_ok_at`,
  `push_fail_streak`, `confirmed_at`, `lost_at`, `repush_count`,
  `last_reassert_reason`) for dashboards. When a future ha-emaldo
  `apply_bulk_schedule` returns a response, the coordinator asks for it and
  treats `success: false` as a failed attempt. Reported in #36.
  Files: `coordinator.py`, `push_state.py`, `sensor.py`.
  Tests: `tests/test_enforcement_readback.py`.

- **Forced-sell restart recovery runs once at setup** — it ran only from the
  first 5-minute tick, so a sale whose window closed during the restart could
  run up to 5 minutes longer than necessary. The reconcile is now also queued
  from `async_setup_listeners`; before Emaldo is up it answers "unknown" and
  the tick retries as before. Follow-up to #30. File: `coordinator.py`.

- **The optimizer re-plans once a forced sale has stopped** — a plan made
  while the sale was running used a SoC that was still falling, so its
  discharge floor was too high and the battery idled through the evening
  peak (#30, the reporter's third point). A confirmed stop, whether Emaldo
  finished the sale itself or the window-end stop interrupted it, now queues
  a forced run (`reason=sale_ended`) from the settled SoC.
  File: `coordinator.py`.

- **Startup retry now also covers a run that ends without a plan** — the
  v0.3.28 retry only covered a SoC sensor that was unreadable when the timer
  fired. If `run_optimizer` then ended without a plan (no prices yet, a price
  parse error, or the SoC dropping out again), nothing re-armed the retry and
  the battery waited for the next checkpoint. The startup run now re-arms
  with the same 30 → 300 s backoff whenever it ends without a completed run,
  logs a failed run instead of dropping it, and stops after shutdown or once
  another trigger has produced a plan. It gives up after 12 such runs
  (about an hour) with one WARNING, so a misconfigured price source does
  not log an ERROR every five minutes forever. Follow-up to #34.
  File: `coordinator.py`. Tests: `tests/test_startup_retry.py`.

- **Solar-aware grid charging: two-tier Case A floor and a proportional hedge**
  — on a partial-refill day every discharge had to clear the grid-recharge
  floor (cheapest future buy through the round trip plus wear, 0.97 SEK/kWh
  on the #32 day), as if each discharged kWh were bought back from the grid.
  Solar that the idle-only trajectory would *export* refills any headroom an
  earlier discharge created, so up to that much discharge is replaced by PV.
  Grid slots before that overflow now discharge on a tier-1 floor of the
  displaced export price through the round trip plus wear (0.29 on that
  day), capped at the overflow that follows the slot, and tier-1 energy is
  excluded from the grid-charge need so it is never bought back at night.
  The confidence-hedge value gate is now proportional: the hedge is kept for
  exactly the evening kWh whose own benefit beats the cost, most expensive
  slot first, instead of all or nothing on the average price. Both are gated
  on `grid_charge_solar_aware > 0`; the default plan is byte-identical to
  v0.3.21. The decision trace gains `case_a_floor_tier1`,
  `tier1_refill_kwh`, `tier1_discharge_kwh`, `n_tier1_discharge` and
  `hedge_value_kwh`. Third suggestion in #32. File: `optimizer.py`.
  Tests: `tests/test_case_a_floor_tier1.py`.

### Added

- **Cheap-price charging** (opt-in) — before tomorrow's prices are
  published the plan ends at midnight and stored energy has no value past
  it, so the optimizer bought nothing for an unknown tomorrow even at a zero
  price (#31). The speculative pre-charge does not cover this: with
  `precharge_horizon_days = 1` it never fires when the cheap window runs
  past the publish cutoff, and it stops at the safety SoC. Three new
  options under *Cheap-price charging*: enable (off), a price threshold
  (default half of the pre-charge price ceiling), and "only while
  tomorrow's prices are unknown" (on). Every remaining slot of today at or
  below the threshold is charged, cheapest first, into the headroom that
  today's own solar surplus would not fill anyway; slots the plan already
  charges count, slots it discharges are left alone; one log line per run
  explains the decision. The rewrite and SoC re-simulation are shared with
  the pre-charge (`_force_charge_slots`). Texts in en/fi/sv/da/nb.
  Files: `optimizer.py` (`cheap_charge_slots`), `coordinator.py`,
  `config_flow.py`, `const.py`, `strings.json`, translations.
  Tests: `tests/test_cheap_charge.py`.

### Changed

- **Minimum Home Assistant version is now 2025.3.0** in `hacs.json` (was
  2024.1.0). The integration has used config subentries since v0.3.0, and
  those arrived in Home Assistant 2025.3; HACS offered the integration to
  installs that could not load it.
- **The regression suite is part of the repository and runs in CI** — only
  `tests/test_startup_retry.py` was tracked; the other test modules, the
  stub loader in `tests/__init__.py` and `tests/fixtures/` existed only in
  the maintainer's working copy, and the Validate workflow ran HACS and
  hassfest only. A `pytest` job (Python 3.13, `homeassistant` installed)
  now runs on every push and pull request. Files: `.gitignore`,
  `.github/workflows/validate.yml`.
- `v0.3.28`'s changelog entry for #36 described push bookkeeping that the
  release did not contain; the entry above records what v0.3.29 ships.

## v0.3.28

### Fixed

- **A lost schedule push is no longer logged as success and never
  re-asserted** — the push was fire-and-forget: any call that did not raise
  was logged as "applied successfully", and a checkpoint whose plan had not
  changed returned before pushing at all, treating "plan unchanged" as
  "override still live". With the relay dropping the override (the Emaldo
  service returns nothing on failure), the battery could run its own AI
  schedule all day while `plan_source` still read `Override`; in #36 it grid
  charged 2.1 kWh against an all-discharge plan.

  The coordinator now tracks push outcomes (`last push`, `last successful
  push`, failure streak). An unchanged-plan checkpoint re-sends the override
  when there has been no successful push, the last push failed within 10
  minutes, the last successful push is over 30 minutes old, or plan accuracy
  shows a large discharge shortfall (>= 0.35 kWh planned, < 25 % delivered,
  last push >= 15 minutes old). A push that fails on every attempt is logged
  as a failure and retried at the next checkpoint. The run snapshot gains
  `push_state` (`ok_at`, `last_push_at`, `fail_streak`, `reassert_reason`).
  Reported in #36. File: `coordinator.py`.

  Not covered: a push that the device accepts but silently drops cannot be
  detected directly until the Emaldo service returns a result; the time and
  accuracy triggers bound how long it can go unnoticed. Judging stream
  staleness over several samples rather than one is not part of this change.

- **Startup no longer gives up while the battery SoC is unreadable** — after
  a restart with a slow Emaldo start, the startup run retried four times, 30 s
  apart, and then stopped. Nothing else covered the gap (the periodic
  checkpoint is up to `optimizer_interval` away, the midnight checkpoint is
  hours away, and the Nordpool watcher only fires when tomorrow's prices
  *appear*), so the battery could run without a plan for up to two hours.
  The startup run now keeps retrying with a backoff of 30, 60, 120, 240 and
  then 300 s, until a run completes. Reported in #34, fixed in #35 by
  illusionoftalha. File: `coordinator.py`.

## v0.3.27

### Fixed

- **PV sell transitions no longer raise `UnboundLocalError`** — since v0.3.26
  every scheduled slot-boundary transition of the PV sell strategy failed:
  the full-battery cut (#28) assigned `switch_on` inside the scheduled
  callback, which made it local to the whole function, so the read on the last
  line failed on every call, cut or no cut. The Third Party PV switch was then
  only corrected by the 5-minute reconcile, up to 5 minutes late. The callback
  now works on a local copy. Reported in #33. File: `coordinator.py`.

- **Solar-aware grid charging no longer hedges with energy that costs more
  than it can save** — with the p10/p50 confidence hedge on and a pessimistic
  p10 (ratio 0.21 in #32), the overnight charge was sized against a full
  battery, so on a flat-price day with no morning peak it bought ~10 kWh at
  ~0.66 SEK/kWh that forecast PV would have supplied, and the PV was then
  exported at ~0.11.

  The hedge (the energy above what the *median* forecast leaves unfilled) is
  now kept only when its benefit if the pessimistic forecast holds
  (`(avoided evening buy − wear) × round-trip − charge price`) beats its cost
  if the median holds (`charge price − exported-PV price × charge
  efficiency`). Otherwise the charge is sized against the median forecast. With
  the weight at 0.0 or no price information the behaviour is unchanged.
  Reported in #32. File: `optimizer.py`. This addresses the first and second
  of the reporter's three suggestions; making the Case A discharge floor
  marginal (the third) is not part of this change.

### Added

- **One currency, resolved once, used everywhere money is shown or defined** —
  the integration no longer assumes euros and Finland. The currency comes from
  an optional **Currency** override, then Home Assistant's configured
  currency, then the timezone, then EUR. Monetary defaults are tuned per
  market in that market's own currency (EUR / SEK / NOK / DKK: battery wear
  cost, pre-charge price ceiling, forced-sell minimum profit), the VAT
  multiplier follows `hass.config.country`, and the Finnish transfer fee and
  sales commission default to zero elsewhere. Stored values are never
  rescaled. Files: `money.py` (new), `const.py`.
- The config and options forms take their defaults from the resolved locale,
  and the unit sensors and the plan export name the resolved currency (the
  plan export now requires it). Files: `config_flow.py`, `coordinator.py`,
  `sensor.py`, `plan_export.py`.
- **Active Currency diagnostic sensor** — shows the currency in use. With no
  override it reports Home Assistant's currency (or the timezone default); its
  attributes name which input decided it (`source`: `override`,
  `home_assistant`, `timezone` or `default`) and list the raw inputs
  (`user_override`, `home_assistant_currency`, `time_zone`, `country`).
  Names in en/fi/sv/da/nb.
- **Two repair issues** — one when the price sensor's unit contradicts the
  currency in use, one when a money setting still holds the original euro
  default although it does not fit your currency. Texts in en/fi/sv/da/nb.

### Changed

- The money validation caps are widened (wear cost 10, forced-sell minimum
  profit and minimum price 100). The old euro-sized caps (0.5 / 1.0 / 1.0)
  rejected normal SEK and NOK values.
- Every rate in the VAT country table was checked: EU members against the
  Wikipedia EU VAT table (2026-10-22), Norway's 25 % against skatteetaten.no
  (2026). Northern Norway is exempt from VAT on electricity; set the
  multiplier to 1.0 there.

## v0.3.26

### Fixed

- **The settings page could not be saved on an install that left the next-day
  price publish hour empty** — the field is optional by design ("leave empty
  for automatic"), but the options schema validated it with a bare
  `NumberSelector`, whose `probatio.Coerce(float)` rejects `""` and `None`
  with `expected float`. The form therefore failed validation before the
  save path could strip the blank, and the settings page was unusable.
  Reported in #29.

  A blank now validates to `None` and the existing save path removes the key,
  so the stored options carry no override and the publish cutoff is still
  derived automatically from Nord Pool's publish instant, converted to your
  local timezone. The field keeps its
  number widget: the tolerant selector is a `NumberSelector` subclass, so
  `isinstance(schema, selector.Selector)` still holds and the frontend still
  receives a number selector.

  This is a **regression of a fix that was claimed but never shipped**. The
  v0.3.17 notes list "options flow accepts an empty `precharge_publish_hour`"
  as fixing #21, but the change was reverted two and a half hours later on the
  same day — before v0.3.17 was published — because the three-member
  `vol.Any` it used made the schema fail to serialise at all, so the options
  form could not render - a hard failure, not a degraded widget. The
  published v0.3.17 build therefore never contained the fix, and #29 is the
  same failure resurfacing. Files: `config_flow.py`, `optional_value.py`.

- **A restart during a forced-sell window no longer leaves the battery exporting
  to the grid unattended** — the running sale was tracked only in memory, so
  after a restart every stop path treated the `Manual selling` switch as not
  ours and no `turn_off` was ever sent. The sale then ran until Emaldo's own
  staged target happened to run out — measured in #30 as eight minutes past
  the window, with SoC 61 → 41 % in the reported case. With a larger target
  the sale would have run for however long Emaldo took to fill it, however
  far past the window.

  The running sale is now recorded in its own restart marker, written wherever
  the sale is **observed running** — at the start read-back, and again at the
  later point where the switch is first seen on, so a running sale has a
  marker for as long as the disk accepts the write. A start Emaldo refuses
  does not raise, so a marker written earlier
  would exist for a sale that never ran and would consume the window as if it
  had been served, with nothing exported. The marker carries the window
  identity, because `_manual_selling_served` is what stops a second sale
  opening for the same window, and the normal completion path cannot restore
  it after a restart — it returns early when the sale is not active, which is
  exactly the state a restart leaves. Its timestamps are absolute, so a marker
  written before midnight is still understood after it; a day-scoped rule would
  discard the marker and leave the switch on.

  On recovery the switch state decides: off means no sale is running any more —
  whether it finished on its own or our stop took effect late — so the sale's
  own window is recorded as served and is not sold twice; on means a sale is
  running that was lost track of — it is re-adopted with the window it was
  started for restored, so the window it is selling keeps its "already served"
  protection, and stopped at once if its own window has already closed.
  Whether an adopted sale is stopped later is then up to the live rule, which
  decides from the current plan's window. A marker that cannot be read or
  parsed is never treated as "nothing to restore": the recovery changes
  nothing and tries again on the next tick.

  The marker deliberately outlives the in-memory flag, and is cleared only when
  the sale is confirmed stopped — confirmed by reading the switch back, not by
  the `turn_off` call returning, because Emaldo's switch never raises when the
  device ignores the command. A stop that did not take effect leaves the
  marker behind, so a later restart still knows a sale is live; the recovery
  re-adopts the sale on the next tick, and the stop is issued again — by the
  live rule at the end of the current plan's window, or at once by the
  recovery when the sale's own window has already closed. A marker that cannot
  be deleted is quarantined in place, overwritten with a payload meaning
  "nothing to restore", so it is not re-decided on every boot.

  The sell-back-to-grid prerequisite keeps its own separate recovery. In the
  **restart** recovery it stays on while a sale may be running — pulling it out
  would make Emaldo refuse or abort the sale — while the in-session restore
  withdraws it as soon as the stop is issued, even when the device ignored the
  stop. That direction is safe: a sale aborted early exports less, not more.
  Files: `coordinator.py`, `marker_io.py`,
  `sale_state.py` — `marker_io.py` is the shared restart-marker file I/O (an
  atomic write, and a read that tells "no file" from "file that cannot be
  read") and `sale_state.py` is the marker's payload and the recovery
  decision; both are pure modules, and `coordinator.py` is the wiring that
  uses them. Regression tests: `tests/test_forced_sell_restart.py`,
  `tests/test_sale_state.py`, `tests/test_marker_io.py`. Nothing else changes:
  the plan-time gate, the profit economics and what a sale actually does are
  untouched — the actuator only gained the marker bookkeeping and the restart
  recovery around them.

## v0.3.25

### Fixed

- **The estimated-SoC forecast no longer steps at midnight** — the speculative
  grid pre-charge re-simulated only today's 96 slots, but the second day had
  already been split off by `_split_result_by_day`, so the published two-day
  forecast joined a post-pre-charge day 1 to a pre-pre-charge day 2. On a night
  when the pre-charge fired this drew a vertical cliff at 00:00 — measured at
  35.7 points on the reporting install, and growing between two consecutive
  runs as the hedge topped the battery up further, which shows it tracks the
  hedge rather than the clock — with both boundary slots marked idle and no
  physical cause. The second half of the chart also began at a midnight SoC the
  plan was never going to reach. The pre-charge now simulates the whole horizon
  and writes the trajectory back into both split days, so the forecast is one
  continuous curve and tomorrow's half starts from the SoC midnight will
  actually have. Reachability: the pre-charge is opt-in, and the seam needs it
  firing alongside a planned second day — in practice the day+2 hedge
  (`precharge_horizon_days` 2, tomorrow's prices known, and tomorrow's
  projected end SoC below the safety target). With the shipped default of 1
  the pre-charge only fires while tomorrow is unknown, and a today-only plan
  has no second half, so the seam could not appear. No scheduled action
  changes: charge slots carry a SoC target byte, not an energy quantity, so
  the battery does exactly what it was told either way. What this corrects is
  the published forecast — and, from the next run on, the end-of-tomorrow
  SoC signal the day+2 hedge reads from tomorrow's forecast. Regression tests:
  `tests/test_day_boundary_continuity.py`.

## v0.3.24

### Fixed

- **Forced sell is valued by what it actually costs** — the gate priced a
  sale against the cheapest buy price left in the day, so it ignored any
  pricier load period between the sale and that buy. On issue #23 a
  15:45 sale at 1.45 SEK/kWh was followed by a 17:00-21:00 buy at
  2.4-2.7 SEK/kWh: predicted +0.57, measured about -3. The planner now
  only nominates candidates, and the sale is kept only if re-planning the
  day from the state of charge the sale leaves behind lowers total system
  cost. The gate also books the sale's own wear, so a marginal sale that
  merely breaks even on energy is refused on wear grounds.
  Consequence, expected and not a regression: forced sell fires far
  less often, and on some days not at all.

- **The staged forced-sell target can no longer overshoot the SoC floor** —
  the raw planned figure was sent to `number.set_value` and Emaldo rounds
  it with `int(round(...))`, so a 1.55 kWh plan became 2 kWh. Measured in
  #23: the battery sold down to 13 percent against a 15 percent floor and
  the next run bought about 1 kWh back at 2.43 SEK/kWh. The staged target
  is now floored, and a remainder below one whole kWh is refused rather
  than rounded up, so the window is simply not opened.

- **`grid_charge_kwh` counts measured grid energy, not planned charge
  slots** — the breakdown accumulated by planned slot action, so grid
  energy that reached the battery in a slot the plan labelled `idle` was
  counted nowhere and the reported total was always exactly the planned
  charge sum. Measured in #26: 4.02 kWh reported against a SoC rise
  implying about 9.2 kWh.

- **The over-commit floor guard now funds standby drain instead of
  deleting peak discharge** — over a long planning horizon the battery's
  own standby drain accumulated against the SoC floor and the guard
  answered by shedding the expensive evening-peak discharge from the
  plan, which is the load the guard exists to protect. It now funds the
  drain with a top-up charge at the cheapest available slot, which is
  strictly monotone: trimming remains available when funding cannot win.
  Floor guarantee preserved — baseline and fix both show zero floor and
  zero over-sell violations over 400-plan and 2000-plan sweeps at 96 and
  192 slots. Files: `optimizer.py`. Regression tests:
  `tests/test_overcommit_guard_horizon.py`.

- **The round-trip gate prices wear at its full cost, not scaled by the
  round-trip factor** — the battery-tier gate used
  `(sell - wear) * round_trip_factor - c_ref`, which multiplied wear by
  `round_trip_factor` (0.9025) and under-penalised it by about 19%, nominating
  cycles that lose money on wear. The exact condition for a charge-then-
  discharge cycle to pay is `sell * round_trip_factor > buy + wear`, so the
  comparison is now `sell * round_trip_factor - wear - c_ref`. Differential
  against the scaled-wear form over 1500 plans: net better by 144 SEK at 96 and
  by 199 (mirror) / 336 (random) SEK at 192, with zero SoC-envelope and zero
  over-sell violations, and the exact form never adds a sale the old form
  lacked — it only refuses, which is the safe direction.

### Added

- **Third-party PV can be cut while the battery is full** — two new opt-in
  options, `enable_pv_cut_when_full` (off by default) and `pv_cut_resume_soc`
  (default 97). On a sunny afternoon the Emaldo Power Core AI retries a short
  charge roughly every two minutes to top itself up at 99-100 % SoC; the BMS
  aborts each attempt after 1-3 s and the cooling fan starts every time, which
  Emaldo support has confirmed as expected behaviour with no product setting
  for it — 56-156 fan starts per sunny day on the reporting system. While the
  battery is full the surplus is exported regardless of the switch, so holding
  Third Party PV off there cannot deprive the house of energy. The decision is
  made in `_desired_pv_state_now()`, which the 5-minute reconcile and the
  immediate apply both consult, so nothing has to fight the component for the
  switch; the cut is latched until SoC drops below the resume threshold, and PV
  is restored on restart, on a cloudy day, when the current slot needs PV for a
  charge, and when the feature is switched off. Issue #28, field-validated on
  0.3.24: PV held off for 3 h 50 min from 100 % SoC with zero charge attempts
  on the battery meter (against 56-156 per sunny day before), 8.8 kWh exported,
  and the switch restored one run after SoC reached 97 %. The test also answers
  the question left open in #28 — the battery carried the house load while PV
  was off at 100 %, dropping from 100 % to 97 % over the window — so the SoC
  threshold alone is a sufficient resume condition.

- **Standby drain is measured, reported, and funded when it threatens the SoC
  floor** — the battery's own idle draw (`idle_power_kw x 0.25` per slot) is now
  carried through the SoC trajectory and the over-commit guard answers it by
  funding a top-up charge at the cheapest available slot instead of deleting the
  evening-peak discharge. It is reported per slot as `idle_drain_kwh` on the
  realized-cost sensors. It is a physical standby loss no decision can remove, so
  it is deliberately not costed into the realized cost total: costing it would
  penalise every plan for a loss that is unavoidable in the autonomous loop.

- **Forced sell is reported on its own, separate from the autonomous
  optimization cost** — `sell_profit`, `sell_target_kwh` and the sell revenue
  are tracked as a discretionary, user-initiated action and are not folded into
  `realized_cost_today`, so the autonomous plan's cost stays comparable day to
  day without a forced-sale overlay. The gate that decides whether a window fires
  is now the same number the sensor publishes, so the reported profit cannot
  disagree in sign with the decision that produced it.

- **Plan accuracy is a differential metric, so its `unknown` state means
  "not enough data yet", not a fault** — it compares planned charge, discharge
  and solar kWh for the slots elapsed since the previous optimizer run against
  the actual Emaldo sensor delta over the same window. It is therefore only
  available once a run has completed and a later run has elapsed slots to
  compare, and it reads `unknown` between runs or when the current slot has not
  advanced past the last run. It is not computed on the first run and is not a
  sign of a problem when it is empty.

## v0.3.23

### Fixed

- **Forced sell now fires on its own schedule** — `manual_sell_schedule` could
  be planned correctly and still export nothing. `_manage_manual_selling()` ran
  only at the tail of a full optimizer run, so with `optimizer_interval` at
  120 min a 45-minute sell window opened and closed between runs. Reported in
  #23: four windows over four days produced zero export, and only one of them
  contained a run. Evaluation now also runs on a dedicated 5-minute tick.

- **Sell back to grid is enabled for the window, then restored** — Emaldo
  refuses `Manual selling` while its sell-back switch is off, so a correctly
  planned window still exported nothing. Measured in #23: with the switch off,
  `Manual selling` read back off for 3 minutes, the battery sat flat at ~1.4 kW
  covering the house and nothing was exported; with the switch on it converged
  in 6 s, the battery went 8.2 → 9.0 kW and the grid −7.4 kW. Forced sell now
  enables the switch when the window opens, remembers that *it* was the one that
  flipped it, and turns it off again when the window closes.

  The entity id comes from `_resolve_emaldo_entity("sell_back_to_grid",
  domain="switch")`, falling back to `switch.power_store_sell_back_to_grid`. A
  switch that was already on is never turned off — only the component's own
  flip is undone — so users who keep Sell back to grid permanently on are
  unaffected.

  Grid-code compliance, anti-islanding and contractual export caps are enforced
  by the Emaldo device itself at the HV layer, below this integration, so this
  switch is a user preference rather than a regulatory interlock.

- **An unclean restart could strand the switch on** — `async_shutdown` cannot
  await, so nothing runs after a power loss. The window-open path now writes a
  marker to `battery_optimizer_sell_back_to_grid_<entry id>.json` in the HA
  config directory (scoped per config entry, since the switch belongs to one
  entry's Emaldo device), and the restore is driven from the next
  `run_optimizer()` and from every forced-sell tick until it settles. A failed
  restore keeps the marker and is retried; the marker is cleared only after
  `switch.turn_off` succeeds — and also when the enable it was written for
  never happened, so a failed enable cannot make the next boot turn off a
  switch this component never turned on.

- **The forced-sell actuator was not safe to call from two places** — the new
  tick and the optimizer-run tail both reach `_manage_manual_selling()`, which
  set `_manual_selling_active` before two awaits. A tick firing at the slot
  boundary could turn the switch off between `number.set_value` and
  `switch.turn_on`, leaving it ON with the flag False — a state no later stop
  could recover from. The start/stop sequence is now serialised behind an
  `asyncio.Lock` (`_manage_manual_selling_locked` /
  `_stop_manual_selling_locked`, neither reentrant, so internal stops call the
  locked variant) and the flag is set only after `turn_on` succeeds. Further
  tick defects came out of the same review: the tick refuses to start a sale from
  a plan older than `optimizer_interval + 15` minutes instead of reinterpreting
  an old plan's `sell_slots` against today's clock — anchored on the last
  optimizer *attempt*, since `_last_run` only advances when a run produces a new
  plan and is therefore stale by design while the plan is being followed; that
  gate applies to starting a sale only, never to stopping one, so a running sale
  cannot outlive its window; a plan that turns PV-only mid-window now stops
  instead of leaving the switch on and re-entering the no-op every 5 minutes;
  the tick is gated on `forced_sell_enabled` so installs without the feature
  allocate neither a coroutine nor a task; the gate reads the config entry live
  rather than an `__init__` snapshot, so enabling the feature from the options UI
  takes effect without restarting Home Assistant; and the in-session restore is
  bounded by the same 30 s timeout as the restart path, with at most one tick
  task in flight so a slow restore cannot queue another every 5 minutes.

- **Forced-sell per-slot sizing is now derived from the configured inverter
  power** — the charge step and the sell ceiling were both pinned to a literal
  2.5 kWh per 15-minute slot, and the `max_charge_kw` / `max_discharge_kw`
  fields carried 2.5 in a *kW* position, so the configured power was ignored.
  Both now read the declared `DEFAULT_MAX_CHARGE_KW` /
  `DEFAULT_MAX_DISCHARGE_KW` (10.0 kW) and multiply by the slot duration, which
  lands on exactly 2.5 kWh per slot — so **nothing changes at the declared
  default**, and a user who configured another power now gets sizing that
  follows their number instead of a frozen 2.5. Files: `optimizer.py`,
  `coordinator.py`. Regression tests: `tests/test_forced_sell.py`.

  Assumption: Emaldo's grid power limit is *not* set, so the inverter really
  does run at the full configured power for the whole slot. If a grid power
  limit is ever configured in Emaldo, the achievable per-slot energy is lower
  than these figures and the sizing will need to be clamped to it.

### Changed

- **Forced sell is evaluated on a 5-minute tick, not only after an optimizer
  run.** This is a behaviour change: forced sell can now act when no optimizer
  run happened. The flip side is that a sell window shorter than 5 minutes could
  still be missed. Real windows are 3–8 slots (45–120 min), so this is
  theoretical, but the tick resolution is now the floor.
- `switch.power_store_sell_back_to_grid` is now written by the component during
  a forced-sell window, and by the restart-recovery pass — which by design runs
  outside any window, since that is the case where the plan is gone. Either way
  only a flip the component made itself is ever undone.
- Restart recovery is driven by the tick as well as the startup run, so an
  unclean restart is normally picked up within one tick (5 minutes). The one
  exception is a restart during a live sell window: turning the switch off then
  would withdraw the prerequisite the running sale depends on, so recovery is
  deliberately deferred until the window closes — up to ~120 minutes with the
  default `optimizer_interval`.

## v0.3.22

### Added

- **Solar-aware overnight grid charging (opt-in, off by default)** — the Case B
  round-trip pass sized its charge as the full headroom to `soc_max`
  (`soc_max - current SoC`) and ignored `available_soc`, the solar-only projected
  state of charge. On a day whose solar fills the battery anyway, the charged
  energy simply displaced solar that was then exported, so the system bought at
  the full import price and sold at the export price. Reported in #26 as roughly
  4-5 SEK on one night, with about 1 kWh of the charge useful (it carried the
  battery over an expensive morning peak) and about 8 kWh wasted.

  The new `grid_charge_solar_aware` option (0.0-1.0, default **0.0**) blends the
  legacy size toward a ceiling derived from what solar will *not* fill. The
  ceiling uses a pessimistic state of charge scaled by the forecast's own
  p10/p50 energy ratio, so a day where the forecast disagrees with itself keeps
  a large ceiling and still charges, while a confident clear day charges almost
  nothing. **At the 0.0 default the optimizer output is unchanged.**

  Both the ratio and the computed ceiling are exposed in the plan trace as
  `solar_confidence_ratio` and `grid_charge_needed_solar_ceiling` — but only when
  the option is enabled. At the 0.0 default `grid_charge_needed_solar_ceiling`
  is `null`, because there the ceiling has no solar term at all and publishing
  the plain legacy headroom under that name would misdescribe it. Files:
  `optimizer.py`, `coordinator.py`, `const.py`, `config_flow.py`, translations.
  Regression tests: `tests/test_grid_charge_solar_aware.py`.

### Fixed

- **A today-only plan used tomorrow's forecast confidence** — the `else` branch
  taken when tomorrow's prices are unavailable plans today alone and feeds it
  today's solar series, but it passed `min(today, tomorrow)` confidence. An
  overcast *tomorrow* therefore inflated *today's* overnight charge — the waste
  this feature exists to stop. The branch now uses today's ratio; the minimum
  across both days stays on the two-day continuous plan, whose `available_soc`
  genuinely spans both.
- **Unknown forecast confidence fell back to "fully confident"** — a Solcast
  payload carrying `pv_estimate` but no `pv_estimate10` reported a p10/p50 ratio
  of 1.0, which shrank the overnight charge to zero and left the battery empty
  into the morning peak. `compute_solar_confidence_ratio()` now returns `None`
  when no slot reports `pv_estimate10` (a partial payload is answered from the
  slots that do, comparing like with like), and `_case_b_grid_charge()` treats
  `None` as *legacy sizing* rather than as full confidence.
- **The p10/p50 discount was applied on top of an already-pessimistic forecast**
  — `available_soc` is built from the series selected by `solar_forecast_mode`,
  which defaults to P10. Multiplying that by the dispersion ratio again
  double-discounted, forecasting a percentile Solcast never issues. The ratio
  is now applied only in P50 mode, where it is the single correct correction;
  in P10 mode the pessimism is already inside `available_soc`.
- **`grid_charge_needed_solar_ceiling` was published without a solar term** —
  see the note above; the key is now `null` unless the option is enabled.
- **A `None` blend weight aborted the coordinator update** — `float(None)` raised
  `TypeError` where `math.isfinite()` already guarded `NaN`/`inf` for the same
  corrupted-config case, which would have stopped battery control entirely. It
  now falls back to legacy sizing.
- **The forecast payload was parsed on every refresh with the feature off** —
  ~288 dicts read for a value nothing consumed. The ratio readers now return
  early when the option is disabled.
- Docstring inaccuracy: the confidence-ratio helper claimed to leave "all five"
  `_get_solcast_forecast` call sites untouched; there are six.
- The config-flow description claimed `1.0` sizes the charge against a
  pessimistic (p10) forecast. It does not select p10 — it applies a p10/p50
  dispersion discount on top of the configured mode. Reworded in `strings.json`
  and all five translations.

## v0.3.21

### Fixed

- **Today/tomorrow totals were not split per day** — `_split_result_by_day()`
  halved the 192-slot continuous result but constructed `tomorrow` with a bare
  `OptimizationResult()`, so every accumulating scalar defaulted to `0.0` while
  `today` kept the *full* two-day value. The tomorrow cost/savings sensors
  therefore reported a 0 € cost against a full baseline, and the day's
  percentages were wrong in both directions. `optimize()` now captures a
  day-boundary snapshot (`OptimizationResult.day1_totals`) when the horizon
  crosses slot 96; day 1 is read from the snapshot and day 2 is
  `continuous - day1`, so `day1 + day2 == continuous` for all 42
  accumulating scalars. The snapshot is extended for the Emaldo and
  forced-sell totals, which are accumulated after the main loop; a run that
  never crosses the boundary (single-day, or an Emaldo plan that stopped
  early) attributes the whole value to day 1 rather than dropping it.
  Regression tests: `tests/test_two_day_horizon.py` (12 cases, including a
  real forced-sell window straddling the boundary).

- **Runtime transfer-fee default disagreed with the config-flow default** —
  `coordinator.py` and the `BatteryConfig` dataclass each hardcoded
  `0.0572` while `const.py` and the config flow used `0.0776`. Any entry
  lacking an explicit `transfer_fee_buy` key, and any direct `BatteryConfig`
  construction, priced imports 24% below the configured value, skewing every
  cost, savings and plan-cost sensor. No migration exists for the key, so the
  two paths could diverge indefinitely. Both sites now use
  `DEFAULT_TRANSFER_FEE_BUY` / `DEFAULT_VAT_MULTIPLIER`; `const.py` is the
  single source of truth. The value is confirmed VAT-inclusive, and the
  constant's comment now says so.

## v0.3.20

### Added

- **Mode-count attributes on `Emaldo Schedule Chart`** — the chart now reports
  `emaldo_slots` (total in the card), `emaldo_slots_today` and
  `emaldo_slots_tomorrow` alongside the `schedule` list. Emaldo's backend
  returns either 96 or 192 fifteen-minute slots, so these make an upstream
  one-day payload distinguishable from a sensor fault without opening the
  log: a card whose second half is empty is an **upstream** condition when
  `emaldo_slots_tomorrow` is `0`. Files: `sensor.py`, `README.md`.

### Fixed

- **Internal Schedule chart could never render tomorrow** — the 192-slot
  allowance documented on `EmaldoScheduleChartSensor` was dead code.
  `_split_result_by_day()` truncates `emaldo_modes` to 96 per day when it
  halves the continuous result, and the sensor read the modes from
  `last_result` only, so `min(len(modes), 192)` was capped at 96 upstream of
  the check. The day-1 branch already reached into
  `last_result_tomorrow` for price and solar, so the second day rendered
  with real prices but no plan — an empty trailing half of the 48 h card. The
  sensor now builds its mode window from `last_result` plus
  `last_result_tomorrow` and reaches 192 slots as documented. A one-day
  upstream payload is emitted as-is and **never padded**: fabricating 96 idle
  slots would make the card look complete while misreporting what Emaldo
  actually planned. `native_value` keeps its today-only summary contract, so
  no existing dashboard changes. Regression tests:
  `tests/test_emaldo_schedule_chart.py`. Files: `sensor.py`, `README.md`,
  `manifest.json`.

## v0.3.19

### Added

- **Per-slot cost, grid-energy and cycled-kWh fields on `SlotPlan`** — every
  slot now carries the actual grid import/export it produced and the full fee
  decomposition it cost, so cost-history and chart sensors can report per-slot
  realized cost without re-deriving it: `grid_import_kwh`, `grid_export_kwh`,
  `import_energy_cost`, `import_transfer_cost`, `import_tax_cost`,
  `import_commission_cost`, `export_energy_revenue`, `export_commission_cost`,
  `baseline_cost` (buy-only cost for the same slot) and `cycled_kwh` (battery
  energy cycled that slot). Import cost = spot × VAT + transfer + commission
  per imported kWh; export revenue = spot − commission per exported kWh; the
  decomposition sums to the slot's net cost against the baseline. Populated
  in `optimizer.py` from the per-slot buy/sell price decompositions already
  in scope at the append. Files: `optimizer.py`.

### Fixed

- **Push schedule through a stale Emaldo stream with bounded retry
  (issue #24)** — the v0.3.17 storm amplifier guard skipped the whole push
  whenever `sensor.power_store_realtime_connection` was sampled `stale`,
  but the 21204 reconnect storm flaps the stream `stale`↔`connected` every
  ~90 s while the optimizer samples it only once per cycle (120 min). The
  rolling override therefore never landed in a connected window and the
  battery idled on its internal AI all night (reported: overnight
  discharge skipped, energy bought at the morning peak instead of cheap
  night hours). The hard skip is replaced by a bounded push-through:
  when the stream is stale the coordinator now pushes anyway and retries
  up to `stale_push_retry_count` times (default 3, configurable 0–5 in
  the options flow) with a 30 s backoff between attempts, so the push
  lands in one of the connected windows. A non-stale stream keeps the
  single-attempt, unchanged behavior. The churn the old guard protected
  against is gated upstream by ha-emaldo beta37+ storm-state holder, and a
  failed push here is a log line only (no teardown/rebuild exists in this
  repo). Files: `coordinator.py`, `config_flow.py`, `const.py`.

- **Two-day optimization horizon (tomorrow's plan was always empty)** —
  `optimize()` took a fixed 96-slot window, so even when tomorrow's prices
  were fetched and valid the optimizer truncated the combined
  today+tomorrow array to 96 slots and tomorrow's 96 slots came back all
  `none` (verified locally against live HA: 192 prices in ⇒ 96 slots out,
  indices 0..95, `res.slots[96:192]` all zero). The horizon is now an
  explicit keyword-only `total_slots: int = SLOTS_PER_DAY` argument; the
  coordinator passes the combined length
  (`total_slots=len(buy_prices) + len(buy_tom)`), and the optimization runs
  as one continuous window with a single carried SoC trajectory across
  midnight (no reset at slot 96). Default 96 preserves prior behavior
  byte-for-byte; omitting the kwarg never infers a length from the input
  arrays. Files: `optimizer.py`, `coordinator.py`.

## v0.3.18

### Fixed

- **Defer PV switch state sync when the switch state is unknown** — when
  `_ensure_pv_switch_matches_plan` cannot read the Emaldo third-party PV
  switch state (entity missing, `unavailable`, or `unknown`), it now
  defers: debug log only, no `PV switch mismatch` warning, no correction
  write, and the cached PV switch state is left unchanged. Forcing a
  correction without an actual state risked writing to the wrong entity
  volume. Behavior when the state is known is unchanged. Files:
  `coordinator.py`.

- **Forced sell: sell Case-A discharge-slot remainder (issue #23)** — a
  peak slot the main plan already greedily discharges for house-load
  cover (buy price above wear, solar below load) was skipped entirely by
  the forced-sell guard, so a sell window whose only profitable slots were
  discharge slots never opened (reported: 10 kWh battery, SE3 inverter,
  18:30-19:00 peak, 0.5 kW base load ⇒ 0.125 kWh/slot house cover). The
  guard now sells only the per-slot headroom the plan does not use:
  `cap = 2.5 kWh − min(load − solar, max_discharge_kw) × 15 min`, and the
  window stays open. Solar-surplus discharge slots (net load ≤ 0, battery
  absorbing solar) and full-rate drains (cap < 0.05 kWh, re-buy at the
  spike price would be a loss) keep the legacy skip/terminate behavior.
  Files: `optimizer.py`.

## v0.3.17

### Fixed

- **Skip schedule push while Emaldo realtime stream is stale.**
  During a 21204 reconnect storm the linked Emaldo stream sits `stale`
  (`sensor.power_store_realtime_connection` state), and every
  `apply_bulk_schedule` push over the wedged shared stream triggered
  coordinator teardown/rebuild churn that amplified the storm
  (deduplicated evidence: ~1418 stream reconnects, ~1421 `session_expired_21204`
  rearm, ~29 stall resets in one 90-min storm). The coordinator now resolves
  the Emaldo realtime-status sensor and skips the push while it reports
  `stale` (log once per push cycle, schedule kept for the next non-stale
  cycle). Sensor missing/unavailable ⇒ push proceeds unchanged. Default
  behavior unchanged. Files: `coordinator.py`.

- **`sensor.*_realized_cost_history` `slots` attribute size** — the
  compacted per-slot JSON could exceed Home Assistant's 16384-byte
  per-attribute recorder cap on a full day (96 slots ≈ 16.6 kB), which
  made the recorder drop the entire attribute (and its cost history) from
  long-term statistics. `compact_records` now keeps only the 7 chart keys
  (`ts`, `slot`, `buy`, `sell`, `import_kwh`, `export_kwh`, `net`) and the
  attribute is serialized with tight separators — a full day now fits in
  ≈ 11.6 kB, comfortably under the cap. The ApexCharts per-slot card
  (`s.ts` / `s.net`) is unaffected. Files: `cost_history.py`, `sensor.py`.
  **Fixes [#22](https://github.com/wertigpar/ha-battery-optimizer/issues/22).**

- **Optimizer discharge floor applies round-trip + wear economics when
  today's solar forecast cannot refill the battery** — the floor now
  prevents unprofitable grid-funded cycles even when the solar regime is
  inactive (previously skipped in that case). Files: `optimizer.py`.

- **Options flow accepts an empty `precharge_publish_hour`** (falls back to
  automatic timezone-derived cutoff) instead of failing with "expected
  float". **Fixes [#21](https://github.com/wertigpar/ha-battery-optimizer/issues/21).**
  *Never actually shipped: the change was reverted the same day, before
  v0.3.17 was published, so the published build kept the failing behaviour.
  Properly fixed in v0.3.26 — see #29.*

## v0.3.16

### Added

- **Forced sell (manual sell arbitrage)** — opt-in price-peak
  arbitrage. `forced_sell_enabled` + `forced_sell_max_kwh_pd` must both be
  set; default off ⇒ byte-identical plan. The **battery** tier discharges
  stored energy at peak spot via the emaldo `manual_selling` switch +
  `manual_selling_target` number (wear + round-trip apply, gate
  `(sell − wear) × η_rt − c_ref ≥ min_profit`). Intraday
  only (cheaper recharge slot must exist in remaining day); `soc_min` +
  1.0 kWh floor reserve; Case-A discharge slots never double-marked.
  Solar surplus export is NOT part of forced sell — owned exclusively by
  the 3rd-party PV strategy. Files: `optimizer.py`, `models.py`,
  `coordinator.py`, `config_flow.py`, `const.py`.
- **New `sensor.*_manual_sell_chart` diagnostic** — per-slot sell window
  (slot, time, source battery (single; pv never emitted), kWh, sell/buy
  price, profit estimate), `sell_target_kwh`, `sell_revenue`,
  `sell_profit`, and `sources` split (pv side always 0).
  Files: `sensor.py`, `strings.json`, translations.
- **Forced-sell pre-window grid charge** — new `_plan_forced_sell_charge`
  planner: when a forced-sell window exists later in the day and
  `sell_target_kwh` exceeds the battery's current usable energy, the
  optimizer now plans an arbitrage grid-charge from the current SoC toward
  `soc_max` in cheaper pre-window slots to fund the battery-tier discharge
  (round-trip funded like Case B). No profitable cheap slots available → no
  charge, sell only what the battery holds. Default-off with the rest of
  forced sell; byte-identical when forced sell is disabled. Files:
  `optimizer.py`. Guard: `tests/test_forced_sell.py` (charge-success,
  insufficient-cheap-slots, current-SoC landing cases).

### Changed

- **PV Sell Strategy override options removed** — the below-full / surplus
  `pv_sell` override options and their `_plan_pv_sell_override` planner were
  dropped; PV-sell behavior is now the single default strategy path
  (stored-value gate vs cheapest post-cutover sell, floor recovery,
  iterated-T, starvation guard unchanged). Removal of
  `_plan_pv_sell_override` is a behavior change for any config that set the
  override options. Files: `const.py`, `config_flow.py`, `optimizer.py`,
  `strings.json`, `translations/*.json`.
- **Forced-sell PV tier removed (battery-only manual selling)** — the internal
  surplus-solar "pv" tier of `_plan_forced_sell_slots` was deleted; the
  planner no longer takes `net_loads`/`pv_slots` and sells battery energy
  only. All solar surplus export belongs exclusively to the 3rd-party PV
  strategy; the two feature sets now share zero state.
  `sensor.*_manual_sell_chart` slot sources are always `battery`. Files:
  `optimizer.py`, `tests/test_forced_sell.py`; docs:
  `docs/pv-sell-strategy-analysis.md`.

### Fixed

- **Manual sell chart attributes missing when no sell window exists** —
  `ManualSellChartSensor` now always emits its chart attributes (empty
  per-slot array when the plan has no forced-sell window) so dashboard chart
  cards render an empty timeline instead of `no_schedule`/blank; README card
  snippet updated with zero-data fallback and the correct entity id. Files:
  `sensor.py`, `README.md`.
- **Device cleanup used deprecated `async_entries_for_config_entry`** —
  `_cleanup_orphaned_devices` called the deprecated instance method
  (`dev_reg.async_entries_for_config_entry(entry_id)`); replaced with the
  module-level form `dr.async_entries_for_config_entry(dev_reg,
  entry.entry_id)`. File: `__init__.py`.
- **Deprecated `get_devices_for_config_entry_id` in device-resolution
  helper** — replaced with the non-deprecated registry lookup;
  device-registry listener for the config entry now attaches stably per
  entry so entity/device re-registration after an HA restart never detaches
  entities from the "Optimizer Configuration" device. File: `coordinator.py`.

## v0.3.15

### Added

- **Arbitrage grid-charging from current SoC (Case B round-trip funding)** —
  when a profitable round-trip exists (cheap buy earlier vs a later known
  discharge price, per the existing `max_buy_for_profit` gate), the
  grid-charge pass now funds the shortfall from the *current* SoC toward
  `soc_max` instead of the solar-only peak. Previously a strong-solar day sat
  the battery at 100% by mid-day, so the headroom add was zero, no cheap
  morning charge happened, and the profitable round-trip was never funded —
  the noon surplus was absorbed into an already-full battery instead of being
  exported. Now the morning cheap slots charge the battery from where it
  actually is, so cheap energy fills it early, the noon solar surplus is
  exported, and the evening peak is served from a full battery. The charge
  trajectory is forward-simulated from the true current SoC (solar credits
  plus idle drain advanced per intervening slot), so the per-slot max-SoC
  check reflects the real trajectory rather than the solar-only end-state.
  Cloudy days: peak ≈ current, behavior unchanged. Output is byte-identical
  whenever no profitable round-trip exists. File: `optimizer.py`.

## v0.3.14

### Added

- **Daily energy breakdown on `sensor.realized_cost_today`** — new
  `grid_charge_kwh`, `solar_charge_kwh`, `discharge_kwh`, and
  `idle_drain_kwh` attributes classify each per-slot action and sum the
  day's energy, converting SoC deltas to kWh with the configured
  `battery_capacity_kwh`. This distinguishes grid-charged from
  solar-charged energy and isolates real idle drain (previously idle slip
  was buried in the total drop). Each cost record now carries `action` and
  `soc_delta` (per-slot `soc` is derivable from the initial SoC plus
  cumulative deltas, and is dropped from the compacted `slots` attribute to
  stay under the 16384-byte recorder cap). File: `coordinator.py`,
  `cost_history.py`, `sensor.py`.

### Fixed

- **`sensor.realized_cost_history` attribute exceeded the 16384-byte recorder
  cap, dropping cost history from long-term statistics** — the `slots`
  attribute serialized every per-slot record of the current day (ts/slot/buy/
  sell/import_kwh/export_kwh/bill/refund/net). A full day's 96 slots lands at
  ~15 KB — right at the recorder's per-attribute cap — so any excess pushed it
  over, HA dropped the attribute from storage, and the `unit {None, 'EUR'}`
  mismatch suppressed long-term statistics. The `slots` attribute is now
  compacted (derivable `bill`/`refund` dropped) and bounded to the most recent
  96 slots, keeping it comfortably under the cap. File: `cost_history.py`,
  `sensor.py`. Guard: `tests/test_cost_history.py` (4 tests).

- **Duplicate 15-minute cost records after a restart / duplicate tick, which
  both bloated the `slots` attribute and double-counted the day's realized
  cost** — `_capture_cost_slot` appended a record unconditionally with no
  per-slot guard, so a restart within a slot (or a caught-up `/15` timer tick)
  wrote a second record for the same slot. It now tracks the last slot written
  and skips a re-write of the same slot, resetting on midnight. File:
  `coordinator.py`.

- **`export_plan_analysis` hardcoded the euro sign throughout, even for
  instances configured in SEK/NOK/DKK (issue #15)** — `render_analysis()`
  wrote `€` in every monetary table header and value, so non-euro users saw a
  currency that didn't match their setup. The renderer now takes a `currency`
  code and the coordinator passes `currency_for_timezone()` derived from the
  HA timezone (SEK/NOK/DKK for Scandinavian Nord Pool zones, EUR otherwise).
  File: `plan_export.py`, `coordinator.py`.

- **Plan analysis "Cost ordering" labels hardcoded to scenario names, so they
  could contradict the real numbers (issue #15)** — the table always wrote
  Highest/Middle/Lowest attached to fixed scenario names, even when the
  actual costs ranked differently (e.g. a sunny banked-energy day where the
  optimizer's stored-solar plan is cheapest). The scenarios are now sorted
  by numeric cost and labeled Cheapest/Middle/Costliest; the "Reading the
  ordering" prose no longer asserts a fixed ranking. File: `plan_export.py`.

- **`via_device_id` passed the Emaldo device *identifier* instead of the
  registry *device_id*, rejecting all battery_optimizer entities at
  registration** — `device_info` set `via_device_id=self._emaldo_device_id`,
  which is the Emaldo unique identifier string (e.g. `cIvGOhvWjZTXc4Cj`),
  not the device-registry UUID that `DeviceInfo.via_device_id` requires. HA
  rejected every entity with `via_device_id ... is not a registered device
  id`. The identifier is now resolved to the registry UUID via
  `dr.async_get_device_by_identifier`, scoped to the owning Emaldo config
  entry. A `hass.helpers.device_registry` accessor bug (wrong attribute path)
  and the related `async_get_device` deprecation (removal HA 2027.8) were
  also fixed in the same helper. File: `coordinator.py`.

- **Battery Optimizer's own device identity coupled to Emaldo runtime
  resolution, detaching every entity from the "Optimizer Configuration"
  device on cold boots where Emaldo loaded late** — `device_info` built the
  device `identifiers` from `_emaldo_device_id` (a lazily-resolved value) and
  returned `None` before it resolved, so entities registered with no device
  whenever `async_setup_entry` ran before Emaldo populated `hass.data`.
  The device identity is now stable per config entry
  (`identifiers={(DOMAIN, entry_id)}`) — never `None`, deterministic from the
  first registered entity on every boot — and only the optional
  `via_device_id` parent link depends on Emaldo resolution (None-safe, and
  repaired by the existing `homeassistant_started` → reload path when Emaldo
  loads late). The device-subentry binding previously re-created the old
  `(battery_optimizer, <emaldo-id>)` device on every setup, so on the 0.3.14
  upgrade the registry briefly held TWO "Optimizer Configuration" devices —
  one empty leftover that the config-entry removal API cannot delete
  (`supports_remove_device` is False).  `async_setup_entry` now prunes any
  device owned by this entry that is not the canonical one and has no
  entities, so the duplicate is removed on the first setup after upgrade and
  no upgrade can ever leave a leftover again. File: `coordinator.py`,
  `__init__.py`.

## v0.3.13

### Fixed

- **`sensor.solar_balance` stayed `unknown` (issue #19)** — `_record_date()`
  read the accuracy records' timestamp from the `last_run` key, but the records
  are written with `ts` (`coordinator.py` `_record_accuracy`), so every record
  parsed as no-date, `by_day` stayed empty, the `< min_days` guard always fired
  and the report always returned None. `_record_date()` now reads `ts`.
  File: `solar_balance.py`. Guard: `tests/test_solar_balance.py` (9 tests).

- **Integration crashed at setup with the Emaldo price source (issue #20)** —
  `async_setup_listeners` registered a second watcher on the Emaldo schedule
  chart passing `attribute="slot_count"` to `async_track_state_change_event`,
  which does not accept that kwarg (`TypeError` at `async_setup_entry` → whole
  config entry fails to load, no sensors/switches/buttons). The duplicate
  watcher is removed; the Emaldo chart is watched once, state-only. The
  `slot_count` 96->192 transition it was meant to catch is now covered by the
  periodic checkpoint, which forces a rebuild whenever tomorrow's prices are
  available but the tomorrow plan is missing (issue #18). File: `coordinator.py`.
  Guard: `tests/test_optimizer_soc_guard.py` (1 test).

- **Pre-publish cutoff fallback was DST-blind and market-specific** —
  `_precharge_publish_cutoff_slot` fell back to a hardcoded slot when the HA
  timezone was unavailable, which only fits one market and drifts across DST.
  The publish is a single UTC instant (a fixed hour in the Nord Pool
  operational timezone), so the cutoff is now derived from that timezone
  (DST-correct, any market) and converted via the HA timezone, falling back
  to the system local timezone, and only then to the hardcoded slot. File:
  `coordinator.py`, `const.py`. Guard: `tests/test_optimizer_soc_guard.py` (2 tests).

## v0.3.12

### Fixed

- **Tomorrow cost sensors stayed `unknown` after Emaldo published (issue #18)** —
  the `slot_count` attribute watcher (96 -> 192) missed the transition and the
  periodic checkpoint called `run_optimizer(force=False)`, which `_should_reoptimize`
  skipped when SoC was stable, so the tomorrow plan was never rebuilt and all four
  `tomorrow_*` sensors stayed `unknown` until a manual press. `_checkpoint_callback`
  now forces a re-run whenever Emaldo has tomorrow's prices but
  `_last_result_tomorrow` is still None; once built, force returns to False.
  File: `coordinator.py`. Guard: `tests/test_optimizer_soc_guard.py` (3 tests).

## v0.3.11

### Added

- **Cross-day charge arbitrage** — `optimize()` gains an optional
  `future_grid_charge_needed` (kWh) argument. When tomorrow's confirmed
  grid-charge need is known, today pre-charges cheap solar-surplus slots
  with headroom instead of deferring the purchase to tomorrow at a higher
  price. The coordinator derives the signal from the previous run's tomorrow
  plan (sum of tomorrow's `charge` slots × per-slot kWh); tomorrow is
  re-planned from today's actual end-SoC, so the signal is only an estimate
  and never feeds the final tomorrow plan. Without the signal the pool is
  unchanged (byte-identical). Files: `optimizer.py`, `coordinator.py`.
  Guard: `tests/test_crossday_charge.py` (5 tests).

### Fixed

- **HA-restart SoC guard skipped optimization** — at a same-day restart the
  Optimizer sometimes booted before Emaldo published its initial battery SoC
  reading, and `_last_known_soc` was never restored from the persisted runtime
  state (only `_last_run_initial_soc` was), so the SoC guard had no fallback
  and skipped the run ("Battery SoC unreadable and no last-known value",
  keeping a stale prior schedule). `_restore_runtime_state` now restores
  `_last_known_soc` from the last plan slot's projected end-SoC.

  **Refined (follow-up):** a restored value is only a stale projection, so the
  guard now *waits* for a live reading on a fresh restart instead of pushing a
  plan from it.  Two more fixes make the wait automatic and quiet:

  - The startup watcher keyed on `_last_result`, which state restoration sets,
    so an early trigger (Nordpool/checkpoint) defeated the retry and the user
    had to trigger manually.  It now keys on `_ran_this_session`, which is only
    set by a run that actually completed this session.
  - The first "waiting" warning is suppressed (debug only); a single warning
    is emitted once the wait exceeds 60s.

  File: `coordinator.py`. Guard: `tests/test_optimizer_soc_guard.py`
  (7 new tests).

## v0.3.10

### Added

- **Speculative grid pre-charge** — when enabled, the
  optimizer may charge from the grid to a configurable safety SoC during cheap
  slots whose cheap window ends before next-day prices publish, so the
  battery is never left empty on a weak-solar day before the plan can react.
  Pure planner fn `speculative_precharge_slots()` selects idle slots below an
  effective-price ceiling with a hard energy cap; `_apply_speculative_precharge()`
  mirrors the user-mask path (force `charge` to safety target, re-sim SoC,
  back off if slot already `discharge`). 8 options: enable, safety_soc,
  price_ceiling (effective €/kWh), max_kwh_frac, low_solar_frac,
  require_low_solar, horizon_days (1–2), publish_hour. Files: `const.py`,
  `optimizer.py`, `coordinator.py`, `config_flow.py`, `translations/*.json`.

### Fixed

- **Midnight SoC discontinuity in pushed forecast** — `result_tomorrow` was
  optimized *before* the speculative pre-charge was applied, so tomorrow's plan
  started from the pre-precharge end-SoC while the pushed today plan ended at the
  topped-up SoC; charged energy looked like it vanished at 00:00. Tomorrow is now
  optimized *after* pre-charge, starting from the post-precharge end-SoC; the
  hedge's drain-risk signal still comes from the previous run's snapshot, so the
  decision is unchanged. File: `coordinator.py`.

- **Night charge/discharge oscillation** — when the hedge fired at night, the
  optimizer's "end-the-day-low" discharges immediately drained the safety top-up,
  making the forecast bounce (charge→discharge→charge). Discharge slots from the
  first precharge slot onward are now neutralized to idle (preserving the safety
  buffer); user-set and pre-hedge evening discharges are kept. File:
  `coordinator.py`.

- **Tomorrow prices no longer wait for the periodic re-run (issue #18)** — the
  price watcher subscribed only to `sensor.emaldo_schedule_chart` *state* changes,
  but that entity's state is a constant `-1` (next-day data lives in the
  `slot_count` attribute, 96 → 192). So the "tomorrow arrived" trigger never fired
  and the tomorrow cost-sensors / schedule only updated on the next interval. The
   watcher now also tracks the `slot_count` attribute, so the optimizer re-runs as
   soon as next-day prices publish. File: `coordinator.py`.

- **Timezone-correct pre-publish cutoff** — the pre-charge pre-publish window
  previously assumed a single hardcoded publish slot, so in markets whose local
  publish time differs from it, cheap slots just after the real publish could be
  precharged unnecessarily. The cutoff is now derived by converting Nord Pool's
  nominal publish time (~13:00 in its CET/CEST operational timezone, year-round)
  to the Home Assistant timezone, so it is correct for every market and season
  with no config; an optional `precharge_publish_hour` (local hour) override
  covers non-Nord Pool sources. Only affects `horizon_days == 1` mode. Files:
  `const.py`, `coordinator.py`, `config_flow.py`, `translations/*.json`.

- **Pre-charge translations for all languages** — the pre-charge options
  (including the publish-hour option) are translated for en/fi/sv/da/nb, along
  with the `battery_wear_cost` sensor name, the `rule_enabled` switch name, and
  the pv-sell / weekday selector labels. Files: `translations/*.json`,
  `strings.json`.

## v0.3.9

### Added

- **Plan forensics export (button + `export_plan_analysis` service)** — every
  optimizer run now snapshots its inputs, planned schedule, and the gate/budget
  decisions to an in-memory record; an **Export Plan Analysis** button (and the
  `battery_optimizer.export_plan_analysis` service) renders that snapshot to
  `battery_optimizer_analysis.md` in the config directory — input prices, solar,
  the SoC input path, the chosen plan (slot/action/buy/sell/SoC/profit), the
  decision trace (floor recovery, SoC cutover, starvation/sell gates), and the
  outcome with a cost breakdown against the baseline and the Emaldo internal
  plan, plus grouped AI-evaluation metrics. Intended for debugging/forensics of
  `battery_optimizer_schedule_chart` decisions; README documents how to collect
  the report. Files: `coordinator.py`, `optimizer.py`, `plan_export.py`,
  `button.py`, `services.py`, `services.yaml`.

### Fixed

- **Baseline prices solar the same way as the plan scenarios** — the no-battery
  baseline imported the full base load while *also* crediting surplus export,
  which is physically impossible (a kWh covering the load is neither imported
  nor sold) and inflated the baseline by ~€1.20/day. It now self-consumes first
  — net deficit imported, net surplus exported — matching `actual_cost` and
  `emaldo_cost`, so the three are directly comparable. The report also shows
  the three costs side by side instead of a single net figure, since the
  optimizer banks solar in the battery rather than selling it. Files:
  `optimizer.py`, `plan_export.py`, `README.md`.

- **Export Plan Analysis no longer hides a manual run behind the next skip
  checkpoint** — the exporter rendered `_last_snapshot`, which is overwritten by
  every run including periodic skips, so a fresh manual run could be masked by the
  following checkpoint. A separate `_last_planned_snapshot` is now kept on planned
  runs only; export prefers it and only falls back to the last snapshot of any
  kind, warning when the best available run produced no schedule.
  Files: `coordinator.py`.

## v0.3.8

### Fixed

- **Unreadable battery SoC no longer silently degrades the plan (issue #16)** —
  when the battery SoC read fails or returns `unknown`/`unavailable` at plan
  time, `run_optimizer` previously fell back to `soc_min`, which zeroed the
  discharge budget and pushed an all-idle 24h override straight through the
  day's most profitable window — reported by a user whose battery was actually
  full. Now: (1) the last known good SoC is reused instead, (2) when there is
  no history at all the run is **skipped** (prior schedule kept) with an ERROR
  logged, and (3) the `optimize()` fallback logs at ERROR level if it is ever
  reached by a direct caller. The latent `None SoC × custom rules` crash in
  `_apply_user_mask` is gone with it (a valid SoC is now guaranteed before the
  mask path). Files: `coordinator.py`, `optimizer.py`.

## v0.3.7

### Added

- **Automatic deletion of expired date rules (option `rule_retention_days`)** —
  date-level schedule rules are auto-removed once their `end_date` is older
  than the configured retention: 0 = keep forever (default), 1 = next day,
  7 = after 1 week, 30 = after 30 days. Weekday and default rules are never
  touched. A daily sweep plus a sweep at the start of every optimizer run
  removes rules retroactively the moment the option is enabled; each removed
  rule's `rule_enabled` switch entity disappears with it and the plan
  recomputes. Files: `config_flow.py`, `coordinator.py`, `rules.py`,
  `const.py`, `strings.json`, `translations/*`.

### Changed

- **Disabled rules show "(disabled)" in their title** — the rule subentry
  title now carries an explicit `(disabled)` suffix whenever the rule's
  `enabled` flag is off, both when edited in the UI and when toggled via the
  per-rule switch (the latter now also refreshes the title on toggle).
  Files: `rules.py`, `config_flow.py`, `coordinator.py`.

### Fixed

- **Realized-cost sensors show real values immediately after an HA restart** —
  the persisted 60-day cost-history sidecar was only loaded on the first
  15-minute capture tick, so `realized_cost_today` published `0.0` for up to
  15 minutes after every restart. The sidecar is now restored eagerly at setup.
  Files: `__init__.py`, `coordinator.py`.

- **Rule editor no longer drops the Enabled flag** — `_detail_step` built the
  saved subentry data WITHOUT the `enabled` key, so editing any schedule rule in
  the UI (e.g. unchecking "Enabled") reset the flag to the default True: the
  checkbox reappeared enabled, the per-rule switch stayed on, and the plan kept
  applying the rule. The save dict now includes `enabled` from the rule model,
  so a rule disabled in the editor persists as disabled. The per-rule toggle
  switch already worked (`set_rule_enabled` merges the flag); the editor simply
  never wrote it. File: `config_flow.py`.

## v0.3.6b1

### Fixed

- **Emaldo plan-cost breakdown reports grid cost plus wear (matching the
  optimizer sensor)** — `emaldo_plan_cost_breakdown`'s docstring previously
  claimed the `emaldo_plan_cost` sensor state equals
  `emaldo_grid_cost - emaldo_wear_cost` (minus). The real sensor value is
  `emaldo_cost = emaldo_grid_cost + emaldo_wear_total` (grid cost plus wear),
  identical in form to `optimizer_plan_cost` (`baseline_cost - net_profit`).
  The attribute dict keys were already correct; only the docstring was
  corrected so the decomposition reads
  `emaldo_grid_cost + emaldo_wear_cost == sensor state`. No numeric logic or
  values changed. File: `optimizer.py`.

## v0.3.6

### Added

- **Per-rule Pause/Resume toggle (issue #13, Ask 2)** — each User Schedule rule now
  exposes a `switch.<rule>_rule_enabled` entity that pauses or resumes the rule without
  deleting it. Toggling it persists the `enabled` flag on the rule subentry and immediately
  re-runs the optimizer so the schedule recomputes. Disabled rules are skipped in
  `coordinator._read_user_rules`, so they no longer affect the optimizer plan. The same
  `enabled` flag is also editable as a checkbox inside the rule editor. Files: `rules.py`,
  `coordinator.py`, `switch.py`, `config_flow.py`, `translations/*`.

- **Realized grid cost history + daily sensor (issue #14 follow-up)** — two new sensors
  track the actual money moving across the grid each 15-minute slot, derived from import
  and export energy counters (not the optimizer's plan):
  - `sensor.<entry>_realized_cost_history` — native value is the latest slot's signed net
    cost (negative = refund, so HA's own history graph charts the cost wave); its `slots`
    attribute carries today's per-slot records as JSON for an ApexCharts card, plus
    `today_net` / `today_buy` / `today_sell`.
  - `sensor.<entry>_realized_cost_today` — signed net grid cost realized so far today,
    with `buy_total` / `sell_total` / `import_kwh` / `export_kwh` breakdown.
  A 15-minute `async_track_time_change` task diffs the counters (reset-safe, mirrors the
  solar accuracy sidecar), prices each delta with the cached buy/sell vectors from the
  last optimizer run, and persists a 60-day JSON sidecar
  (`battery_optimizer_cost_history.json`) so the series survives recorder pruning.
  Defaults to **empty = auto-detect** the linked Emaldo unit's
  `grid_import_today` / `grid_export_today` sensors (model-agnostic via the
  entity registry); override with explicit entity IDs or lifetime grid meters
  (e.g. an EM24 `_total` counter) for a cloud-free install. Config fields
  `grid_import_sensor` / `grid_export_sensor` added to setup + options. Files:
  `cost_history.py` (new, pure helper), `const.py`, `coordinator.py`, `sensor.py`,
  `config_flow.py`, `strings.json`, `translations/*`.

### Changed

- **PV Sell Strategy field hidden unless relevant (issue #13, Ask 1)** — in the rule editor
  the `PV Sell Strategy` (`pv_sell`) selector now only appears when the rule action is
  **Charge** or **Discharge**. For Force Idle / Idle Slot Strategy / Optimizer (Control) it
  is correctly hidden, because those actions never sell. No data migration needed —
  `rule_from_data` keeps `pv_sell` defaulting to `inherit`. File: `config_flow.py`.

- **Swedish label for the PV Sell `inherit` option (issue #13)** — the `sv` translation of
  the PV Sell Strategy `inherit` option was `Arv standard`; relabelled to
  `Urladdning av batteri` per tester feedback. File: `translations/sv.json`.

### Fixed

- **SoC forecast (`schedule.soc`) no longer rises during PV Sell windows (issue #14)** —
  the dashboard `soc` trajectory is re-derived in `coordinator._apply_user_rules` via
  `_simulate_soc_trajectory`, which was PV-blind: in its discharge-surplus and idle branches
  it credited *sold* solar to the battery, so `schedule.soc` climbed while those same slots
  were flagged `pv_sell: true`. `_correct_soc_for_pv_sells` (Step 7) fixed the
  optimizer-internal copy, but the re-simulation discarded it. `_simulate_soc_trajectory`
  now takes a `pv_slots` argument and only charges the battery from solar when PV is enabled
  for that slot; sold solar drains by idle loss only. `coordinator._apply_user_rules` now
  threads `masked_pv` through. Regression test: `tests/test_pv_sell_soc.py`. Files:
  `optimizer.py`, `coordinator.py`.

## v0.3.5

### Added

- **Diagnostic sensor for battery wear cost** — new `diagnostic` sensor
  `Battery Wear Cost` (`sensor.battery_optimizer_battery_wear_cost`) exposes
  the configured `battery_wear_cost` (€/kWh cycled, default 0.03) that the
  optimizer charges against every battery cycle when comparing buy vs
  discharge profitability. Reads live from config-entry options, so it tracks
  option changes. Mirrors the existing VAT / transfer-fee / commission
  diagnostic sensors. Files: `sensor.py`, `strings.json`, `translations/en.json`.

### Fixed

- **`user_schedule` chart now renders the baseline timeline when no custom
  rule is set** — when only the default (optimizer) rule exists,
  `coordinator.last_sources is None` and the prior fix returned `schedule: []`,
  which left dashboards showing a blank / "loading…" placeholder. The sensor
  now emits the full 96-slot (today) + 96-slot (tomorrow) schedule with every
  slot sourced `"optimizer"`, so the chart always renders the baseline timeline
  (empty of *user* overrides) instead of a loading placeholder. The state still
  reads `no_schedule` and no slot ever carries `source="user"`, so it cannot be
  mistaken for active user-rule activity. Regression test:
  `tests/test_user_schedule_chart.py`. Refinement of issue #11. File: `sensor.py`.

- **Plan-accuracy sensor no longer drops to `unknown` when the external solar
  sensor is momentarily unavailable** — when `CONF_SOLAR_ACTUAL_SENSOR` is
  configured but the external counter (`solar_ext`) is unreadable,
  `resolve_solar_source` returns `"skip"`. The old code then `return None` for
  the *entire* accuracy record, blanking
  `sensor.battery_optimizer_*_plan_accuracy` (the reported permanent `unknown`).
  The accuracy record is now still written with discharge/charge accuracy; only
  the solar portion is omitted (the solar actuals require their source), keeping
  the auto-tune training data single-sourced while the sensor stays populated
  through solar-sensor outages. Regression test: `tests/test_accuracy_skip.py`.
  Reported in issue #10. File: `coordinator.py`.

## v0.3.4

### Added

- **Diagnostic sensors for cost configuration parameters** — three new
  `diagnostic` sensors expose the optimizer's cost-setup values so they can
  be placed on dashboards or inspected at a glance. They read live from the
  config entry options and reflect option changes:
  - `VAT Multiplier` (`sensor.battery_optimizer_vat_multiplier`) — VAT factor
    applied to import energy cost (dimensionless).
  - `Grid Transfer Fee` (`sensor.battery_optimizer_grid_transfer_fee`) — grid
    transfer fee on imported energy (€/kWh).
  - `Feed-in Sales Commission`
    (`sensor.battery_optimizer_feed_in_sales_commission`) — retailer
    commission on feed-in export (€/kWh).
  File: `sensor.py`, `strings.json`, `translations/en.json`.

### Fixed

- **Upgrade from v0.3.2 → v0.3.3 failed to set up the integration**
  (`AbortFlow: already_configured` in `_ensure_default_rule`) — on upgrade HA
  raised *Flow aborted: already_configured* while adding the default-rule
  subentry, which killed the whole config-entry setup (fresh installs were
  unaffected). Root cause: the default rule was detected by
  `data.level == LEVEL_DEFAULT` but created with `unique_id="default_rule"`;
  when a pre-existing default-rule subentry's stored `level` had drifted (or a
  concurrent setup/reload raced), detection missed it and the re-add collided
  on the unique_id. Detection now also matches `unique_id == "default_rule"`,
  and the `async_add_subentry` call is wrapped so a residual/duplicate
  `already_configured` is logged and tolerated instead of aborting setup. The
  same defensive guard was added to the device-subentry creation. Reported in
  issue #7 (comment 5373140091). File: `__init__.py`.

- **Emaldo entity auto-discovery broken by device_id vs home_id unique_id
  scheme** — `_resolve_emaldo_entity()` built only `{home_id}_{key}`, but
  current ha-emaldo derives entity unique_ids from `device_id`, so every
  lookup returned `None` and SoC / schedule chart / third-party-PV switch fell
  back to failure ("Cannot optimize"). The resolver now tries the `device_id`
  base first, then `home_id`, so auto-discovery works across ha-emaldo
  versions (issue #9). File: `coordinator.py`.

- **PV Sell Strategy never triggered on high-solar days** — the economic gate
  in `_plan_pv_sell_slots()` only opened when a stored solar kWh displaced a
  future grid buy (a planned discharge slot). On sunny days the battery fills
  entirely from free solar, so no discharge is planned and the gate fell back
  to a same-slot `sell_price > buy_price` check — which can never open because
  buy always includes VAT + transfer fees. Result: PV export never happened and
  the "sell morning solar, charge from later solar" feature was dead precisely
  on the days it targets. The gate now also models the alternative use of
  stored solar on no-discharge days: it displaces *later solar export*, so a
  slot sells whenever its sell price beats the cheapest post-cutover sell price
  (× `pv_sell_margin`). This captures the intraday morning-vs-midday spread, is
  wear-free (direct export), and preserves the existing SoC-starvation and floor
  guards.   Reported in issue #8. File: `optimizer.py`.

### Changed

- **Schedule chart no longer shows the misleading `128` (`SLOT_NO_OVERRIDE`)
  value for already-elapsed slots** — the diagnostic `schedule_chart` sensor
  renders the full 96-slot plan, and slots before `start_slot` (today's
  already-run periods) kept the default override byte `128` while the battery
  had in fact moved on. The sensor now reports `value: null` and a new
  `past: true` flag for those slots; future idle slots still report `0` (real
  `SLOT_IDLE`). Purely cosmetic — the device push path already forced idle
  (`0`) for elapsed slots, so battery behaviour is unchanged. Secondary
  symptom of issue #8. File: `sensor.py`.

## v0.3.3

### Fixed

- **Emaldo plan-cost estimate over-charged from grid during daytime solar** —
  the Rest-of-Day/tomorrow Emaldo cost benchmark simulated the internal AI
  plan with charge-mode slots buying the full charge energy from the grid and
  silently dropping solar surplus (discharge-mode surplus never exported,
  idle-mode imported the full base load even under solar). On solar days this
  inflated the benchmark by €1.5+ (live: 2.76 € vs the 0.33 € optimizer plan
  while the battery in fact fills from surplus PV for free). The simulation
  now honours the real device semantics: with third-party PV enabled, surplus
  solar charges the battery in EVERY mode (grid only tops up in charge-mode
  slots); with PV disabled external solar is exported and the house draws the
  full base load. The effective per-slot PV switch state is the optimizer's
  own planned PV sell/charge schedule (`_plan_pv_sell_slots`), computed
  before the benchmark instead of after. Full-battery charge slots no longer
  import and export the surplus instead. Files: `optimizer.py` (emaldo sim
  rewrite + PV-precompute reorder), `tests/test_cost_breakdown.py` (2 new
  PV-aware emaldo tests, stale zero-result assertions updated).

- **`sensor.solar_balance` rejected by HA (device_class/state_class clash)** —
  the Solar Balance sensor set `device_class=energy` together with
  `state_class=measurement`. HA forbids the `energy` device class with a
  non-cumulative state class, so the entity failed to set up with
  *"using state class 'measurement' which is impossible considering device
  class ('energy')"*. The value is average daily solar (kWh/day), a rate, not
  a cumulative total — so the device class was removed; unit (`kWh`) and
  `measurement` state class are kept. Reported in issue #7.

- **Schedule weekday selector showed numbers, not names** — the custom
  schedule rule form (`RuleSubentryFlow`) rendered the weekday picker as
  numeric chips `0 ×`…`6 ×` (Python `weekday()`: 0=Mon…6=Sun). The selector
  already carried `translation_key="weekday"`, but HA only localizes that key
  when the option values are its canonical weekday keys. Options are now
  `monday`…`sunday`; HA's built-in `weekday` frontend translations render
  them as localized day names (e.g. Swedish "måndag"), and the selected keys
  are mapped back to `int` (0=Mon…6=Sun) for storage. Covers the request in
  issue #4 (comment 5360285748). File: `config_flow.py`.

## v0.3.2

### Changed

- **Night-pool reservation on COMBINED days (bias-based, safe default)** — on
  no/partial-solar days the single discharge pool covers evening → morning →
  night LAST, so the cheapest pre-solar night grid buys starve even when the
  battery holds plenty of stored energy. A configurable reservation bias
  (`_NIGHT_RESERVE_BIAS`, hardcoded default **0.6**, module constant in
  `optimizer.py`) now reserves a slice of the initial battery pool for the
  cheapest pre-solar night slots **before** the combined buy-desc pass runs:
  `night_reserve_kwh = initial_usable × min(1, bias × refill_fraction / 0.95)`
  scaled by how much solar refill actually happened (bias 1.0 + full refill
  reserves the whole initial pool). Reserved slots are assigned cheapest-first
  (ascending buy, latest slot on ties) — the exact slots the combined pool
  starves — and the combined loop skips them and allocates the remaining
  budget buy-desc as before. The over-commit correction (step 5a) remains the
  floor safety net; reserved energy is not subtracted from the combined budget
  (when the trajectory violates the floor, the correction trims the cheapest
  committed slot — the reserved tail first — so the reservation is never
  doubled into the budget).
  Bias = 0 disables the reservation entirely (byte-identical legacy plan);
  SPLIT-mode days (`refill_fraction ≥ 0.95`) are untouched. Live-day
  verification: bias 0.6 → 2.8337 €/day, 20 night discharges, min SoC 27.7 %
  (was 2.3743 / 6 / 52.4 %), battery no longer forced to 100 % by 16:00;
  bias 0 → exact legacy baseline. A/B sweep: 0.6 → 2.8337, 0.8 → 2.9819,
  plateau 2.9822, never violates the 20 % floor. Tuning for later: raise/lower
  the single module constant; bias ≥ 1.0 restores full pre-reservation
  behavior for aggressive day-priority.

- **Durable no-refill solar regime raises the Case A discharge floor** — in
  winter / snow-on-panels weeks the battery cannot be refilled by solar, so
  each stored kWh discharged today must beat the cheapest KNOWN future grid
  recharge through the round-trip: `floor = min(remaining today, tomorrow) /
  round_trip_factor + wear`. The regime is a per-day EWMA (α 0.1) over the
  scaled-forecast solar fraction of the user's usable band
  `(soc_max − soc_min) × capacity`, persisted to
  `battery_optimizer_solar_regime.json`; gate engages only after 3 consecutive
  low days below 0.25 and disengages after 3 high days above 0.40 (hysteresis
  dead-zone, once-per-day update, cold start OFF, seeded 1.0). Relative to the
  user's own battery → generic across installs. `solar_full_recharge` (today's
  fact) overrides the trend and restores the wear floor. Legacy path
  (regime off) byte-identical; regime on blocks sub-round-trip discharge
  (snow scenario: 13D 0.3233 → 0D, energy held at 44 % end SoC; cheap night
  refill 0.01 still discharges the 0.12 peak). Files: `solar_regime.py`,
  `optimizer.py` (Case A floor + probe threading), `coordinator.py` (state
  load/save + tomorrow-price ordering for the gate).

### Added

- **Solar Balance sensor + 3rd-party PV production docs** —
  `sensor.battery_optimizer_solar_balance` reports average daily solar
  production (kWh, trailing 7 days) derived from the persisted accuracy
  records (per-run external-counter deltas summed per calendar date;
  `unknown` before 5 sampled days). Attributes: `daily_base_load_kwh`
  (auto base load × 24), `self_sufficiency` (< 1 = net importer),
  `battery_days` (usable band ÷ daily base load), `usable_band_kwh`,
  `days_sampled`, `window_start`/`window_end`, `solar_source`. Display-only —
  never gates planning (solar regime + Case B arbitrage stay decision makers).
  README: new *Solar Production Sensor (3rd-party inverter)* section
  documenting the cumulative-counter contract and which Solis sensors fit
  (Total Energy best; Energy Today works via built-in `reset_crossed`
  handling; Active Power not accepted). Files: `solar_balance.py` (pure),
  `sensor.py`, `tests/test_solar_balance.py`, README.

### Fixed

- **Solar Regime sensor attributes never emitted** — `sensor.py` carried an
  orphan duplicate `extra_state_attributes` inside `SolarRegimeSensor`
  (second definition wins in Python), so the regime attributes
  (`ewma`, `forecast_fraction`, `low_days`, `high_days`, thresholds…) were
  dead and the `plan_accuracy` dict leaked onto the regime sensor instead.
  Moved the property to `PlanAccuracySensor`; regime attributes now emit.

- **Morning low-SoC plan emptied of ALL discharge (0C 0D 65I)** — when the
  battery starts at/below the floor target (e.g. 15 % = `soc_min` at 07:45),
  the discharge over-commit correction checked `min(traj_a)` over the WHOLE
  96-slot trajectory against `floor_target_kwh`. The start dip (2.25 kWh <
  3.0 kWh floor) is permanent — dropping discharge cannot raise it — so the
  loop dropped every committed discharge slot and emitted an idle-only plan
  despite profitable peak prices (slot 79 = 0.2869 €/kWh) and solar refill to
  ~69.7 %. Live: 1.2789 €/day vs 2.3972 baseline. The floor check now applies
  only to the discharge-affected region `min(traj_a[first_dis:])` (from the
  first discharge slot onward); a pre-first-discharge dip is plan-time state
  (battery parked at floor, solar refills it), not discharge over-commit.
  Pre-solar overnight discharge with the battery at the floor is still trimmed
  correctly (first_dis lands in the night). Start-above-floor days are
  byte-identical. Verification: morning repro (start_slot 31, initial 15 %)
  29 discharge slots, 1.7686 €/day (was 0D, 0.9363); legacy bias=0 baseline
  unchanged (2.3743 / 6 / 52.4 %); RC6 case unchanged (2.8337 / 20 / 27.7 %).

## v0.3.1

### Fixed

- **Baseline cost understated/negative on sunny days** — the no-battery
  baseline was computed from the net load (`max(base_load − solar, 0)`), so
  on solar-surplus days it counted little or no grid import and could go
  negative (export revenue exceeding the tiny import cost). The baseline now
  represents the true no-battery cost: the grid imports the **full base load**
  at the buy price in every slot (`base_load_kw × slot_duration`) and solar
  surplus above base load is exported at the sell price. Always positive on
  net; savings (`baseline − actual`) now reflect genuine avoided purchases.
  The Emaldo idle benchmark used the same net-load formula and is corrected
  identically (idle = full base-load import + surplus export).

### Changed

- **Full fee decomposition on the cost sensors** — all four plan-cost
  sensors and both baseline-cost sensors now expose the components of their
  state value as attributes, in addition to the existing `grid_cost` /
  `wear_cost` / `cycled_kwh` (optimizer) and `emaldo_grid_cost` /
  `emaldo_wear_cost` / `emaldo_cycled_kwh` (Emaldo) keys. The Finnish
  household price model is decomposed per kWh: buy = spot × VAT + transfer +
  commission, sell = spot − commission; import VAT is zero when the spot
  price is negative (no export tax, no export transfer). Import kWh split
  into `_energy`, `_transfer`, `_tax`, `_commission`; exports into
  `_export_energy`, `_export_commission`. The decomposition sum matches the
  state value (component sums equal `baseline_cost`,
  `baseline_cost − net_profit`, and `emaldo_cost` respectively).
  State values are unchanged — purely additive.
- **Translatable selector options in the rule subentry flow** — the PV-sell
  dropdown (`inherit` / `sell` / `charge`) and the weekday multi-select
  previously showed raw option values (English strings). Both now use
  `SelectSelector` with a `translation_key`, so the labels resolve through
  the locale files (`selector.pv_sell.options`, `selector.weekday.options`)
  in English, Danish, Finnish, Norwegian Bokmål and Swedish.

## v0.3.0

### Added

- **User Schedule Layer** — persistent schedule rules (config
  subentries) that select, per time window, between the optimizer plan,
  the battery's internal AI, and manual charge/idle/discharge actions,
  with per-rule PV sell behavior. Precedence: date > weekday > default;
  same-level overlaps rejected. New `battery_optimizer_user_schedule_chart`
  diagnostic sensor exposes the user plan for dashboards. The sensor now
  spans 48 h (today + tomorrow) so the User Schedule chart overlays the
  other schedule charts on the same time axis.
- **Localization** — the config, options and schedule-rule subentry flows
  plus all entity names (sensors, buttons, switches) are localized in
  English, Danish, Finnish, Norwegian Bokmål and Swedish
  (`strings.json` + `translations/*.json`).

## v0.2.4

### Added

- **Solar forecast scale (over-forecast compensation)** — new config option
  `solar_forecast_scale` (default `0` = auto). The whole-day solar forecast is
  multiplied by the scale at the `_get_solcast_forecast()` choke point (applies
  to both today and tomorrow planning). In auto mode the scale is tuned per run
  from the persisted accuracy history: an EWMA (alpha 0.1, seed 1.0) over each
  record's *raw-basis* ratio `(actual / planned) × scale_used`, which recovers
  the true unscaled bias even when the plan ran under a different scale (fixes
  the naive scaled-basis feedback that would otherwise sit at ratio 1.0 and
  never correct). Output and per-sample ratios are clipped to 0.3–1.2. Records
  with a PV daily-counter reset crossing, fewer than 8 elapsed slots, planned
  solar under 0.1 kWh, or non-numeric fields are excluded; 5 valid records are
  required before tuning engages. Manual values (0.3–1.2) disable the auto-tune.
- Accuracy sidecar records now persist `solar_scale_used` and
  `solar_reset_crossed`; `solar_scale_used` is attributed to the run that
  actually produced the measured slots (retained at plan time, read at the next
  accuracy comparison). Legacy records without the field default to scale 1.0.
- **External actual-solar sensor** — new optional config option
  `solar_actual_sensor` (default empty). Plan-accuracy and the solar-scale
  auto-tune measure actual solar from this cumulative energy counter (Wh/kWh,
  normalized) instead of the Emaldo-internal balance-derived estimate, which
  household loads distort. When empty, behavior is unchanged (Emaldo
  fallback). If the configured counter is unavailable at an accuracy run, that
  record is skipped with a warning — tuning data never mixes sources. Records
  carry `solar_source` (`external`/`emaldo`).
- Pure-module unit tests (`tests/test_solar_scale.py`, 16 tests) — warmup,
  EWMA math, raw-basis normalization, fixed-point convergence, clamps, and
  record filters. 35 tests total.
- Pure-module unit tests for the external-solar helpers
  (`tests/test_solar_actual.py`, 16 tests) — normalization, counter-delta
  reset handling, source resolution. 51 tests total.

### Changed

- Plan Accuracy no longer purely observational: auto-tune (default) feeds the
  accuracy history back into solar planning.
- **Replan triggers — idle-gap gate + SoC-divergence watcher** — conditional
  re-runs now catch two cases the 10 % deviation check missed. The **idle-gap
  gate** (`_should_reoptimize`, throttled 30 min) forces a replan when the
  plan leaves the current slot idle while the grid buys above battery wear
  cost and the battery has headroom: re-running with the actual (often
  higher) SoC lets the discharge allocation open earlier slots on low-load
  days. The **divergence watcher** (`_on_soc_state_change`, throttled 15 min,
  runs independently of `enable_soc_safeguard`) forces a replan when actual
  SoC deviates > 5 % from the plan's projected slot SoC, catching forecast
  error / unexpected loads / cheap-day under-discharge between the polled
  checkpoints. Thresholds and throttles configurable via constants in
  `const.py`.
- **Plan-cost subcost attributes** — the four plan-cost sensors
  (`optimizer_plan_cost`, `tomorrow_optimizer_plan_cost`,
  `emaldo_plan_cost`, `tomorrow_emaldo_plan_cost`) now expose the components
  of their main value as attributes. The optimizer cost sensors report
  `grid_cost`, `wear_cost`, `cycled_kwh` (`grid_cost + wear_cost == state`);
  the Emaldo cost sensors report `emaldo_grid_cost`, `emaldo_wear_cost`,
  `emaldo_cycled_kwh` (`emaldo_grid_cost - emaldo_wear_cost == state`).
  State values are unchanged — purely additive.

### Fixed

- **PV-sell economic gate compared against the wrong price** — a slot was
  marked sell whenever `sell_price > buy_price` at that slot. On a Finnish
  tariff (sell 0.002–0.003 vs buy 0.0839+) that gate fired for morning
  exports that lose money versus storing: a stored kWh displaces a future
  grid buy through the round-trip. The gate now compares the sell price
  against the **stored value** of that kWh — the cheapest future discharge
  buy price, discounted by round-trip efficiency (`η_c × η_d`) and the new
  `pv_sell_margin` config (default `1.0`). The `pv_sell_min_price_spread`
  floor still applies. Live day: old code sold all 6 slots to noon (profit
  €0), gate now sells none; sell slots appear only when the export price
  actually beats storage.
- **Discharge-assigned surplus slots understated solar absorption** — the
  grid-charge balance only credited solar on idle surplus slots. Discharge
  slots on surplus solar also absorb it (Emaldo firmware charges from excess
  solar even in discharge mode), so the plan bought grid charge it never
  needed. Surplus absorption on discharge slots is now credited, scaled by
  the new `solar_forecast_margin` config (default `0.85`) and capped by the
  remaining headroom — conservative direction, so an over-forecast never
  leaves the plan grid-charge-starved.

### Added

- **Wear-netted savings reporting** — the result now carries `cycled_kwh`
  (battery-internal kWh discharged), `wear_cost_total`
  (`wear_cost_per_kwh × cycled_kwh`) and `net_profit` (`total_profit −
  wear_cost_total`). Estimated-savings sensors report `net_profit` (honest
  headline: gross minus degradation cost) and expose `gross_savings`,
  `wear_cost` and `cycled_kwh` attributes; both optimizer plan-cost sensors
  report `baseline_cost − net_profit`. The Emaldo benchmark cost is netted
  for its own cycles so the comparison is like-for-like.
- **PV-sell stored-value gate config** — `pv_sell_margin` (default `1.0`),
  multiplier on the stored-value sell threshold.
- **Discharge-surplus absorption config** — `solar_forecast_margin`
  (default `0.85`), fraction of discharge-slot surplus solar credited to the
  grid-charge balance.
- Pure-module unit tests (`tests/test_mitigations.py`, 11 tests) — wear
  netting (3), PV-sell stored-value gate (3), over-commit floor hold (2),
  discharge-surplus absorption (3). 82 tests total.

## v0.2.3

### Fixed

- **Double idle drain on solar-surplus discharge slots** — a discharge action
  on a solar-surplus slot subtracted idle drain twice in the result pass (once
  in the surplus branch, once on the shared post-slot line), so the forecast
  SoC drifted one idle drain per slot below `_simulate_soc_trajectory`. The
  surplus branch now absorbs the surplus and drains once, matching the
  simulation.
- **Uneconomical keep-alive top-ups above the floor** — the SoC safeguard
  inserted `charge_floor` slots at the cheapest prices even when the battery
  already sat at/above the floor target at that slot (no-op: no energy added,
  grid cost incurred). Keep-alive inserts and rescue flips are now filtered by
  a projected deficit — `_simulate_soc_trajectory` derives the SoC entering
  each candidate slot and only slots below the floor target qualify; a rescue
  never cancels a discharge that starts above the floor.
- **Discharge over-commit from the two-cycle budget** — `initial_usable +
  post_solar_usable` can exceed physical capacity above the floor, so an
  at-budget plan drained below `soc_min + reserve`. After grid charging, the
  optimizer forward-simulates the planned trajectory and drops the cheapest
  committed discharge slot (re-simulating after each drop, bounded at 96
  iterations) until the projected min SoC holds the floor target. Runs before
  the safeguard so no keep-alive top-up is layered on a floor-violating plan.
- **Dead `solar_full_recharge` gate killed the overnight-discharge pool** —
  the split-mode gate compared `post_solar_usable_kwh` (peak from floor minus
  `soc_min` minus the discharge reserve) against 95 % of the full usable band,
  so the threshold sat ~0.1 kWh above physical capacity: it could never fire
  and two-cycle mode was permanently dead — the cheapest overnight slots were
  starved on days when solar fully recharges the battery. The gate now compares
  the simulated peak SoC from the floor against the band top
  (`soc_min + 0.95 * band`), which is reachable when solar truly refills the
  battery. Verified by A/B against live arrays: on a full-recharge day the
  fixed gate fires and unlocks +0.1135 €/day (night pool 11→16 slots, morning
  32→22, evening unchanged); on the p10 forecast day the gate correctly stays
  closed (battery only refills to ~76 % from the floor) and the plan is
  unchanged.
- **Starved night slots on COMBINED days (no/partial solar)** — the single
  discharge pool covers evening → morning → night LAST, so the cheapest night
  grid buys are never displaced. Day profit is flat over a range of starting
  SoCs (the plateau): stored energy above the plateau edge is dead. The
  optimizer now probes the day profit as a function of start SoC (binary
  search, ~6 runs, edge guarded at floor + recovery + margin), and when the
  day starts above the edge it discharges the dead excess overnight (buy >
  wear cost, pre-solar window, slots sorted buy-desc) before solar onset,
  displacing grid buys without touching the day plan. Live p10 forecast day:
  +0.264 €/day (0.4457 → 0.7097); drain-to-floor regression stays negative
  so the edge stop is mandatory. Disabled when the plan starts past solar
  onset or the battery starts below floor + recovery + margin.
- **Sustained sub-`soc_min` battery dips from committed plans** — when a
  planned discharge run ended exactly at the floor, overnight idle drain
  pulled the projected SoC 3.3–4.0 % below `soc_min` for the rest of the
  night (live 2026-08-05: sauna drain + no-arbitrage day, 42 warnings in
  2 h). The safeguard could not fix it because every slot up to the
  violation was already committed. Two-part fix in optimizer.py:
  - **Discharge reserve** — the greedy pass's dischargeable bottom edge is
    now `soc_min + soc_recovery_buffer_pct`, not `soc_min` itself (budget
    sites `initial_usable_kwh`, `post_solar_usable_kwh`, and the grid-charge
    balance's `existing_usable`). The last discharge slot stops at the
    reserve line; the buffer absorbs idle drain before the floor is touched.
    Keep-alive charging already targets `soc_min + buffer`, so both sides
    are consistent.
  - **Rescue override** — when the safeguard finds no free slot before a
    violation, it now flips the cheapest committed discharge slot inside the
    violated window into a `charge_floor` slot instead of skipping (new
    `_find_rescue_slot` helper; cheapest by buy price, closest to the
    violation on ties; only the cheapest slot is sacrificed, deeper dips
    flip more over successive iterations). The "no free slot" skip-log path
    remains for windows with no discharge slot to sacrifice.

### Changed

- **Repro harness budget shift** — the reserve holds ~5 % of capacity out of
  the discharge budget, so the documented repro.py profit moved 0.7797 →
  0.7407 on the same captured day (evening-peak discharge cut; morning slots
  unaffected). repro2/repro3 (PV-sell gate) results unchanged: sell slots,
  max SoC 99.8 %, profits 0.0292/0.1151/0.2011/0.6308 identical.
- Bump `manifest.json` → `0.2.3`.

## v0.2.2

### Fixed

- **Plan accuracy across midnight windows** — the midnight optimizer run
  (00:00) snapshots the Emaldo daily-reset counters (`battery_discharged_today`,
  `battery_charged_today`, `solar_energy_today`) before the device-side reset
  lands, so the next accuracy comparison saw a negative delta and the guard in
  `_compute_plan_accuracy` silently dropped the entire window's actuals (live
  Plan Accuracy sensor showed planned values with no `actual_*_kwh`). Such a
  window now records the post-reset accumulation as best-effort actual and
  flags it (`<action>_reset_crossed: True` in the sensor attrs) instead of
  dropping it, so midnight windows keep a measurable — if partial — actual.
- **SoC safeguard UnboundLocalError** — `_soc_floor_warn_depth` is module
  state read and written inside `_apply_soc_safeguard`; without a `global`
  declaration the assignments shadowed it and the first run hitting the
  skip branch raised `UnboundLocalError` (task exception on every optimizer
  run). Fixed with a `global` declaration.

### Changed

- **SoC safeguard log noise** — the "no free slot for a keep-alive
  charge" message was logged at `WARNING` for any dip > 1 % below the
  floor, spamming the log on cloudy/no-arbitrage days (170 occurrences
  in 4 h observed in one session). Dips < 3 % below the floor are now
  logged at `INFO` (routine, self-resolving: weather/price-driven, no
  action needed); deeper dips still at `WARNING`. Per-episode dedup
  (optimizer.py `_soc_floor_warn_depth`) logs the message only when the
  dip depth grows, and resets when a run finds the day clean, so a new
  episode logs fresh.
- Bump `manifest.json` → `0.2.2`.

## v0.2.1

### Added

- **Local brand images** (`brand/` folder): original battery-glyph icon +
  logo (navy `#112A41` icon, energy-green `#00B25C` logo, white dark-mode
  variants, all `@2x`). Distinct from Emaldo branding — no Emaldo logo used.
  Served via HA 2026.3+ local brands proxy
  (`/api/brands/integration/battery_optimizer/...`).
- **Persistable plan accuracy history** — per-run planned-vs-actual records
  (discharge/charge/solar kWh + signed errors) are now written to
  `battery_optimizer_accuracy.json` in the HA config dir and survive HA
  restarts. The HA recorder strips sensor attributes, so the rolling trend
  was previously uncollectable. A rolling summary (`runs`, `window_days`,
  `mean_solar_error_kwh`, `solar_under/over_forecast_runs`,
  `mean_discharge_error_kwh`) is injected into the **Plan Accuracy** sensor's
  `accuracy_history` attribute. Sign convention: `error = actual − planned`;
  negative solar error = forecast over-optimistic (actual below forecast),
  positive = forecast conservative (actual above forecast, e.g. P10). Cap:
  1000 records / 60 days, oldest dropped first. Purely observational — no
  planning behaviour changes. Enables long-term solar-forecast bias tracking
  (e.g. verifying P10 vs P50 drift) before any forecast-mode change.

## v0.2.0

### Added

- **HACS compatibility** — `hacs.json`, HACS badges + "Open HACS repository"
  button in README, GitHub links (`documentation`, `issue_tracker`,
  `codeowners`) in manifest.json, MIT `LICENSE`, `brand/icon.png`, repo topics,
  and `after_dependencies: recorder` (auto base-load history query). HACS
  action (topics/license/brands) and hassfest validation both green.

- **Tomorrow cost sensors** — New sensors (`Tomorrow Estimated Savings`,
  `Tomorrow Baseline Cost`, `Tomorrow Emaldo Cost`, `Tomorrow Optimizer Cost`)
  showing tomorrow's estimates after Nordpool publishes next-day prices. Read
  `coordinator.last_result_tomorrow`; show `unknown` before data is available.

### Fixed

- **PV sell strategy starvation** — the cutover scan used the plan-start SoC
  (`needed_kwh = soc_max − current_soc`), which understates the battery gap
  accumulated during the sell window (missed surplus absorption + base-load
  coverage). On sunny days the battery peaked ~78 % instead of 100 %, losing
  ~€0.40/day in evening-peak discharge. The cutover T is now derived by
  iteration: `_forward_soc_sim()` simulates the SoC entering the cutover under
  the sell window, the true need is re-derived, and T is re-scanned until
  stable (max 6 passes). A final starvation guard re-validates T against the
  re-simulated need and skips selling for the day if solar after T cannot
  cover it. Floor recovery now precedes selling: below the SoC floor, solar
  recharges to `soc_min + buffer` before any export; if unrecoverable, selling
  is skipped.

- **Cost sensor baseline accumulated past slots** — Baseline cost calculation
  (optimizer.py `for s in range(n)`) counted all 96 slots without guarding by
  `start_slot`. Past slots inflated `baseline_cost` by up to ~44% over the
  remaining-day true baseline. Fixed by wrapping the accumulation in
  `if s >= start_slot:`.

- **Config UI fixes** — Various configuration flow and options flow corrections
  for field validation and defaults.

- **Issue #2 fix** — [details TBD]

- **Issue #1 fix** — Battery discharge safeguard edge case corrections.

- **Negative spot price VAT clamp** — When `spot < 0`, VAT multiplier is clamped
  to 1.0 so the subsidy passes through at face value without amplification.

- **Algorithm stability** — Solcast fallback, idle slot strategy edge cases, and
  SoC guard interval timing corrections.

### Changed

- **PV sell economic gate** — slots are only marked sell when the sell price
  exceeds the slot's buy price (`sell_price > buy_price`), in addition to the
  existing `pv_sell_min_price_spread` floor. Selling below the buy price loses
  money because a stored kWh displaces a future grid buy through the
  round-trip. Direct PV export incurs zero battery wear, so no wear-cost term
  is applied.

- **Cost sensor naming** — 4 cost/savings sensors prefixed with `Rest of Day`
  to clarify estimate scope (rest of today, not full day).

- **Emaldo schedule chart time scale** — Now includes tomorrow (day=1) slots
  from `coordinator.last_result_tomorrow` when available, matching
  `ScheduleChartSensor` time axis for aligned chart overlays.

- **Idle slot strategy** — Added `full_control`, `solar_guard`, `smart_override`
  strategies for controlling battery idle behaviour (initial commit).

- **Internal Nordpool sensor support** — Can read spot prices directly from
  Emaldo integration instead of requiring a separate price sensor.

- **Auto base load** — Recorder-based rolling 7-day average from household load
  sensor with ±50% clamp.

- **PV sell strategy** — Morning solar-to-grid arbitrage with configurable
  cutover time, solar margin guard, and min sell price threshold.

- **Control disable switch** — `switch.battery_optimizer_emaldo_control_enable`
  to test/dry-run without sending commands to the battery.

- **Third-party PV reconciliation** — After each optimizer recalculation, the
  Emaldo third-party PV switch is reconciled to the effective current plan.

- **Many refinements** — Round-trip trade pricing (efficiency + wear cost),
  supplier emission attribution, error suppression during HA startup phase,
  battery discharge safeguards, cloudy-day charging plan, Solcast p10/p50 mode.

