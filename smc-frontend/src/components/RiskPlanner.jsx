import { useEffect, useMemo, useState } from "react";
import { DAILY_LOSS_LIMIT_PCT, MIN_RR, money, planPosition, pipSizeFor, priceDecimals } from "../utils/riskMath.js";

function Slider({ label, value, min, max, step, onChange, display, hint }) {
  return (
    <label className="block">
      <div className="mb-1 flex items-baseline justify-between text-xs text-slate-400">
        <span>{label}</span>
        <span className="font-semibold text-slate-100">{display}</span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="w-full accent-sky-500"
      />
      {hint && <div className="mt-0.5 text-[11px] text-slate-500">{hint}</div>}
    </label>
  );
}

/**
 * Real-time lot / risk planner.
 * Props: symbol, entry, side ("BUY"|"SELL"), aiSlPips, aiTpPips, pipValuePerLot,
 * approximatePipValue, spreadPips, balance, onBalanceChange, initialRiskPct, onSaveBalance
 */
export default function RiskPlanner({
  symbol,
  entry,
  side,
  aiSlPips,
  aiTpPips,
  pipValuePerLot,
  approximatePipValue,
  spreadPips,
  balance,
  onBalanceChange,
  initialRiskPct = 1,
  onSaveBalance,
  saveState,
}) {
  const aiRR = aiSlPips > 0 && aiTpPips > 0 ? aiTpPips / aiSlPips : 2;
  const [riskPct, setRiskPct] = useState(initialRiskPct);
  const [slPips, setSlPips] = useState(aiSlPips || 10);
  const [rr, setRr] = useState(Number(aiRR.toFixed(1)));

  // New signal → reset to the AI's levels.
  useEffect(() => {
    setSlPips(Number((aiSlPips || 10).toFixed(1)));
    setRr(Number((aiSlPips > 0 && aiTpPips > 0 ? aiTpPips / aiSlPips : 2).toFixed(1)));
  }, [aiSlPips, aiTpPips, entry]);
  useEffect(() => setRiskPct(initialRiskPct), [initialRiskPct]);

  const bal = Number(balance) > 0 ? Number(balance) : 0;
  const pipValue = Number(pipValuePerLot) > 0 ? Number(pipValuePerLot) : 10;
  const plan = useMemo(
    () => planPosition({ balance: bal, riskPct, slPips, rr, pipValuePerLot: pipValue }),
    [bal, riskPct, slPips, rr, pipValue],
  );

  const pip = pipSizeFor(symbol);
  const dec = priceDecimals(symbol);
  const isBuy = side === "BUY";
  const slPrice = entry != null ? entry + (isBuy ? -1 : 1) * slPips * pip : null;
  const tpPrice = entry != null ? entry + (isBuy ? 1 : -1) * plan.tpPips * pip : null;
  const slMax = Math.max(60, Math.ceil((aiSlPips || 10) * 3));
  const slMin = Math.max(1, Math.ceil((spreadPips || 0.8) * 2));
  const changedFromAi = Math.abs(slPips - (aiSlPips || 0)) > 0.05 || Math.abs(rr - aiRR) > 0.05;

  const warnings = [];
  if (!bal) warnings.push("Enter your wallet balance to size the trade.");
  if (bal && plan.tooSmall) {
    warnings.push(
      `NO TRADE at this risk: the smallest lot (0.01) would risk ${money(plan.minLotRisk)}, ` +
        `more than your ${money(plan.riskBudget)} budget. Raise risk, tighten the stop, or skip.`,
    );
  }
  if (riskPct > DAILY_LOSS_LIMIT_PCT) {
    warnings.push(`One loss would exceed the ${DAILY_LOSS_LIMIT_PCT}% daily loss limit.`);
  }
  if (rr < MIN_RR) warnings.push(`Reward:risk below the ${MIN_RR} minimum — the edge needs a bigger target.`);
  if (spreadPips && slPips < spreadPips * 3) {
    warnings.push(`Stop is within ${(slPips / spreadPips).toFixed(1)}× the spread — likely to be hit by noise.`);
  }

  function setRiskDollars(v) {
    if (bal > 0 && v >= 0) setRiskPct(Math.min(10, Math.max(0.05, (v / bal) * 100)));
  }
  function setProfitDollars(v) {
    const perPip = plan.lot * pipValue;
    if (perPip > 0 && slPips > 0 && v > 0) setRr(Math.min(10, Math.max(0.5, v / perPip / slPips)));
  }

  return (
    <div className="mt-3 rounded border border-slate-700 bg-slate-950 p-3">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <span className="text-xs uppercase tracking-wide text-slate-500">Live risk planner</span>
        <div className="flex items-end gap-2">
          <label className="text-xs text-slate-400">
            Wallet $
            <input
              value={balance}
              onChange={(e) => onBalanceChange(e.target.value)}
              type="number"
              min="1"
              className="ml-1 w-28 rounded border border-slate-600 bg-slate-900 px-2 py-1 text-sm"
            />
          </label>
          {onSaveBalance && (
            <button
              type="button"
              onClick={onSaveBalance}
              disabled={saveState === "saving"}
              className="rounded bg-slate-700 px-2 py-1 text-xs text-white disabled:opacity-50"
            >
              {saveState === "saved" ? "Saved" : saveState === "saving" ? "…" : "Save wallet"}
            </button>
          )}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-3">
          <Slider
            label="Risk per trade"
            value={riskPct}
            min={0.1}
            max={5}
            step={0.05}
            onChange={setRiskPct}
            display={`${riskPct.toFixed(2)}% · ${money(plan.riskBudget)}`}
          />
          <label className="block text-xs text-slate-400">
            or risk exactly $
            <input
              type="number"
              min="0"
              step="1"
              value={Number(plan.riskBudget.toFixed(2))}
              onChange={(e) => setRiskDollars(Number(e.target.value))}
              className="ml-1 w-24 rounded border border-slate-600 bg-slate-900 px-2 py-1 text-sm"
            />
          </label>
          <Slider
            label="Stop loss distance"
            value={slPips}
            min={slMin}
            max={slMax}
            step={0.1}
            onChange={setSlPips}
            display={`${slPips.toFixed(1)} pips`}
            hint={`AI suggested ${aiSlPips ? aiSlPips.toFixed(1) : "—"} pips${spreadPips ? ` · spread ${spreadPips} pips` : ""}`}
          />
          <Slider
            label="Reward : risk"
            value={rr}
            min={0.5}
            max={5}
            step={0.1}
            onChange={setRr}
            display={`1 : ${rr.toFixed(1)} · TP ${plan.tpPips.toFixed(1)} pips`}
            hint={`AI suggested 1 : ${aiRR.toFixed(2)}`}
          />
          <label className="block text-xs text-slate-400">
            target profit $
            <input
              type="number"
              min="0"
              step="1"
              value={Number(plan.profitUsd.toFixed(2))}
              onChange={(e) => setProfitDollars(Number(e.target.value))}
              disabled={plan.lot <= 0}
              className="ml-1 w-24 rounded border border-slate-600 bg-slate-900 px-2 py-1 text-sm disabled:opacity-50"
            />
          </label>
          {changedFromAi && (
            <button
              type="button"
              onClick={() => {
                setSlPips(Number((aiSlPips || 10).toFixed(1)));
                setRr(Number(aiRR.toFixed(1)));
              }}
              className="text-xs text-sky-400 hover:underline"
            >
              Reset to AI levels
            </button>
          )}
        </div>

        <div className="grid grid-cols-2 content-start gap-2 text-sm">
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Lot size</div>
            <div className="text-lg font-semibold text-slate-100">{plan.tooSmall ? "—" : plan.lot.toFixed(2)}</div>
          </div>
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Side · entry</div>
            <div className={`font-semibold ${isBuy ? "text-green-300" : "text-red-300"}`}>
              {side} {entry != null ? entry.toFixed(dec) : "—"}
            </div>
          </div>
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Stop loss</div>
            <div className="font-semibold text-red-300">{slPrice != null ? slPrice.toFixed(dec) : "—"}</div>
          </div>
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Take profit</div>
            <div className="font-semibold text-green-300">{tpPrice != null ? tpPrice.toFixed(dec) : "—"}</div>
          </div>
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Loss if SL hit</div>
            <div className="font-semibold text-red-300">
              {money(plan.riskUsd)} <span className="text-xs text-slate-500">({plan.riskPctActual.toFixed(2)}%)</span>
            </div>
          </div>
          <div className="rounded bg-slate-900 p-2">
            <div className="text-xs text-slate-500">Profit if TP hit</div>
            <div className="font-semibold text-green-300">
              {money(plan.profitUsd)} <span className="text-xs text-slate-500">({plan.profitPct.toFixed(2)}%)</span>
            </div>
          </div>
          <div className="col-span-2 text-[11px] text-slate-500">
            Pip value {money(pipValue)} per lot{approximatePipValue ? " (approximate)" : ""}. Lots floored to 0.01.
            Estimates before spread/commission; not a guarantee.
          </div>
        </div>
      </div>

      {warnings.length > 0 && (
        <ul className="mt-3 space-y-1">
          {warnings.map((w) => (
            <li key={w} className="text-xs text-amber-300">⚠ {w}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
