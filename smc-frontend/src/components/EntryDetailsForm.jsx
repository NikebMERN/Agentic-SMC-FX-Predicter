import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client.js";
import { money, planPosition, priceDecimals } from "../utils/riskMath.js";

/** After "I entered": which lot / stop / target the user really used, and their wallet size.
 * The paper wallet, Performance charts and calculations use exactly these numbers. */
export default function EntryDetailsForm({ reviewId, busy, onConfirm, onCancel }) {
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState("");
  const [levels, setLevels] = useState("ai");
  const [balance, setBalance] = useState("");
  const [own, setOwn] = useState({ lot_size: "", entry: "", stop_loss: "", take_profit: "" });

  useEffect(() => {
    let cancelled = false;
    api(`/my/reviews/${reviewId}/entry-plan`)
      .then((p) => {
        if (cancelled) return;
        setPlan(p);
        setBalance(p.balance ? String(p.balance) : localStorage.getItem("walletBalance") || "");
        setOwn({
          lot_size: p.suggested?.lot_size != null ? String(p.suggested.lot_size) : "",
          entry: p.entry ?? "",
          stop_loss: p.stop_loss ?? "",
          take_profit: p.take_profit ?? "",
        });
      })
      .catch((e) => !cancelled && setError(e.message));
    return () => { cancelled = true; };
  }, [reviewId]);

  const hasLevels = plan && plan.side && plan.entry && plan.stop_loss && plan.take_profit && plan.pip_value_per_lot_usd;
  const dec = priceDecimals(plan?.symbol);
  const bal = Number(balance) > 0 ? Number(balance) : 0;

  const ours = useMemo(() => {
    if (!hasLevels || !bal) return null;
    const slPips = Math.abs(plan.entry - plan.stop_loss) / plan.pip_size;
    const tpPips = Math.abs(plan.take_profit - plan.entry) / plan.pip_size;
    const p = planPosition({ balance: bal, riskPct: Number(plan.risk_pct) || 1, slPips, rr: tpPips / slPips, pipValuePerLot: plan.pip_value_per_lot_usd });
    return { lot: p.tooSmall ? 0.01 : p.lot, slPips, tpPips, tooSmall: p.tooSmall };
  }, [hasLevels, bal, plan]);

  const mine = useMemo(() => {
    if (!hasLevels) return null;
    const lot = Number(own.lot_size), e = Number(own.entry), sl = Number(own.stop_loss), tp = Number(own.take_profit);
    if (!(lot > 0 && e > 0 && sl > 0 && tp > 0)) return null;
    const buy = plan.side === "BUY";
    const wrongSide = buy ? !(sl < e && e < tp) : !(tp < e && e < sl);
    const risk = (lot * Math.abs(e - sl)) / plan.pip_size * plan.pip_value_per_lot_usd;
    const reward = (lot * Math.abs(tp - e)) / plan.pip_size * plan.pip_value_per_lot_usd;
    return { risk, reward, wrongSide, rr: Math.abs(tp - e) / Math.abs(e - sl) };
  }, [hasLevels, own, plan]);

  if (error) return <p className="mt-2 text-xs text-red-300">{error}</p>;
  if (!plan) return <p className="mt-2 text-xs text-slate-400">Loading your trade details…</p>;

  const field = "w-full rounded border border-slate-600 bg-slate-900 px-2 py-1 text-sm";
  const oursRisk = ours && (ours.lot * ours.slPips * plan.pip_value_per_lot_usd);
  const oursReward = ours && (ours.lot * ours.tpPips * plan.pip_value_per_lot_usd);
  const canSubmit = bal > 0 && (!hasLevels || levels === "ai" || (mine && !mine.wrongSide));

  function confirm() {
    if (!hasLevels) return onConfirm(bal ? { balance: bal } : null);
    const details = { balance: bal, levels };
    if (levels === "own") Object.assign(details, Object.fromEntries(Object.entries(own).map(([k, v]) => [k, Number(v)])));
    localStorage.setItem("walletBalance", String(bal));
    onConfirm(details);
  }

  return (
    <div className="mt-2 rounded-md border border-sky-700/60 bg-slate-950/80 p-3 text-xs text-slate-200">
      <p className="text-sm font-semibold text-sky-200">Your trade {plan.symbol} {plan.side}</p>
      <p className="mt-0.5 text-slate-400">Your wallet and Performance page use these numbers.</p>

      <label className="mt-3 block">
        <span className="text-slate-400">Wallet size (account balance) $</span>
        <input type="number" min="1" step="any" value={balance} onChange={(e) => setBalance(e.target.value)} className={`${field} mt-1 max-w-[12rem]`} />
      </label>

      {hasLevels ? (
        <>
          <p className="mt-3 text-slate-400">Which lot, stop loss and take profit did you use?</p>
          <div className="mt-1 flex flex-wrap gap-2">
            {[["ai", "SmartFlow's lot, SL and TP"], ["own", "My own"]].map(([v, l]) => (
              <button key={v} type="button" onClick={() => setLevels(v)}
                className={`rounded border px-3 py-1.5 ${levels === v ? "border-sky-500 bg-sky-600/20 text-sky-100" : "border-slate-600 text-slate-300 hover:bg-slate-800"}`}>
                {l}
              </button>
            ))}
          </div>

          {levels === "ai" ? (
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Box label="Lot size" value={ours ? ours.lot.toFixed(2) : "—"} />
              <Box label="Entry" value={Number(plan.entry).toFixed(dec)} />
              <Box label="Stop loss" value={Number(plan.stop_loss).toFixed(dec)} tone="text-red-300" />
              <Box label="Take profit" value={Number(plan.take_profit).toFixed(dec)} tone="text-green-300" />
              <Box label="Loss if SL hit" value={ours ? money(oursRisk) : "—"} tone="text-red-300" />
              <Box label="Profit if TP hit" value={ours ? money(oursReward) : "—"} tone="text-green-300" />
              <Box label="Risk" value={`${Number(plan.risk_pct || 1).toFixed(2)}%`} />
              {ours?.tooSmall && <p className="col-span-full text-amber-300">⚠ The smallest lot (0.01) risks more than {plan.risk_pct}% of this wallet.</p>}
            </div>
          ) : (
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
              {[["lot_size", "Lot size", "0.01"], ["entry", "Entry price", "any"], ["stop_loss", "Stop loss", "any"], ["take_profit", "Take profit", "any"]].map(([k, l, step]) => (
                <label key={k} className="block">
                  <span className="text-slate-400">{l}</span>
                  <input type="number" step={step} min="0" value={own[k]} onChange={(e) => setOwn((o) => ({ ...o, [k]: e.target.value }))} className={`${field} mt-1`} />
                </label>
              ))}
              {mine && !mine.wrongSide && (
                <>
                  <Box label="Loss if SL hit" value={money(mine.risk)} tone="text-red-300" sub={bal ? `${((mine.risk / bal) * 100).toFixed(2)}% of wallet` : ""} />
                  <Box label="Profit if TP hit" value={money(mine.reward)} tone="text-green-300" sub={`1 : ${mine.rr.toFixed(2)}`} />
                </>
              )}
              {mine?.wrongSide && (
                <p className="col-span-full text-amber-300">
                  ⚠ For a {plan.side} the stop loss must be {plan.side === "BUY" ? "below" : "above"} the entry and the take profit {plan.side === "BUY" ? "above" : "below"} it.
                </p>
              )}
              {mine && !mine.wrongSide && bal > 0 && mine.risk / bal > 0.05 && (
                <p className="col-span-full text-amber-300">⚠ This trade risks more than 5% of your wallet.</p>
              )}
            </div>
          )}
        </>
      ) : (
        <p className="mt-3 text-amber-300">This signal has no stop and target, so it is recorded without a wallet trade.</p>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" disabled={busy || !canSubmit} onClick={confirm}
          className="rounded bg-green-700 px-3 py-1.5 font-medium text-white hover:bg-green-600 disabled:opacity-50">
          {busy ? "Saving…" : "Save my trade"}
        </button>
        <button type="button" onClick={onCancel} className="rounded border border-slate-500 px-3 py-1.5 text-slate-200 hover:bg-slate-800">Cancel</button>
        {!bal && <span className="self-center text-amber-300">Enter your wallet size.</span>}
      </div>
    </div>
  );
}

function Box({ label, value, tone = "text-slate-100", sub }) {
  return (
    <div className="rounded bg-slate-900 p-2">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className={`font-semibold ${tone}`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-500">{sub}</div>}
    </div>
  );
}
