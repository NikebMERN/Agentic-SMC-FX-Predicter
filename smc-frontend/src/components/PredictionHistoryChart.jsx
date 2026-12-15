import AnalysisChart from "./AnalysisChart.jsx";

function toEpoch(t) {
  if (typeof t === "number") return t;
  const ms = Date.parse(String(t).replace(" ", "T"));
  return Number.isNaN(ms) ? null : Math.floor(ms / 1000);
}

/** History chart: the saved analysis chart (+ candles after the signal), or a levels-only fallback. */
export default function PredictionHistoryChart({ data }) {
  if (!data) return null;
  let chart = data.chart;
  if (!chart?.candles?.length) {
    const candles = (data.candles || [])
      .map((c) => ({ ...c, time: toEpoch(c.time) }))
      .filter((c) => c.time);
    chart = {
      symbol: data.symbol,
      interval: data.interval,
      candles,
      zones: [],
      markers: [],
      levels: [
        data.entry_price > 0 && { kind: "entry", price: data.entry_price, label: "Entry" },
        data.invalidation_price > 0 && { kind: "sl", price: data.invalidation_price, label: "SL" },
        data.target_price > 0 && { kind: "tp", price: data.target_price, label: "TP" },
      ].filter(Boolean),
    };
  }
  return (
    <div className="mt-3">
      <AnalysisChart
        chart={chart}
        height={360}
        title={`${data.symbol} · ${chart.interval || data.interval} · ${chart.after?.length ? `${chart.after.length} candles after the signal` : "at signal time"}`}
      />
      {!data.chart && (
        <p className="mt-1 text-[11px] text-slate-500">
          Older signal: only entry/stop/target were saved, so zones and structure are not shown.
        </p>
      )}
    </div>
  );
}
