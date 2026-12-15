// Position-size math shared by the risk planner (pure functions).
const MIN_LOT = 0.01;
const LOT_STEP = 0.01;
export const DAILY_LOSS_LIMIT_PCT = 3;
export const MIN_RR = 1.5;

export function pipSizeFor(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s === "XAUUSD") return 0.01;
  return s.endsWith("JPY") ? 0.01 : 0.0001;
}

export function priceDecimals(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s === "XAUUSD") return 2;
  return s.endsWith("JPY") ? 3 : 5;
}

export function money(v) {
  if (v == null || !Number.isFinite(v)) return "—";
  return `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** Pure position math, exported for tests. */
export function planPosition({ balance, riskPct, slPips, rr, pipValuePerLot }) {
  const riskBudget = (balance * riskPct) / 100;
  const perLotLoss = slPips * pipValuePerLot;
  const exactLot = perLotLoss > 0 ? riskBudget / perLotLoss : 0;
  const lot = Math.floor(exactLot / LOT_STEP + 1e-9) * LOT_STEP;
  const tooSmall = lot < MIN_LOT;
  const usedLot = tooSmall ? 0 : Number(lot.toFixed(2));
  const riskUsd = usedLot * perLotLoss;
  const tpPips = slPips * rr;
  const profitUsd = usedLot * tpPips * pipValuePerLot;
  return {
    riskBudget,
    lot: usedLot,
    tooSmall,
    minLotRisk: MIN_LOT * perLotLoss,
    riskUsd,
    tpPips,
    profitUsd,
    riskPctActual: balance > 0 ? (riskUsd / balance) * 100 : 0,
    profitPct: balance > 0 ? (profitUsd / balance) * 100 : 0,
  };
}

