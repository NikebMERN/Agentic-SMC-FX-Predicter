import { useEffect, useState } from "react";
import { buildLines, lineStatus } from "../utils/lineGuide.js";
import { pipSizeFor } from "../utils/riskMath.js";
import { fmtClock } from "../utils/chartTime.js";

export function LiveBadge({ feed, dec }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  if (!feed) return <span className="text-slate-500">connecting to live prices…</span>;
  if (feed.error && feed.price == null) {
    return <span className="text-amber-400" title={feed.error}>live prices unavailable</span>;
  }
  const left = feed.closesAt ? feed.closesAt - (now / 1000 + (feed.offset || 0)) : null;
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-bold text-emerald-300">
        <span className={`h-1.5 w-1.5 rounded-full ${feed.error ? "bg-amber-400" : "animate-pulse bg-emerald-400"}`} /> LIVE
      </span>
      <span className="font-mono text-slate-100">{feed.price?.toFixed(dec)}</span>
      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-slate-200" title="Time until the current candle closes">
        closes in {fmtClock(left)}
      </span>
    </span>
  );
}

export function WaitingPanel({ wait, dec }) {
  const lp = wait.limit_plan;
  return (
    <div className="border-t border-slate-800 bg-yellow-500/5 px-3 py-3 text-sm">
      <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-yellow-300">
        Waiting for confirmation — {wait.direction}
      </div>
      {wait.conditions?.length ? (
        <ol className="list-inside list-decimal space-y-0.5 text-slate-200">
          {wait.conditions.map((c, i) => (
            <li key={i}>
              {c.label} <span className="text-xs text-slate-400">({c.detail})</span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="text-slate-300">{wait.summary}</p>
      )}
      {wait.other_reasons?.length > 0 && (
        <p className="mt-1 text-xs text-slate-500">Also blocking: {wait.other_reasons.join(" · ")}</p>
      )}
      {lp && (
        <div className={`mt-2 rounded border px-3 py-2 ${lp.acceptable ? "border-orange-500/40 bg-orange-500/5" : "border-slate-700"}`}>
          <div className="text-xs font-semibold text-orange-300">Enter now as a pending order: {lp.order}</div>
          <div className="mt-1 grid grid-cols-2 gap-x-4 font-mono text-xs text-slate-200 sm:grid-cols-4">
            <span>Entry {lp.entry.toFixed(dec)}</span>
            <span className="text-red-300">SL {lp.stop_loss.toFixed(dec)} ({lp.sl_pips}p)</span>
            <span className="text-green-300">TP {lp.take_profit.toFixed(dec)} ({lp.tp_pips}p)</span>
            <span>R:R 1:{lp.risk_reward}</span>
          </div>
          <p className="mt-1 text-[11px] text-slate-400">{lp.note}</p>
        </div>
      )}
    </div>
  );
}

export function Legend() {
  const items = [
    ["bg-green-500/40", "Bullish OB"], ["bg-red-500/40", "Bearish OB"], ["bg-sky-400/40", "Bull FVG"],
    ["bg-pink-400/40", "Bear FVG"], ["bg-yellow-500/40", "Breaker / wait zone"], ["bg-purple-500/40", "OTE"],
  ];
  return (
    <div className="flex flex-wrap gap-3 border-t border-slate-800 px-3 py-2 text-[11px] text-slate-500">
      {items.map(([c, l]) => (
        <span key={l} className="flex items-center gap-1"><span className={`inline-block h-2.5 w-2.5 rounded-sm ${c}`} />{l}</span>
      ))}
      <span>▲▼ BOS/CHoCH/MSS (* = displacement) · ● sweep · dotted = liquidity (BSL/SSL) · dotted price line = live price + candle close timer</span>
    </div>
  );
}

const KIND_DOT = {
  entry: "bg-sky-400", sl: "bg-red-500", tp: "bg-green-500", liquidity: "bg-violet-400",
  eq: "bg-slate-500", session: "bg-slate-400", wait: "bg-yellow-400", limit: "bg-orange-400", zone: "bg-yellow-500",
};

export function LineGuide({ chart, layers, feed, dec }) {
  const [open, setOpen] = useState(true);
  if (!chart?.candles?.length) return null;
  const pip = pipSizeFor(chart.symbol);
  const refPrice = chart.candles[chart.candles.length - 1]?.close;
  const lastClose = feed?.lastClose ?? (chart.after?.length ? chart.after[chart.after.length - 1].close : refPrice);
  const livePrice = feed?.price ?? lastClose;
  const rows = buildLines(chart, layers)
    .map((l) => ({ ...l, st: lineStatus(l, { refPrice, livePrice, lastClose, pip }) }))
    .sort((a, b) => (b.st.broke ? 1 : 0) - (a.st.broke ? 1 : 0) || Math.abs(a.st.distPips ?? 0) - Math.abs(b.st.distPips ?? 0))
    .slice(0, 10);
  if (!rows.length) return null;
  const broken = rows.filter((r) => r.st.broke).length;
  return (
    <div className="border-t border-slate-800 px-3 py-2">
      <button type="button" onClick={() => setOpen((o) => !o)} className="flex w-full items-center justify-between text-left">
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-300">
          Line guide: what each line means and what to do
          {broken > 0 && <span className="ml-2 rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">{broken} broken since analysis</span>}
        </span>
        <span className="text-xs text-slate-500">{open ? "Hide" : "Show"}</span>
      </button>
      {open && (
        <ul className="mt-2 space-y-2">
          {rows.map((r) => {
            const { st } = r;
            const happened = st.broke ? (st.broke === "up" ? r.up : r.down) : null;
            const tone = st.broke && st.broke === r.danger ? "border-red-500/50 bg-red-500/5"
              : st.broke && st.broke === r.good ? "border-emerald-500/50 bg-emerald-500/5"
                : st.broke ? "border-amber-500/40 bg-amber-500/5" : "border-slate-800";
            return (
              <li key={r.key} className={`rounded-lg border px-3 py-2 text-xs ${tone}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`h-2 w-2 rounded-full ${KIND_DOT[r.kind] || "bg-slate-500"}`} />
                  <span className="font-semibold text-slate-100">{r.label}</span>
                  <span className="font-mono text-slate-300">{r.price.toFixed(dec)}</span>
                  {st.distPips != null && (
                    <span className="text-slate-500">
                      price is {Math.abs(st.distPips).toFixed(1)} pips {st.current === "at" ? "on it" : st.current}
                    </span>
                  )}
                  {st.broke && (
                    <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-semibold text-amber-200">
                      BROKEN {st.broke === "up" ? "UP ▲" : "DOWN ▼"} (candle closed {st.broke === "up" ? "above" : "below"})
                    </span>
                  )}
                  {st.testing && <span className="rounded bg-slate-700 px-1.5 py-0.5 text-slate-200">testing now, wait for the candle close</span>}
                </div>
                <p className="mt-1 text-slate-400">{r.what}</p>
                {happened ? (
                  <p className="mt-1 font-medium text-slate-100">What to do now: {happened}</p>
                ) : (
                  <div className="mt-1 grid gap-1 sm:grid-cols-2">
                    <p className="text-slate-300"><span className="text-emerald-400">If it breaks up ▲:</span> {r.up}</p>
                    <p className="text-slate-300"><span className="text-red-400">If it breaks down ▼:</span> {r.down}</p>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <p className="mt-2 text-[11px] text-slate-500">
        A line counts as broken only when a candle closes beyond it; wicks through a line are often stop hunts.
        This is guidance, not financial advice.
      </p>
    </div>
  );
}
