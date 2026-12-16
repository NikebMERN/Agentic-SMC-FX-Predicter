/*
 * Plain-language guide for every line on the analysis chart: what the line is, where
 * price is relative to it, and what to do if price breaks it upward or downward.
 * Pure functions so the chart and tests share them.
 */

export function tradeDirection(chart) {
  const a = String(chart?.action || "").toUpperCase();
  if (a.startsWith("BUY")) return "BUY";
  if (a.startsWith("SELL")) return "SELL";
  const w = String(chart?.waiting_for?.direction || "").toUpperCase();
  return w === "BUY" || w === "SELL" ? w : null;
}

/** Every price line on the chart, with what it means and what to do on a break. */
export function buildLines(chart, layers = {}) {
  const dir = tradeDirection(chart);
  const buy = dir === "BUY";
  const sell = dir === "SELL";
  const lines = [];
  const add = (l) => l.price != null && Number.isFinite(Number(l.price)) && lines.push({ ...l, price: Number(l.price) });
  const tradeable = !chart?.action || /^(BUY|SELL)/.test(chart.action);

  for (const lv of chart?.levels || []) {
    const isPlan = ["entry", "sl", "tp"].includes(lv.kind);
    if (isPlan && (!tradeable || layers.plan === false)) continue;
    if (!isPlan && layers.liquidity === false) continue;
    if (lv.kind === "entry") {
      add({ key: "entry", kind: "entry", label: "Entry", price: lv.price,
        what: "The price the trade is entered at.",
        up: buy ? "Trade is in profit. Hold; consider moving the stop to entry (break-even) once it is 1R up."
          : sell ? "Trade is going against you. Do nothing until the stop or the target is hit; never widen the stop."
            : "Price above the entry.",
        down: sell ? "Trade is in profit. Hold; consider moving the stop to entry (break-even) once it is 1R down."
          : buy ? "Trade is going against you. Do nothing until the stop or the target is hit; never widen the stop."
            : "Price below the entry." });
    } else if (lv.kind === "sl") {
      add({ key: "sl", kind: "sl", label: "Stop loss", price: lv.price,
        what: "Where the idea is proven wrong. The trade must close here.",
        up: sell ? "STOP HIT: the sell idea failed. Exit; do not re-enter until a new analysis says so." : "Price is on the safe side of the stop.",
        down: buy ? "STOP HIT: the buy idea failed. Exit; do not re-enter until a new analysis says so." : "Price is on the safe side of the stop.",
        danger: buy ? "down" : sell ? "up" : null });
    } else if (lv.kind === "tp") {
      add({ key: "tp", kind: "tp", label: "Take profit", price: lv.price,
        what: "The target: the next liquidity price is likely to reach.",
        up: buy ? "TARGET HIT: take the profit and close the trade." : "Target not reached yet.",
        down: sell ? "TARGET HIT: take the profit and close the trade." : "Target not reached yet.",
        good: buy ? "up" : sell ? "down" : null });
    } else if (lv.kind === "liquidity") {
      const bsl = /BSL/i.test(lv.label);
      add({ key: `liq-${lv.price}`, kind: "liquidity", label: bsl ? "Buy-side liquidity (BSL)" : "Sell-side liquidity (SSL)", price: lv.price,
        what: bsl ? "Equal highs / swing high: buy stops rest above it. Price is drawn to it."
          : "Equal lows / swing low: sell stops rest below it. Price is drawn to it.",
        up: bsl ? "Buy stops taken. If the candle closes back below the line it was a sweep: a sell signal is forming. If it holds above, the up-move continues."
          : "Price moved back above. If the low was swept first and price closes back above, a buy signal is forming.",
        down: bsl ? "Price moved back below the highs. If it closes back below after poking above, that was a sweep: look for sells."
          : "Sell stops taken. If the candle closes back above the line it was a sweep: a buy signal is forming. If it holds below, the down-move continues." });
    } else if (lv.kind === "eq") {
      add({ key: "eq", kind: "eq", label: "Equilibrium (50%)", price: lv.price,
        what: "Middle of the dealing range. Above = premium (expensive), below = discount (cheap).",
        up: "Price is in premium: favour sells, avoid new buys here.",
        down: "Price is in discount: favour buys, avoid new sells here." });
    } else if (lv.kind === "session") {
      const high = /PDH/i.test(lv.label);
      add({ key: lv.label, kind: "session", label: high ? "Previous day high (PDH)" : "Previous day low (PDL)", price: lv.price,
        what: high ? "Yesterday's high: a liquidity magnet and resistance." : "Yesterday's low: a liquidity magnet and support.",
        up: high ? "Broke above yesterday's high. Wait for the candle to close: a close back below is a stop-hunt (sell sign), a close and retest above is a breakout (buy sign)."
          : "Back above yesterday's low.",
        down: high ? "Back below yesterday's high."
          : "Broke below yesterday's low. Wait for the candle to close: a close back above is a stop-hunt (buy sign), a close and retest below is a breakdown (sell sign)." });
    }
  }

  const wait = chart?.waiting_for;
  if (wait && layers.wait !== false) {
    const wbuy = wait.direction === "BUY";
    for (const [i, c] of (wait.conditions || []).entries()) {
      if (c.type === "break" && c.price != null) {
        add({ key: `wait-break-${i}`, kind: "wait", label: "Confirmation level (MSS / CHoCH)", price: c.price,
          what: c.label,
          up: wbuy ? "CONFIRMED when a candle CLOSES above it with a strong body. Re-run Analyze to get the entry." : "Moving away from the sell confirmation. Keep waiting; do not sell yet.",
          down: wbuy ? "No confirmation. Keep waiting; do not buy." : "CONFIRMED when a candle CLOSES below it with a strong body. Re-run Analyze to get the entry.",
          good: wbuy ? "up" : "down" });
      } else if (c.type === "sweep" && c.price != null) {
        add({ key: `wait-sweep-${i}`, kind: "wait", label: "Liquidity to be swept", price: c.price,
          what: c.label,
          up: wbuy ? "Sweep not done yet (price must dip below first)." : "Buy-side liquidity swept. Now wait for a strong close back down (MSS) before selling.",
          down: wbuy ? "Sell-side liquidity swept. Now wait for a strong close back up (MSS) before buying." : "Sweep not done yet (price must spike above first).",
          good: wbuy ? "down" : "up" });
      } else if (c.price != null) {
        add({ key: `wait-level-${i}`, kind: "wait", label: "Wait level", price: c.price,
          what: c.label,
          up: wbuy ? "Above the level: this condition is not met yet for a buy." : "Condition met: price reached the sell area.",
          down: wbuy ? "Condition met: price reached the buy area." : "Below the level: this condition is not met yet for a sell." });
      }
    }
    const lp = wait.limit_plan;
    if (lp?.acceptable) {
      add({ key: "limit-entry", kind: "limit", label: `Pending ${lp.order}`, price: lp.entry,
        what: "Where the pending order fills if you place it now.",
        up: wbuy ? "Price moved away; the order has not filled. Leave it until it expires." : "Order area reached: a SELL LIMIT fills here.",
        down: wbuy ? "Order area reached: a BUY LIMIT fills here." : "Price moved away; the order has not filled. Leave it until it expires." });
      add({ key: "limit-sl", kind: "sl", label: "Pending order stop", price: lp.stop_loss,
        what: "Stop for the pending order.",
        up: wbuy ? "Safe side." : "Broken before or after filling: cancel the pending order / the trade is stopped.",
        down: wbuy ? "Broken before or after filling: cancel the pending order / the trade is stopped." : "Safe side.",
        danger: wbuy ? "down" : "up" });
      add({ key: "limit-tp", kind: "tp", label: "Pending order target", price: lp.take_profit,
        what: "Target for the pending order.",
        up: wbuy ? "Reached. If the order never filled, cancel it: the move happened without you." : "Not reached.",
        down: wbuy ? "Not reached." : "Reached. If the order never filled, cancel it: the move happened without you.",
        good: wbuy ? "up" : "down" });
    }
    for (const c of wait.conditions || []) {
      if (c.type === "zone") {
        add({ key: `wait-zone-${c.low}`, kind: "zone", label: "Zone price should return to", price: wbuy ? c.high : c.low,
          what: `${c.label} (${c.low} - ${c.high})`,
          up: wbuy ? "Not in the zone yet; wait for the pullback." : "Price is in / above the zone: watch for rejection (wicks, bearish close) to sell. A close above the top cancels it.",
          down: wbuy ? "Price is in / below the zone: watch for rejection (wicks, bullish close) to buy. A close below the bottom cancels it." : "Not in the zone yet; wait for the pullback." });
      }
    }
  }
  return lines;
}

/** Side of the line: "above" | "below" | "at". */
export function sideOf(price, level, tolerance) {
  if (price == null) return null;
  if (Math.abs(price - level) <= tolerance) return "at";
  return price > level ? "above" : "below";
}

/** Status of a line now versus when the analysis was made. */
export function lineStatus(line, { refPrice, livePrice, lastClose, pip }) {
  const tol = (pip || 0.0001) * 0.5;
  const now = livePrice ?? lastClose;
  const before = sideOf(refPrice, line.price, tol);
  const current = sideOf(now, line.price, tol);
  // A break is confirmed by a closed candle, not by a wick.
  const closed = sideOf(lastClose, line.price, tol);
  let broke = null;
  if (before === "below" && closed === "above") broke = "up";
  else if (before === "above" && closed === "below") broke = "down";
  const testing = !broke && current && before && current !== before;
  const distPips = now != null ? (now - line.price) / (pip || 0.0001) : null;
  return { before, current, broke, testing, distPips };
}
