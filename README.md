# lightshift

**Price-aware grow light scheduling for vertical farms.** Same daily light dose per crop, delivered in the cheaper hours of the day-ahead market.

[![tests](https://github.com/THAYW0/vertical-farm-light-scheduler/actions/workflows/ci.yml/badge.svg)](https://github.com/THAYW0/vertical-farm-light-scheduler/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**Project page with an interactive planner (enter your shift hours and photoperiods): https://thayw0.github.io/vertical-farm-light-scheduler/**

Day-ahead electricity prices are published around noon for the next day, and the rules a lighting schedule must follow can be written down exactly. So this scheduler uses no machine learning: it is a small, deterministic optimizer whose every decision can be traced back to a price and a constraint.

![Example schedule](docs/img/schedule_2026-01-17.png)

*One day on synthetic sample prices. Top: day-ahead price. Bottom: when each lighting group is on. Grey band is the room-wide blackout, yellow band is the staff shift.*

## How it works

The scheduler builds a 24 hour plan (23 or 25 hours on DST change days) for every lighting group in two stages.

**Stage 1: synchronized blackout.** Find the most expensive continuous window of `room_dark_hours` that stays clear of working hours (plus an optional margin) and switch *all* zones off together. One shared dark period means no rack is lit while its neighbour is supposed to be dark, which matters on open racks where light bleeds across. It also gives every crop one protected, continuous night. The window may wrap past midnight.

**Stage 2: selective peak shedding.** Place each group's remaining light hours in the cheapest slots that satisfy its constraints. This is solved exactly per group with dynamic programming, so the groups are shed from the remaining price spikes optimally rather than greedily.

* **Priority zones** (for example propagation) are never split. They get one continuous block.
* **Non-priority zones** may be split into up to `max_light_blocks` blocks, each at least `min_light_block_minutes` long, separated by dark gaps of at least `min_dark_gap_minutes`. Short blocks are avoided on purpose: after darkness, stomata need time to reopen and photosynthesis needs time to ramp back up.
* **Staff illumination**: during shifts at least `min_lit_groups` zones stay on. Where the cheapest plan would leave the room too dark, the scheduler adds light where it costs the least.
* **Full photoperiod**: each group receives its target photoperiod, using the fewest slots that achieve it, so negative prices never cause extra light.
* **Light targets, not wattage**: each group is described by its target PPFD and canopy area. Electrical power follows from the fixture efficacy (µmol/J) and the share of photons reaching the canopy, and the daily light integral (DLI = PPFD × photoperiod) is unchanged by the scheduler: it moves light in time, it never removes it.
* **Switching buffers**: relays switch `switch_buffer_minutes` after an hour boundary when turning on and before it when turning off, so a drifting controller clock never draws power in the neighbouring, more expensive hour. The optimizer counts the minutes this costs; `photoperiod_tolerance_minutes` sets how much of that shortfall is acceptable instead of buying an extra hour.

Because every zone is dark during the blackout, the periodic day can be cut open at the blackout and solved as a linear problem with no loss of exactness. That is why the blackout is decided first.

`blackout_selection: max_price` follows the description above. `blackout_selection: exact` instead tries every feasible blackout window, runs stage 2 for each and keeps the cheapest overall plan. It is never worse than `max_price`; on the sample data both choose the same windows.

### Correctness checks

The test suite compares the DP against brute force enumeration of every on/off pattern on 40 random instances, and checks every sample day for the invariants: blackout outside shifts and fully dark, photoperiods met, block and gap lengths, block counts, priority zones unsplit, and staff illumination.

## Results on sample data

> **These numbers are simulated, not measured.** The sample prices in `data/` are *synthetic*: they imitate the shape of a Nordic winter day-ahead curve (night trough, morning and evening peaks, two windy days, two spike days). Run the backtest on real ENTSO-E history for your own zone, crops and baseline before drawing conclusions.

![Backtest](docs/img/backtest_sample.png)

14 days, the 5 group example room in `config/example.yaml` (18.0 kW of lighting, derived from PPFD targets):

| Fixed baseline used for comparison | Fixed cost | Price-aware cost | Difference |
|---|---:|---:|---:|
| Lights on 06:00 (on through the evening peak) | EUR 234.14 | EUR 176.72 | **24.5% lower** |
| Lights on 00:00 | EUR 191.78 | EUR 176.72 | **7.9% lower** |
| Lights on 22:00 (already dark in the evening peak) | EUR 188.83 | EUR 176.72 | **6.4% lower** |

With a single continuous night per zone (`max_light_blocks: 1`) the price-aware plan costs EUR 188.60: 19.4% below the 06:00 baseline but only 0.1% below the 22:00 baseline. On this data, splitting the light period during the day adds little; placing the night on the evening peak does most of the work.

The baseline matters a lot. Much of the saving against a typical daytime schedule comes from simply moving the night into the evening peak; the rest comes from shedding the morning peak and from day-to-day adaptation. The size of the saving also scales with price volatility: on the two flat, windy days it is below 10%.

## Quick start

```bash
git clone https://github.com/THAYW0/vertical-farm-light-scheduler.git
cd vertical-farm-light-scheduler
pip install -e ".[plot]"

# schedule for one day from the bundled sample prices
lightshift plan --date 2026-01-17 --chart schedule.png

# compare with a fixed schedule over the whole sample
lightshift backtest --chart backtest.png
```

```text
Schedule for 2026-01-17 (Europe/Oslo, 60 min slots)
  Room blackout: 16:00 to 22:00
  Propagation    P ################......##  17.93 h  EUR   2.04
  Lettuce rack A   #######..#######......##  15.87 h  EUR   3.31
  Lettuce rack B   ########..######......##  15.87 h  EUR   3.26
  Basil rack       #########..#####......##  15.87 h  EUR   2.53
  Microgreens      #######....#####......##  13.87 h  EUR   1.09
  Cost: EUR 12.23 (fixed schedule EUR 21.41, 42.9% lower)
```

### Live prices

```bash
# ENTSO-E Transparency Platform (free token: https://transparency.entsoe.eu)
export ENTSOE_API_TOKEN=...
lightshift plan --source entsoe            # tomorrow, zone from config (default NO4)

# or the keyless hvakosterstrommen.no API (Norwegian zones NO1 to NO5)
lightshift plan --source hvakosterstrommen --date 2026-01-17
```

Both 15 minute (the day-ahead MTU since October 2025) and hourly prices are accepted and resampled to `schedule.resolution_minutes` (15, 30 or 60).

Your own history works too: any CSV with `timestamp_utc,price_eur_mwh` rows.

```bash
lightshift backtest --prices my_prices.csv --label "NO4, Jan 2025" --chart backtest.png
```

## Configuration

Everything lives in one YAML file. See [`config/example.yaml`](config/example.yaml) for all options.

```yaml
schedule:
  resolution_minutes: 60
  room_dark_hours: 6
  min_light_block_minutes: 60
  min_dark_gap_minutes: 60
  max_light_blocks: 3
  switch_buffer_minutes: 2
  photoperiod_tolerance_minutes: 10
  blackout_selection: max_price        # or exact
  blackout_shift_margin_minutes: 60

staff:
  shifts:
    - { start: "07:00", end: "15:00" }
  min_lit_groups: 2

lighting:                        # power = PPFD x area / (efficacy x utilization)
  led_efficacy_umol_per_j: 2.8
  canopy_utilization: 0.9

groups:
  - { id: propagation, name: Propagation, photoperiod_hours: 18, ppfd: 200, area_m2: 30, priority: true, relay: R1 }
  - { id: lettuce_a, name: Lettuce rack A, photoperiod_hours: 16, ppfd: 250, area_m2: 50, relay: R2 }
```

Infeasible combinations (for example a shift covering the whole day, or a photoperiod that cannot fit next to the dark period once buffers are counted) fail loudly with an explanation instead of returning a silently degraded plan.

## Output and controller sync

`lightshift plan` writes a JSON document ([full example](docs/example_schedule.json)) with the per-slot pattern, buffered on/off intervals, a time-ordered relay event list, delivered photoperiod, energy and cost per group, and the comparison with the fixed schedule:

```json
{
  "schema": "lightshift.schedule/v1",
  "date": "2026-01-17",
  "blackout": { "start": "2026-01-17T16:00+01:00", "end": "2026-01-17T22:00+01:00", "wraps_midnight": false },
  "events": [
    { "at": "2026-01-17T06:58+01:00", "group": "lettuce_a", "relay": "R2", "state": "off" },
    { "at": "2026-01-17T09:02+01:00", "group": "lettuce_a", "relay": "R2", "state": "on" }
  ],
  "totals": { "cost_eur": 12.2339, "baseline_cost_eur": 21.4142, "savings_pct": 42.87 }
}
```

With `--sync firebase` the same document is written to a Firebase Realtime Database at `<firebase.path>/<date>`, where relay controllers can subscribe to it (`pip install -e ".[firebase]"`, credentials via `GOOGLE_APPLICATION_CREDENTIALS`). `--sync mock` exercises the same path in memory, which is also what the tests use.

A typical deployment runs `lightshift plan --source entsoe --sync firebase` once a day after the day-ahead auction results are published.

## Project layout

```
src/lightshift/
  prices.py      ENTSO-E and hvakosterstrommen clients, CSV, resampling, DST-aware day slicing
  optimizer.py   exact single-group DP (blocks, gaps, buffers, forced slots)
  scheduler.py   stage 1 blackout, stage 2 shedding, staff repair, fixed baseline
  export.py      JSON document and relay events
  sync.py        Firebase and in-memory sinks
  backtest.py    day-by-day comparison with the fixed schedule
  plot.py        charts
  cli.py         lightshift plan / lightshift backtest
config/          example configuration
data/            synthetic sample prices and the script that generates them
docs/            project page (index.html + lightshift.js, a browser port checked against Python), charts
tests/           pytest suite, including DP vs brute force
```

## Limitations and next steps

* Each day is planned on its own as a periodic 24 h pattern. The blackout and all constraints hold within every calendar day; the seam between two consecutive plans at midnight is not co-optimized.
* Lighting is on/off. Dimming (shifting part of the daily light integral rather than whole hours) is a natural extension of the same DP with power levels as states.
* HVAC load moves with lighting (less heat when lights are off). Coupling the schedule with climate control, especially temperature and VPD at rack level, is where I would take this next.
* Grid tariffs and capacity charges are not modelled yet; only the spot price is.

## Background

I first thought about this during my internship at GROWY, where my project focused on the vertical distribution of temperature and VPD across the growing levels, so price-aware lighting stayed on my list. I built this scheduler independently afterwards. The two-stage structure, synchronized blackout followed by selective peak shedding, follows the approach GFN R&D AS has described publicly for their facility in Northern Norway.

Feedback and ideas from growers and engineers are very welcome: open an issue.

## License

[MIT](LICENSE)
