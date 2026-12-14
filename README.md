# PowerMax

A Home Assistant custom integration that plans a Sigenergy home battery and AC EV charger
around a time-of-use tariff, to minimise the electricity bill.

Every 5 minutes it:

1. Reads battery state of charge, the Solcast solar forecast, the tariff, and a load forecast
   built from its own recorded history.
2. Solves a 24-hour, **5-minute-resolution** (288-slot) optimisation (a linear / mixed-integer program, solved
   with HiGHS) for grid import, grid export, battery charge/discharge and EV charging.
3. Publishes the plan as sensors and a dashboard series (past 12 h actual, next 24 h plan).
4. If live control is enabled, applies the first slot to the battery: the mode **and the planned
   charge or discharge rate**.

Separately, every 30 seconds a **live EV loop** steers the charger to the solar that is actually
shining (see [EV charging](#ev-charging)). The forecast is used only by the optimiser to plan grid
import and export.

**Status: MVP, version 0.1.0.** It has not been run against real hardware. See
[Known limitations](#known-limitations).

## Plan-only mode (the default)

`switch.powermax_plan_only` is **on** after installation. In this mode PowerMax optimises and
displays everything but **sends no command to the battery or the EV charger**. Run it this way
for a few days so history accumulates and you can judge the plan, then turn the switch **off**
to enable live control.

When you turn the switch back on, PowerMax returns the battery to *Maximum Self Consumption*,
but only if PowerMax itself had changed the mode. It never touches hardware it hasn't changed.
It does not stop an EV charge that is already running.

If planning fails (for example Solcast is unavailable) for more than an hour while live, the
battery is returned to *Maximum Self Consumption*.

## Install

1. HACS > Custom repositories > add `https://github.com/dom356/powermax` as an *Integration*.
2. Install **PowerMax** and restart Home Assistant. This installs the `highspy` solver.
3. Settings > Devices & services > Add integration > **PowerMax**.

Prerequisites: the [Sigenergy Local Modbus](https://github.com/TypQxQ/Sigenergy-Local-Modbus)
integration (with read-only mode turned off, and the control entities enabled) and the
[Solcast PV Forecast](https://github.com/BJReplay/ha-solcast-solar) integration.

## Setup

The setup flow has five screens. Defaults are pre-filled from the entity names you supplied;
**check each against your own Home Assistant**.

| Screen | What you provide |
|---|---|
| Sensors | SoC, battery power (+charge), grid power (+import), house load, PV power, EV charger power, Solcast sensors, fallback load |
| Controls | Remote EMS mode select, optional Remote EMS switch, backup SoC number, optional ESS maximum charging / discharging power limit numbers, the three mode names, EV start/stop buttons, EV current number |
| Battery | Usable capacity (kWh), max charge and discharge (kW), round-trip efficiency, minimum SoC, wear cost |
| EV charger | Voltage, phases (default 1: single phase), minimum current |
| Tariff | YAML, see below |

Change any of this later from **Configure** on the integration.

### Tariff

Rates are entered as retailers publish them: **cents** per kWh and **cents** per day.

```yaml
effective_from: 2026-07-01
supply_c_per_day: 105.0
periods:
  - name: Off-peak
    days: all              # all | weekdays | weekends | [mon, tue, ...]
    months: all            # optional: all | [11, 12, 1, 2, 3]
    start: "00:00"         # quote times, on 5-minute boundaries
    end: "06:00"           # "00:00" as an end means midnight
    import_c_per_kwh: 20.0
    export_c_per_kwh: 5.0
  # ... more periods
```

Every 5-minute slot of every day of every month must be covered by **exactly one** period. Gaps and
overlaps are rejected with a message naming the first offending time, so a typo cannot silently
misprice energy.

When the retailer changes your rates, open **Configure > Tariff**, edit, and change
`effective_from` to the new date. The old version is kept and used for earlier dates. Using the
same `effective_from` replaces that version. Automations can do the same through the
`powermax.set_tariff` service.

## EV charging

| Control | Meaning |
|---|---|
| `select.powermax_ev_mode` | `off`, `solar_or_cheap`, or `ready_by` |
| `number.powermax_ev_energy_needed` | kWh to add. Delivered energy is tracked and subtracted automatically. Setting the value restarts the count. |
| `number.powermax_ev_maximum_price` | `solar_or_cheap` only: the most a kWh in the car is worth ($/kWh) |
| `time.powermax_ev_ready_by` | `ready_by` only: deadline for the energy |

**The car follows live solar, not the forecast.** Every 30 seconds PowerMax computes

```
solar surplus = live PV - live house load (excluding the EV) - battery charge the plan keeps from solar
EV target     = max(solar surplus, EV energy the plan deliberately takes from the grid)
```

and sets the charger current to match (whole amps, 6 A minimum, charger maximum). To avoid
start/stop flapping on passing cloud, the surplus is smoothed (90 s), must persist for 90 s before
a charge starts, and a running charge drops to the minimum current for up to 3 minutes before it
stops. The battery has priority over the car for the solar it is planned to store.

- **solar_or_cheap**: surplus solar goes to the car only while the export price you would forgo is
  at or below the maximum price. The planner also schedules cheap-grid EV charging when the import
  price is below the maximum price, and the live loop carries that out.
- **ready_by**: the energy must be delivered by the deadline, at any price. The planned EV power
  is always honoured (from the grid if the sun is short), and live surplus can add to it. If the
  charger cannot deliver in time, `unmet_kwh` on the *Planned EV energy 24h* sensor says by how much.

`sensor.powermax_ev_target_power` shows what the live loop wants right now, and why (attributes),
even in plan-only mode.

Charging power is limited to the charger's minimum current (default 6 A) and the maximum of the
charger current entity. Amps = kW × 1000 / (voltage × phases).

## Entities

| Entity | Purpose |
|---|---|
| `sensor.powermax_plan` | State `plan_only` / `live` / `stale` / `error`. Attribute `slots` holds the dashboard series. |
| `sensor.powermax_battery_action` | `charge_grid`, `discharge_export`, `hold`, `self_consumption`. Attributes show the decision, what was or would be written, and any messages. |
| `sensor.powermax_planned_grid_import_24h` / `..._export_24h` | Predicted grid import / export (kWh) |
| `sensor.powermax_planned_cost_24h` | Energy cost plus supply charge ($) |
| `sensor.powermax_planned_saving_24h` | Versus the same day with no battery strategy (the planned EV load is included in both) |
| `sensor.powermax_planned_ev_energy_24h` | Planned EV energy (kWh) |
| `sensor.powermax_import_price`, `..._export_price` | Current tariff rates ($/kWh) |
| `sensor.powermax_ev_target_power` | Live EV power target (kW) from the solar-following loop |
| `sensor.powermax_history_collected` | Days of usable history gathered |

Battery action to Sigenergy mode (names are configurable). **Standby is never used.**

| Action | Remote EMS control mode | Rate |
|---|---|---|
| `charge_grid` | Command Charging (PV First) | *ESS maximum charging power limit* = planned charge kW |
| `discharge_export` | Command Discharging (ESS First) | *ESS maximum discharging power limit* = planned discharge kW |
| `hold` | Maximum Self Consumption | n/a |
| `self_consumption` | Maximum Self Consumption | n/a |

A battery that is neither charging nor discharging on command is powering the house, so `hold`
runs as Maximum Self Consumption. When PowerMax returns to Maximum Self Consumption it puts the
limit numbers back to the value they had before it first changed them (or to your configured
maximum rate if they read "Unknown").

## Dashboard

Paste [`dashboards/powermax.yaml`](dashboards/powermax.yaml) into a new dashboard's raw
configuration editor. The charts need the `apexcharts-card` HACS frontend card. The control
panel and the plan tables use core cards only.

## How the plan is made

- **Load forecast**: mean of the same time of day (±10 minutes, to smooth 5-minute noise) on the
  same day type (weekday / weekend) over the last 28 days of recorded history, excluding EV charging. Until history exists it uses the
  fallback load you configured. History starts accumulating from first start-up; it is not
  back-filled from the Home Assistant recorder.
- **Solar**: Solcast `detailedForecast` (30-minute average kW, held constant across the six 5-minute slots it covers). Missing slots are treated as 0 kW.
- **Battery**: efficiency applied as √round-trip each way. The planner will not discharge below
  the greater of your minimum SoC and the backup SoC number. Energy left in the battery at the
  end of the horizon is valued at the mean import price times the discharge efficiency, so it
  does not empty the battery just because the horizon ended.
- **Cost**: import × import price − export × export price + wear cost, plus the daily supply charge.

## Known limitations

These are real and unresolved. Review them before enabling live control.

- **Not tested against hardware.** The integration tests use simulated entities. Nothing has been
  sent to a Sigenergy system.
- **"Hold" is not a true hold.** Standby is excluded by design, so when the plan wants the battery
  idle (to save charge for a dearer period) the system runs Maximum Self Consumption, in which the
  battery still covers any house load not met by solar. The optimiser plans as if the battery were
  idle, so in those slots the real battery can drain faster than planned. Each 5-minute replan
  starts from the measured state of charge, so the error is corrected rather than accumulating,
  but some of the value of saving charge for the peak can be lost. The Sigenergy docs do not
  describe a discharge cap in Maximum Self Consumption, so none is used.
- **Rate control depends on your firmware.** The two "ESS maximum charging / discharging power
  limit" numbers are disabled by default and "firmware dependent". The docs report one firmware
  (SigenStor EC 15.0 TP, V100R001C21SPC117) obeying them in the Remote EMS command modes without
  the "Apply ESS and PV limits in all EMS modes" switch, and say to confirm on yours. PowerMax does
  not touch that switch. If a limit entity is unavailable, PowerMax reports it in
  `sensor.powermax_battery_action` and the battery runs at the inverter's own rate. The default
  entity IDs for these two numbers were derived from the naming pattern of your other entities,
  not confirmed: check them on the Controls screen.
- **Charging from PV only is not rate-limited.** A planned partial charge from surplus solar runs
  as Maximum Self Consumption, which stores as much as the inverter allows.
- **Live EV control and the plan can disagree.** The plan assumes forecast sun for the EV; the
  live loop uses real sun. In `solar_or_cheap` mode a dull day simply means less EV charge.
- **Solve time.** 288 slots with an EV (binary per slot) solves in well under a second in the
  tests on a laptop; a Raspberry Pi will be slower. The solver is capped at 20 s.
- **No "car plugged in" input.** PowerMax cannot tell that the car is absent; it will issue
  start/stop presses regardless.
- **Single battery, single EV, single tariff region** (no demand charges, no controlled loads,
  no GST handling: enter rates exactly as they should be billed).
- **The dashboard YAML has not been rendered** in a live Home Assistant.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-test.txt
.venv/bin/python -m pytest
```

Layout: `custom_components/powermax/core/` is pure Python (tariff, forecasts, optimiser, EV follower) with no
Home Assistant imports; the rest is the Home Assistant layer.

## Appendix: references

| Reference | Used for |
|---|---|
| Sigenergy Local Modbus, entity reference: https://github.com/TypQxQ/Sigenergy-Local-Modbus/blob/main/docs/MODBUS_ENTITIES.md | EMS mode option names, charger entities, sign conventions, backup SoC, ESS maximum charging/discharging power limits and the "Apply ESS and PV limits in all EMS modes" behaviour |
| Sigenergy Local Modbus, usage guide: https://github.com/TypQxQ/Sigenergy-Local-Modbus/blob/main/docs/USAGE.md | Remote EMS enable/confirm sequencing, read-only default |
| Solcast PV Forecast integration (BJReplay): https://github.com/BJReplay/ha-solcast-solar | `detailedForecast` attribute format (30-minute entries, kW) |
| PowerSync (architectural inspiration only; no code copied; PolyForm Noncommercial 1.0.0): https://github.com/bolagnaise/PowerSync | Overall design: LP planner, load estimator, executor, plan dashboard |
| HiGHS solver: https://highs.dev | Optimiser |
