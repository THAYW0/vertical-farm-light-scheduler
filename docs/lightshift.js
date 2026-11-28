/*
 * lightshift.js: browser port of the Python scheduler (src/lightshift), hourly or
 * sub-hourly slots. Same two stages, same DP, same tie-breaking, so it returns
 * the same plans as the Python package (checked by scripts/check_js_port.mjs).
 */
(function (root) {
  "use strict";

  const r9 = (x) => Math.round(x * 1e9) / 1e9;

  /** Exact single-group placement by dynamic programming. Returns null if infeasible. */
  function solveGroup(prices, powerKw, slotMin, targetMin, o) {
    const n = prices.length;
    const minOn = o.minOn ?? 1, minOff = o.minOff ?? 1, maxBlocks = o.maxBlocks ?? 3;
    const buf = o.buffer ?? 0, cyclic = !!o.cyclic;
    const fOff = o.forcedOff || new Set(), fOn = o.forcedOn || new Set();
    for (const i of fOn) if (fOff.has(i)) return null;
    const slotCost = prices.map((p) => (p * powerKw * (slotMin / 60)) / 1000);
    const maxOn = Math.min(n, Math.ceil((targetMin + 2 * maxBlocks * buf) / slotMin) + 1);
    const runCap = Math.max(minOn, minOff, 1);
    // state = [onCount, blocks, firstOn, cur, run]; key string -> {c, s, p}
    const layers = [];
    const first = new Map();
    for (const a of [0, 1]) {
      if ((a && fOff.has(0)) || (!a && fOn.has(0))) continue;
      const s = [a, a, a, a, 1];
      first.set(s.join(","), { c: a ? slotCost[0] : 0, s, p: null });
    }
    layers.push(first);
    for (let i = 1; i < n; i++) {
      const nxt = new Map();
      const allowed = fOff.has(i) ? [0] : fOn.has(i) ? [1] : [0, 1];
      for (const [key, e] of layers[i - 1]) {
        const [on, blocks, firstOn, cur, run] = e.s;
        for (const a of allowed) {
          let nb, nrun;
          if (a === cur) { nb = blocks; nrun = Math.min(run + 1, runCap); }
          else if (a === 1) {
            if (blocks > 0 && run < minOff) continue;
            if (blocks + 1 > maxBlocks) continue;
            nb = blocks + 1; nrun = 1;
          } else {
            if (run < minOn) continue;
            nb = blocks; nrun = 1;
          }
          const non = on + a;
          if (non > maxOn) continue;
          const s = [non, nb, firstOn, a, nrun], k = s.join(",");
          const c = e.c + (a ? slotCost[i] : 0);
          const prev = nxt.get(k);
          if (!prev || c < prev.c - 1e-12) nxt.set(k, { c, s, p: key });
        }
      }
      layers.push(nxt);
    }
    let best = null, bestRank = null;
    for (const [key, e] of layers[n - 1]) {
      const [on, blocks, firstOn, cur, run] = e.s;
      if (cur === 1 && run < minOn) continue;
      const sw = 2 * blocks - firstOn - (cur === 1 ? 1 : 0) + (cyclic && firstOn !== cur ? 1 : 0);
      const delivered = on * slotMin - buf * sw;
      if (delivered < targetMin || delivered - slotMin >= targetMin) continue;
      const rank = [r9(e.c), blocks, on];
      if (!bestRank || rank[0] < bestRank[0] || (rank[0] === bestRank[0] &&
          (rank[1] < bestRank[1] || (rank[1] === bestRank[1] && rank[2] < bestRank[2])))) {
        best = key; bestRank = rank;
      }
    }
    if (best === null) return null;
    const out = new Array(n).fill(0);
    let k = best;
    for (let i = n - 1; i >= 0; i--) { const e = layers[i].get(k); out[i] = e.s[3]; k = e.p; }
    const e = layers[n - 1].get(best);
    const [on, blocks, firstOn, cur] = e.s;
    const sw = 2 * blocks - firstOn - (cur === 1 ? 1 : 0) + (cyclic && firstOn !== cur ? 1 : 0);
    return { on: out, cost: e.c, delivered: on * slotMin - buf * sw, blocks, switches: sw };
  }

  const toMin = (hhmm) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };

  function covers(shift, t) {
    const s = toMin(shift.start), e = toMin(shift.end);
    return s <= e ? s <= t && t < e : t >= s || t < e;
  }

  /** Slot is in a shift if its first or last minute is. Labels are local "HH:MM". */
  function shiftMask(labels, slotMin, shifts) {
    return labels.map((lab) => {
      const t = toMin(lab), t2 = (t + slotMin - 1) % 1440;
      return shifts.some((s) => covers(s, t) || covers(s, t2)) ? 1 : 0;
    });
  }

  function blackoutCandidates(n, slotMin, darkHours, marginMin, mask) {
    const d = Math.round((darkHours * 60) / slotMin), m = Math.ceil(marginMin / slotMin);
    const blocked = new Array(n).fill(false);
    mask.forEach((v, i) => { if (v) for (let j = Math.max(0, i - m); j < Math.min(n, i + m + 1); j++) blocked[j] = true; });
    const out = [];
    for (let i = 0; i < n; i++) {
      let ok = true;
      for (let k = 0; k < d; k++) if (blocked[(i + k) % n]) { ok = false; break; }
      if (ok) out.push([i, i + d]);
    }
    return out;
  }

  function selectMaxPrice(prices, cands) {
    const n = prices.length;
    let best = null, bestSum = -Infinity;
    for (const w of cands) {
      let s = 0; for (let i = w[0]; i < w[1]; i++) s += prices[i % n];
      s = r9(s);
      if (s > bestSum) { bestSum = s; best = w; } // strict: earliest start wins ties
    }
    return best;
  }

  function groupResult(g, on, delivered, prices, slotMin) {
    const h = slotMin / 60;
    let p = 0, lit = 0;
    on.forEach((v, i) => { if (v) { p += prices[i]; lit++; } });
    return { id: g.id, on, delivered, energy: lit * h * g.power_kw, cost: (p * g.power_kw * h) / 1000 };
  }

  function shedPeaks(cfg, prices, mask, blackout) {
    const n = prices.length, s = cfg.schedule, res = s.resolution_minutes;
    const r = blackout[0];
    const rp = prices.slice(r).concat(prices.slice(0, r));
    const rm = mask.slice(r).concat(mask.slice(0, r));
    const forcedOff = new Set(Array.from({ length: blackout[1] - blackout[0] }, (_, i) => i));
    const forcedOn = {}; cfg.groups.forEach((g) => (forcedOn[g.id] = new Set()));
    const solve = (g, fon) => solveGroup(rp, g.power_kw, res, Math.round(g.photoperiod_hours * 60) - s.photoperiod_tolerance_minutes, {
      minOn: Math.round(s.min_light_block_minutes / res), minOff: Math.round(s.min_dark_gap_minutes / res),
      maxBlocks: g.priority ? 1 : s.max_light_blocks, buffer: s.switch_buffer_minutes,
      forcedOff, forcedOn: fon, cyclic: true,
    });
    const sols = {};
    for (const g of cfg.groups) {
      const sol = solve(g, forcedOn[g.id]);
      if (!sol) throw new Error(`${g.name}: a ${g.photoperiod_hours} h photoperiod does not fit next to the ${s.room_dark_hours} h dark period with these rules.`);
      sols[g.id] = sol;
    }
    const need = cfg.staff.shifts.length ? cfg.staff.min_lit_groups : 0;
    for (let iter = 0; iter <= n * cfg.groups.length; iter++) {
      const lit = Array.from({ length: n }, (_, i) => cfg.groups.reduce((a, g) => a + sols[g.id].on[i], 0));
      const def = []; for (let i = 0; i < n; i++) if (rm[i] && lit[i] < need) def.push(i);
      if (!def.length) break;
      const slot = def[0];
      let best = null;
      cfg.groups.forEach((g, order) => {
        if (sols[g.id].on[slot]) return;
        const fon = new Set(forcedOn[g.id]); fon.add(slot);
        const cand = solve(g, fon);
        if (!cand) return;
        const rank = [r9(cand.cost - sols[g.id].cost), g.priority ? 1 : 0, order];
        if (!best || rank[0] < best.rank[0] || (rank[0] === best.rank[0] &&
            (rank[1] < best.rank[1] || (rank[1] === best.rank[1] && rank[2] < best.rank[2])))) {
          best = { rank, g, cand, fon };
        }
      });
      if (!best) throw new Error(`Cannot keep ${need} zone(s) lit for staff in every shift hour without breaking the other rules.`);
      forcedOn[best.g.id] = best.fon; sols[best.g.id] = best.cand;
    }
    const plans = cfg.groups.map((g) => {
      const sol = sols[g.id];
      const on = Array.from({ length: n }, (_, i) => sol.on[(i - r + n) % n]);
      return groupResult(g, on, sol.delivered, prices, res);
    });
    if (s.intensity_mode === "dimming") return plans.map((p, k) => dimmed(cfg.groups[k], p, prices, res, s.ppfd_ramp_per_hour));
    return plans;
  }

  /** Keep the daily light integral; push PPFD up in the cheapest lit slots (exact LP optimum). */
  function dimByPrice(g, on, prices, slotMin, rampPerHour) {
    const h = slotMin / 60, n = on.length, lit = [];
    on.forEach((v, i) => { if (v) lit.push(i); });
    const need = g.ppfd * g.photoperiod_hours, lo = g.ppfd_min, hi = g.ppfd_max;
    if (lo * h * lit.length > need + 1e-9) throw new Error(`${g.name}: minimum PPFD ${lo} already exceeds the daily light target.`);
    if (hi * h * lit.length < need - 1e-9) throw new Error(`${g.name}: maximum PPFD ${hi} cannot reach the daily light target.`);
    const out = new Array(n).fill(0);
    lit.forEach((i) => (out[i] = lo));
    let remaining = need - lo * h * lit.length;
    const order = lit.slice().sort((a, b) => prices[a] - prices[b] || a - b);
    for (const i of order) {
      if (remaining <= 0) break;
      const add = Math.min((hi - lo) * h, remaining);
      out[i] = lo + add / h;
      remaining -= add;
    }
    if (rampPerHour == null || !lit.length) return out;
    const r = rampPerHour * h;
    const pairs = lit.filter((i) => on[(i + 1) % n] && (i + 1) % n !== i).map((i) => [i, (i + 1) % n]);
    if (pairs.every(([a, b]) => Math.abs(out[a] - out[b]) <= r + 1e-9)) return out;
    const pos = {};
    lit.forEach((i, k) => (pos[i] = k));
    const x = rampLp(lit.map((i) => prices[i]), hi - lo, pairs.map(([a, b]) => [pos[a], pos[b]]), r, need / h - lo * lit.length);
    lit.forEach((i, k) => (out[i] = lo + x[k]));
    return out;
  }

  /** Same dense two-phase simplex (Bland's rule) as scheduler._ramp_lp, step for step. */
  function rampLp(c, upper, pairs, r, total) {
    const m = c.length, rows = [];
    for (let k = 0; k < m; k++) rows.push([Array.from({ length: m }, (_, j) => (j === k ? 1 : 0)), upper]);
    for (const [a, b] of pairs) {
      for (const [s1, s2] of [[a, b], [b, a]]) {
        const coef = new Array(m).fill(0);
        coef[s1] += 1; coef[s2] -= 1;
        rows.push([coef, r]);
      }
    }
    const ns = rows.length, ncol = m + ns + 1, eps = 1e-9;
    const tab = rows.map(([coef, rhs], k) => {
      const row = coef.concat(new Array(ns).fill(0), [0, rhs]);
      row[m + k] = 1;
      return row;
    });
    tab.push(new Array(m).fill(1).concat(new Array(ns).fill(0), [1, total]));
    const basis = Array.from({ length: ns }, (_, k) => m + k).concat([m + ns]);
    const pivot = (i0, j0) => {
      const p = tab[i0][j0];
      tab[i0] = tab[i0].map((v) => v / p);
      for (let i = 0; i < tab.length; i++) {
        if (i === i0) continue;
        const f = tab[i][j0];
        if (f !== 0) tab[i] = tab[i].map((v, j) => v - f * tab[i0][j]);
      }
      basis[i0] = j0;
    };
    const solve = (cost, allowed) => {
      for (;;) {
        let enter = -1;
        for (let j = 0; j < ncol; j++) {
          if (!allowed[j]) continue;
          let d = cost[j];
          for (let i = 0; i < tab.length; i++) d -= cost[basis[i]] * tab[i][j];
          if (d < -eps) { enter = j; break; }
        }
        if (enter < 0) return;
        let leave = -1, best = 0;
        for (let i = 0; i < tab.length; i++) {
          const a = tab[i][enter];
          if (a > eps) {
            const ratio = tab[i][tab[i].length - 1] / a;
            if (leave < 0 || ratio < best - eps || (Math.abs(ratio - best) <= eps && basis[i] < basis[leave])) { leave = i; best = ratio; }
          }
        }
        if (leave < 0) throw new Error("Dimming program is unbounded.");
        pivot(leave, enter);
      }
    };
    const phase1 = new Array(ncol).fill(0);
    phase1[ncol - 1] = 1;
    solve(phase1, new Array(ncol).fill(true));
    for (let i = 0; i < tab.length; i++) {
      if (basis[i] === ncol - 1) {
        for (let j = 0; j < ncol - 1; j++) if (Math.abs(tab[i][j]) > eps) { pivot(i, j); break; }
      }
    }
    solve(c.concat(new Array(ns + 1).fill(0)), new Array(ncol - 1).fill(true).concat([false]));
    const x = new Array(m).fill(0);
    basis.forEach((j, i) => { if (j < m) x[j] = tab[i][tab[i].length - 1]; });
    return x.map((v) => Math.min(Math.max(v, 0), upper));
  }

  function dimmed(g, plan, prices, slotMin, rampPerHour) {
    const h = slotMin / 60, ppfd = dimByPrice(g, plan.on, prices, slotMin, rampPerHour), kwPer = g.power_kw / g.ppfd;
    const energy = ppfd.map((q) => kwPer * q * h);
    let e = 0, c = 0;
    energy.forEach((x, i) => { e += x; c += (prices[i] * x) / 1000; });
    return Object.assign({}, plan, { ppfd, energy: e, cost: c });
  }

  /** P = PPFD x area / (efficacy x utilization), same formula as the Python config. */
  function powerKw(lighting, ppfd, area) {
    return (ppfd * area) / (lighting.led_efficacy_umol_per_j * lighting.canopy_utilization) / 1000;
  }

  function withPower(cfg) {
    const L = cfg.lighting || { led_efficacy_umol_per_j: 2.8, canopy_utilization: 0.9 };
    if (!(L.led_efficacy_umol_per_j > 0)) throw new Error("LED efficacy must be above 0 umol/J.");
    if (!(L.canopy_utilization > 0 && L.canopy_utilization <= 1)) throw new Error("Canopy utilization must be between 0 and 1.");
    for (const g of cfg.groups) {
      if (g.ppfd != null && g.area_m2 != null) {
        if (!(g.ppfd > 0) || !(g.area_m2 > 0)) throw new Error(`${g.name}: PPFD and area must be above 0.`);
        g.power_kw = powerKw(L, g.ppfd, g.area_m2);
      }
    }
    return cfg;
  }

  function validate(cfg) {
    withPower(cfg);
    const s = cfg.schedule;
    if (!cfg.groups.length) throw new Error("Add at least one lighting group.");
    if (s.ppfd_ramp_per_hour != null && !(s.ppfd_ramp_per_hour > 0)) throw new Error("Max PPFD change per hour must be above 0.");
    if (s.intensity_mode === "dimming") {
      for (const g of cfg.groups) {
        if (!(g.ppfd > 0) || g.ppfd_min == null || g.ppfd_max == null) throw new Error(`${g.name}: dimming needs a target, minimum and maximum PPFD.`);
        if (!(0 <= g.ppfd_min && g.ppfd_min <= g.ppfd && g.ppfd <= g.ppfd_max)) throw new Error(`${g.name}: PPFD range must satisfy min ≤ target ≤ max.`);
      }
    }
    for (const g of cfg.groups) {
      if (!(g.photoperiod_hours > 0)) throw new Error(`${g.name}: photoperiod must be above 0 h.`);
      if (g.photoperiod_hours + s.room_dark_hours > 24) throw new Error(`${g.name}: ${g.photoperiod_hours} h photoperiod plus ${s.room_dark_hours} h room-wide dark period exceeds 24 h.`);
      if (!(g.power_kw >= 0)) throw new Error(`${g.name}: power must be 0 kW or more.`);
    }
    if (cfg.staff.min_lit_groups > cfg.groups.length) throw new Error("More zones required for staff than there are zones.");
  }

  /** Optimized plan for one day. day = {prices, labels}. */
  function planDay(cfg, day) {
    validate(cfg);
    const res = cfg.schedule.resolution_minutes, prices = day.prices, n = prices.length;
    const mask = shiftMask(day.labels, res, cfg.staff.shifts);
    const cands = blackoutCandidates(n, res, cfg.schedule.room_dark_hours, cfg.schedule.blackout_shift_margin_minutes, mask);
    if (!cands.length) throw new Error(`No ${cfg.schedule.room_dark_hours} h room-wide dark window fits outside working hours.`);
    let blackout, groups;
    if (cfg.schedule.blackout_selection === "exact") {
      let best = null;
      for (const w of cands) {
        try {
          const gp = shedPeaks(cfg, prices, mask, w), c = r9(gp.reduce((a, g) => a + g.cost, 0));
          if (!best || c < best.c) best = { c, w, gp };
        } catch (e) { /* infeasible window */ }
      }
      if (!best) throw new Error("No blackout window admits a feasible schedule.");
      blackout = best.w; groups = best.gp;
    } else {
      blackout = selectMaxPrice(prices, cands);
      groups = shedPeaks(cfg, prices, mask, blackout);
    }
    const dark = []; for (let i = blackout[0]; i < blackout[1]; i++) dark.push(i % n);
    return finish(cfg, day, groups, mask, dark.sort((a, b) => a - b), blackout);
  }

  /** Baseline: every group on for its photoperiod from lights_on, wrapping midnight. */
  function planFixed(cfg, day, lightsOn) {
    withPower(cfg);
    const res = cfg.schedule.resolution_minutes, n = day.prices.length;
    const mask = shiftMask(day.labels, res, cfg.staff.shifts);
    const t = toMin(lightsOn || cfg.schedule.baseline_lights_on);
    let i0 = day.labels.findIndex((l) => toMin(l) >= t); if (i0 < 0) i0 = n - 1;
    const groups = cfg.groups.map((g) => {
      const k = Math.ceil(Math.round(g.photoperiod_hours * 60) / res), on = new Array(n).fill(0);
      for (let j = 0; j < k; j++) on[(i0 + j) % n] = 1;
      return groupResult(g, on, k * res, day.prices, res);
    });
    return finish(cfg, day, groups, mask, [], null);
  }

  function finish(cfg, day, groups, mask, dark, blackout) {
    const n = day.prices.length;
    let switches = 0;
    groups.forEach((g) => { for (let i = 0; i < n; i++) if (g.on[i] !== g.on[(i - 1 + n) % n]) switches++; });
    return {
      groups, shift: mask, blackout: dark, blackoutWindow: blackout, switches,
      cost: groups.reduce((a, g) => a + g.cost, 0), energy: groups.reduce((a, g) => a + g.energy, 0),
    };
  }

  const api = { powerKw, solveGroup, shiftMask, blackoutCandidates, planDay, planFixed };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Lightshift = api;
})(typeof window !== "undefined" ? window : globalThis);
