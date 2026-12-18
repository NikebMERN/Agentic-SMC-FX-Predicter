import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { confirmSpend, quotaChanged } from "./SpendConfirm.jsx";
import { api } from "../api/client.js";

const BUCKET = {
  enter_now: { label: "Enter now", cls: "border-emerald-600/70 bg-emerald-950/40 text-emerald-200" },
  pending: { label: "Place limit order", cls: "border-sky-600/70 bg-sky-950/40 text-sky-200" },
  watch: { label: "Watch", cls: "border-yellow-700/60 bg-yellow-950/20 text-yellow-200" },
  skip: { label: "No trade", cls: "border-slate-700 bg-slate-900 text-slate-400" },
  error: { label: "Failed", cls: "border-red-800 bg-red-950/30 text-red-300" },
};

function Row({ o }) {
  const b = BUCKET[o.bucket] || BUCKET.skip;
  const plan = o.limit_plan;
  const dirBuy = String(o.action).includes("BUY") || String(o.direction).toLowerCase().startsWith("bull") || plan?.order?.includes("BUY");
  return (
    <Link
      to={`/predict/${o.symbol}`}
      className={`block rounded-xl border p-3 transition hover:brightness-125 ${b.cls}`}
    >
      <div className="flex items-center justify-between">
        <span className="text-base font-bold text-white">{o.symbol}</span>
        <span className="rounded-full border border-current px-2 py-0.5 text-[10px] font-semibold uppercase">{b.label}</span>
      </div>
      {o.bucket === "enter_now" && (
        <p className="mt-1 text-sm">
          <strong className={dirBuy ? "text-green-300" : "text-red-300"}>{dirBuy ? "BUY" : "SELL"}</strong> @ {o.entry} · SL {o.stop_loss} · TP {o.take_profit}
          {o.risk_reward != null && ` · RR ${o.risk_reward}`}
        </p>
      )}
      {o.bucket === "pending" && plan && (
        <p className="mt-1 text-sm">
          <strong className={dirBuy ? "text-green-300" : "text-red-300"}>{plan.order}</strong> @ {plan.entry} · SL {plan.stop_loss} · TP {plan.take_profit} · RR {plan.risk_reward}
          <span className="block text-xs opacity-80">Valid ~{plan.valid_hours}h. {plan.note}</span>
        </p>
      )}
      {(o.bucket === "watch" || o.bucket === "pending") && o.waiting_for && (
        <p className="mt-1 text-xs opacity-80">
          Waiting for: {String(o.waiting_for).replace(/^Waiting for:\s*/i, "")}
        </p>
      )}
      {o.bucket === "skip" && o.blockers?.length > 0 && <p className="mt-1 truncate text-xs">{o.blockers[0]}</p>}
      {o.confidence > 0 && <p className="mt-1 text-[11px] opacity-70">Confidence {(o.confidence * 100).toFixed(0)}%{o.setup ? ` · ${o.setup}` : ""}</p>}
    </Link>
  );
}

export default function BestNow() {
  const [state, setState] = useState({ loading: false, data: null, error: "", done: 0, total: 0 });
  const timer = useRef(null);

  useEffect(() => () => clearTimeout(timer.current), []);

  function handle(res) {
    if (res.status === "done") {
      setState({ loading: false, data: res.result, error: "", done: 0, total: 0 });
    } else if (res.status === "error") {
      setState({ loading: false, data: null, error: res.error, done: 0, total: 0 });
    } else if (res.status === "running") {
      setState((s) => ({ ...s, loading: true, done: res.done || 0, total: res.total || 0 }));
      timer.current = setTimeout(poll, 3000);
    } else {
      setState({ loading: false, data: null, error: "The scan stopped. Please try again.", done: 0, total: 0 });
    }
  }

  async function poll() {
    try {
      handle(await api("/opportunities", { method: "POST", body: JSON.stringify({ poll: true }) }));
    } catch (err) {
      setState({ loading: false, data: null, error: err.message, done: 0, total: 0 });
    }
  }

  async function scan() {
    if (!(await confirmSpend({
      cost: 1,
      action: "Find the best trade now",
      detail: "Scans every pair once in your trading style. Refunded if the scan fails.",
    }))) return;
    clearTimeout(timer.current);
    setState({ loading: true, data: null, error: "", done: 0, total: 0 });
    try {
      handle(await api("/opportunities", { method: "POST", body: "{}" }));
      quotaChanged();
    } catch (err) {
      setState({ loading: false, data: null, error: err.message, done: 0, total: 0 });
    }
  }

  const data = state.data;
  const actionable = (data?.opportunities || []).filter((o) => o.bucket === "enter_now" || o.bucket === "pending");
  const rest = (data?.opportunities || []).filter((o) => !(o.bucket === "enter_now" || o.bucket === "pending"));

  return (
    <section className="mb-8 rounded-2xl border border-emerald-800/50 bg-gradient-to-br from-emerald-950/30 to-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">What can I enter right now?</h2>
          <p className="text-xs text-slate-400">
            Scans the most tradeable pairs with your saved strategy, style and confidence. Shows market entries first,
            then pending limit orders you can place now. Uses 1 prediction.
          </p>
        </div>
        <button
          onClick={scan}
          disabled={state.loading}
          className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white shadow hover:bg-emerald-500 disabled:opacity-50"
        >
          {state.loading
            ? state.total ? `Scanning ${state.done}/${state.total} pairs…` : "Starting scan…"
            : data ? "Scan again" : "Find best trade now"}
        </button>
      </div>
      {state.loading && (
        <div className="mt-3">
          <div className="h-1.5 overflow-hidden rounded bg-slate-800">
            <div
              className="h-1.5 rounded bg-emerald-500 transition-all"
              style={{ width: `${state.total ? Math.max(5, (state.done / state.total) * 100) : 5}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-slate-500">
            Reading each pair across timeframes with live prices. This can take a minute or two; you can keep using
            the site and come back.
          </p>
        </div>
      )}
      {state.error && <p className="mt-3 text-sm text-red-300">{state.error}</p>}
      {data && (
        <div className="mt-4">
          <p className={`mb-3 text-sm ${data.best ? "text-emerald-200" : "text-slate-300"}`}>
            {data.message}
            {data.cached && <span className="text-xs text-slate-500"> (from the last 3 minutes)</span>}
          </p>
          {actionable.length > 0 && (
            <div className="mb-3 grid gap-2 sm:grid-cols-2">
              {actionable.map((o) => <Row key={o.symbol} o={o} />)}
            </div>
          )}
          {rest.length > 0 && (
            <details className="text-sm">
              <summary className="cursor-pointer text-slate-400">Other scanned pairs ({rest.length})</summary>
              <div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {rest.map((o) => <Row key={o.symbol} o={o} />)}
              </div>
            </details>
          )}
        </div>
      )}
    </section>
  );
}
