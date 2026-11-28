# lightshift

**Price-aware grow light scheduling for vertical farms.** Same daily light dose per crop, delivered in the cheaper hours of the day-ahead market.

[![tests](https://github.com/THAYW0/vertical-farm-light-scheduler/actions/workflows/ci.yml/badge.svg)](https://github.com/THAYW0/vertical-farm-light-scheduler/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**Project page with an interactive planner on live day-ahead prices for Norway (NO4), the Netherlands and Türkiye: https://thayw0.github.io/vertical-farm-light-scheduler/**

Day-ahead electricity prices are published around noon for the next day, and the rules a lighting schedule must follow can be written down exactly. So this scheduler uses no machine learning: it is a small, deterministic optimizer whose every decision can be traced back to a price and a constraint.

![Example schedule](docs/img/schedule_example.png)

*15 January 2026, real NO4 day-ahead prices. Top: price. Bottom: when each zone is lit. Grey band is the room-wide blackout, green band is the staff shift.*

## How it works

The scheduler builds a 24 hour plan (23 or 25 hours on DST change days) for every lighting group in two stages.

**Stage 1: synchronized blackout.** Find the most expensive continuous window of `room_dark_hours` that stays clear of working hours (plus an optional margin) and switch *all* zones off together. One shared dark period means no rack is lit while its neighbour is supposed to be dark, which matters on open racks where light bleeds across. It also gives every crop one protected, continuous night. The window may wrap past midnight.

**Stage 2: selective peak shedding.** Place each group's remaining light hours in the cheapest slots that satisfy its constraints. This is solved exactly per group with dynamic programming, so the groups are shed from the remaining price spikes optimally rather than greedily.

* **Priority zones** (for example propagation) are never split. They get one continuous block.
* **Non-priority zones** may be split into up to `max_light_blocks` blocks, each at least `min_light_block_minutes` long, separated by dark gaps of at least `min_dark_gap_minutes`. Short blocks are avoided on purpose: after darkness, stomata need time to reopen and photosynthesis needs time to ramp back up.
* **Staff illumination**: during shifts at least `min_lit_groups` zones stay on. Where the cheapest plan would leave the room too dark, the scheduler adds light where it costs the least.
* **Full photoperiod**: each group receives its target photoperiod, using the fewest slots that achieve it, so negative prices never cause extra light.
* **PPFD or DLI per zone**: give `ppfd` or `dli` (converted to the average PPFD over the photoperiod, DLI = PPFD × h × 0.0036) plus `area_m2`; power follows from LED efficacy.
* **Price-following PPFD (optional)**: with `intensity_mode: dimming` each zone keeps its photoperiod and its DLI, but its PPFD moves within `[ppfd_min, ppfd_max]`: up in the cheapest lit hours, down in the expensive ones. With `ppfd_ramp_per_hour` (100 in the example) the PPFD changes gradually, by at most that much from one lit hour to the next, instead of jumping between minimum and maximum. Power is linear in PPFD, so the profile is the exact optimum of a small linear program for the given on/off pattern (greedy fill without a ramp limit, a deterministic simplex with one). The ramp limit costs little: 8.3% instead of 8.6% below the best fixed schedule.
* **Light targets, not wattage**: each group is described by its target PPFD and canopy area. Electrical power follows from the fixture efficacy (µmol/J) and the share of photons reaching the canopy, and the daily light integral (DLI = PPFD × photoperiod) is unchanged by the scheduler: it moves light in time, it never removes it.
* **Switching buffers**: relays switch `switch_buffer_minutes` after an hour boundary when turning on and before it when turning off, so a drifting controller clock never draws power in the neighbouring, more expensive hour. The optimizer counts the minutes this costs; `photoperiod_tolerance_minutes` sets how much of that shortfall is acceptable instead of buying an extra hour.

Because every zone is dark during the blackout, the periodic day can be cut open at the blackout and solved as a linear problem with no loss of exactness. That is why the blackout is decided first.

`blackout_selection: max_price` follows the description above. `blackout_selection: exact` instead tries every feasible blackout window, runs stage 2 for each and keeps the cheapest overall plan. It is never worse than `max_price`; on the real NO4 winter data below it is 0.06% cheaper, so the simple rule is nearly optimal.

### Correctness checks

The test suite compares the DP against brute force enumeration of every on/off pattern on 40 random instances, checks the browser port (`docs/lightshift.js`) plan-for-plan against Python on 40 random scenarios, and checks every sample day for the invariants: blackout outside shifts and fully dark, photoperiods met, block and gap lengths, block counts, priority zones unsplit, and staff illumination.

## Results on real prices

> **Simulated lighting cost on real market prices, not measured in a farm.** 90 days of NO4 (Northern Norway) day-ahead prices, 1 December 2025 to 28 February 2026, downloaded by the `fetch-prices` workflow from hvakosterstrommen.no (ENTSO-E data). The example room grows one crop (lettuce) in three zones of 60 m² at 250 µmol/m²/s, 16 h of continuous light per day (17.9 kW). Grid tariffs, capacity charges and HVAC effects are not included.

![Backtest](docs/img/backtest_sample.png)

Every plan delivers the same photoperiod and DLI per zone. Percentages are relative to the fixed schedule in the same row.

| Fixed baseline, lights on | Fixed cost | Price-aware, fixed PPFD | Price-aware + dimming |
|---|---:|---:|---:|
| 06:00 (on through the evening peak) | EUR 1747.75 | EUR 1450.66 (**17.0%** lower) | EUR 1311.37 (**25.0%** lower) |
| 00:00 | EUR 1514.58 | EUR 1450.66 (**4.2%**) | EUR 1311.37 (**13.4%**) |
| 22:00 | EUR 1458.83 | EUR 1450.66 (**0.6%**) | EUR 1311.37 (**10.1%**) |
| 19:00, the cheapest fixed start in hindsight | EUR 1429.86 | EUR 1450.66 (1.5% *higher*) | EUR 1311.37 (**8.3%**) |

What this says, honestly:

* **The baseline matters more than the optimizer.** Against a daytime schedule most of the on/off saving comes from moving the night onto the evening peak. Against the best fixed schedule in hindsight, on/off shifting alone does not save money with continuous light: it costs 1.5% more. Without the staff requirement the two cost the same (0.06% apart); the gap is the price of keeping two zones lit while people work, which the hindsight schedule ignores.
* **Dimming is where the robust gain is.** Moving PPFD within the lit hours, with at most 100 µmol/m²/s change per hour, uses the price spread inside the day, and saves 8.3% even against the best fixed schedule, at the same photoperiod and DLI. This assumes power scales linearly with PPFD at constant efficacy; LED efficacy usually rises slightly at lower drive current, which would favour dimming further.
* **Splitting the light period would add a little.** Allowing up to three light blocks per zone (`max_light_blocks: 3`) lowers the fixed-PPFD plan to EUR 1406.06 and the dimming plan to EUR 1277.37 (26.9% below the 06:00 schedule). The example keeps continuous light, which is the more common practice for lettuce.
* Savings are largest on volatile days (up to 81% on 25 December 2025) and small on flat ones; on the example day below the on/off plan is only 1.7% cheaper than the 06:00 schedule.

## Quick start

```bash
git clone https://github.com/THAYW0/vertical-farm-light-scheduler.git
cd vertical-farm-light-scheduler
pip install -e ".[plot]"

# one day of real NO4 prices (bundled), with a chart
lightshift plan --date 2026-01-15 --chart schedule.png

# 90-day backtest against a fixed schedule
lightshift backtest --chart backtest.png
```

```text
Schedule for 2026-01-15 (Europe/Oslo, 60 min slots)
  Room blackout: 16:00 to 22:00
  Lettuce A   ###############........#  15.93 h  EUR   4.36
  Lettuce B   ###############........#  15.93 h  EUR   4.36
  Lettuce C   ##############........##  15.93 h  EUR   4.28
  Cost: EUR 12.99 (fixed schedule EUR 13.22, 1.7% lower)
```

### Live prices

```bash
# ENTSO-E Transparency Platform (free token: https://transparency.entsoe.eu)
export ENTSOE_API_TOKEN=...
lightshift plan --source entsoe            # tomorrow, zone from config (default NO4)

# or the keyless hvakosterstrommen.no API (Norwegian zones NO1 to NO5)
lightshift plan --source hvakosterstrommen --date 2026-01-15

# Türkiye (EPİAŞ Transparency Platform, free account at giris.epias.com.tr; prices in EUR as published)
export EPIAS_USERNAME=... EPIAS_PASSWORD=...
python scripts/fetch_prices.py --zone TR --source epias --tz Europe/Istanbul --days-back 13 --out data/live/tr.csv

# download a history for any zone (energy-charts.info covers most of Europe, e.g. NL, DE-LU, BE)
python scripts/fetch_prices.py --zone NL --source energy-charts --tz Europe/Amsterdam \
    --start 2025-12-01 --end 2026-02-28 --out data/prices_nl.csv
```

Both 15 minute (the day-ahead MTU since October 2025) and hourly prices are accepted and resampled to `schedule.resolution_minutes` (15, 30 or 60).

The project page shows Norway NO4 and the Netherlands NL for the last 14 days, today and tomorrow (once published). The `update-live-prices` workflow refreshes them every day from hvakosterstrommen.no and energy-charts.info (Fraunhofer ISE, CC BY 4.0).

Your own history works too: any CSV with `timestamp_utc,price_eur_mwh` rows.

```bash
lightshift backtest --prices my_prices.csv --label "NL, Jan 2026" --chart backtest.png
```

## Configuration

Everything lives in one YAML file. See [`config/example.yaml`](config/example.yaml) for all options.

```yaml
schedule:
  resolution_minutes: 60
  room_dark_hours: 6
  min_light_block_minutes: 60
  min_dark_gap_minutes: 60
  max_light_blocks: 1            # 1 = continuous light per zone; up to 3 allows splitting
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
  - { id: zone_a, name: Lettuce A, photoperiod_hours: 16, ppfd: 250, area_m2: 60, relay: R1 }
  - { id: zone_b, name: Lettuce B, photoperiod_hours: 16, dli: 14.4, area_m2: 60, relay: R2 }   # dli instead of ppfd
```

Infeasible combinations (for example a shift covering the whole day, or a photoperiod that cannot fit next to the dark period once buffers are counted) fail loudly with an explanation instead of returning a silently degraded plan.

## Output and controller sync

`lightshift plan` writes a JSON document ([full example](docs/example_schedule.json)) with the per-slot pattern, buffered on/off intervals, a time-ordered relay event list, delivered photoperiod, energy and cost per group, and the comparison with the fixed schedule:

```json
{
  "schema": "lightshift.schedule/v1",
  "date": "2026-01-15",
  "blackout": { "start": "2026-01-15T16:00+01:00", "end": "2026-01-15T22:00+01:00", "wraps_midnight": false },
  "events": [
    { "at": "2026-01-15T13:58+01:00", "group": "zone_c", "relay": "R3", "state": "off" },
    { "at": "2026-01-15T14:58+01:00", "group": "zone_a", "relay": "R1", "state": "off" }
  ],
  "totals": { "cost_eur": 12.9926, "baseline_cost_eur": 13.2218, "savings_pct": 1.73 }
}
```

With `--sync firebase` the same document is written to a Firebase Realtime Database at `<firebase.path>/<date>`, where relay controllers can subscribe to it (`pip install -e ".[firebase]"`, credentials via `GOOGLE_APPLICATION_CREDENTIALS`). `--sync mock` exercises the same path in memory, which is also what the tests use.

A typical deployment runs `lightshift plan --source entsoe --sync firebase` once a day after the day-ahead auction results are published.

## Project layout

```
src/lightshift/
  prices.py      ENTSO-E, hvakosterstrommen, energy-charts and EPİAŞ clients, CSV, resampling, DST-aware day slicing
  optimizer.py   exact single-group DP (blocks, gaps, buffers, forced slots)
  scheduler.py   stage 1 blackout, stage 2 shedding, staff repair, dimming LP, fixed baseline
  export.py      JSON document and relay events
  sync.py        Firebase and in-memory sinks
  backtest.py    day-by-day comparison with the fixed schedule
  plot.py        charts
  cli.py         lightshift plan / lightshift backtest
config/          example configuration
data/            real NO4 price history, live windows (data/live), synthetic test prices
docs/            project page (index.html + lightshift.js, a browser port checked against Python), charts
tests/           pytest suite, including DP vs brute force
```

## Limitations and next steps

* Each day is planned on its own as a periodic 24 h pattern. The blackout and all constraints hold within every calendar day; the seam between two consecutive plans at midnight is not co-optimized.
* Dimming assumes power is linear in PPFD at constant efficacy. Real drivers are slightly more efficient at lower current, which would favour dimming further, but this is not modelled.
* HVAC load moves with lighting (less heat when lights are off). Coupling the schedule with climate control, especially temperature and VPD at rack level, is where I would take this next.
* Grid tariffs and capacity charges are not modelled yet; only the spot price is.

## Background

I'm Yasar Ates, MSc Biosystems Engineering (Wageningen University & Research), now a Product Engineer at the Jan IngenHousz Institute working on a low-cost gas analyzer. During my MSc internship at GROWY my project focused on the vertical distribution of temperature and VPD across the growing levels; lighting is the largest energy load in that picture, so price-aware lighting stayed on my list. I built this scheduler independently afterwards. The two-stage structure, synchronized blackout followed by selective peak shedding, follows the approach GFN R&D AS has described publicly for their facility in Northern Norway.

Feedback and ideas from growers and engineers are very welcome: open an issue.

## License

[MIT](LICENSE)
