import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  createSeriesMarkers,
} from "lightweight-charts";

/*
 * Candlestick chart with the SMC/ICT analysis drawn on it.
 * chart = { candles, zones, levels, markers, waiting_for, after } — all times are UTC epoch seconds.
 */

const ZONE_COLORS = {
  ob: { bull: "rgba(34,197,94,0.16)", bear: "rgba(239,68,68,0.16)", border: { bull: "#22c55e", bear: "#ef4444" } },
  fvg: { bull: "rgba(56,189,248,0.14)", bear: "rgba(244,114,182,0.14)", border: { bull: "#38bdf8", bear: "#f472b6" } },
  breaker: { bull: "rgba(234,179,8,0.12)", bear: "rgba(234,179,8,0.12)", border: { bull: "#eab308", bear: "#eab308" } },
  ote: { bull: "rgba(168,85,247,0.10)", bear: "rgba(168,85,247,0.10)", border: { bull: "#a855f7", bear: "#a855f7" } },
  wait: { bull: "rgba(250,204,21,0.22)", bear: "rgba(250,204,21,0.22)", border: { bull: "#facc15", bear: "#facc15" } },
};

const LEVEL_STYLE = {
  entry: { color: "#38bdf8", style: LineStyle.Solid, width: 2 },
  sl: { color: "#ef4444", style: LineStyle.Solid, width: 2 },
  tp: { color: "#22c55e", style: LineStyle.Solid, width: 2 },
  liquidity: { color: "#a78bfa", style: LineStyle.Dotted, width: 1 },
  eq: { color: "#64748b", style: LineStyle.Dashed, width: 1 },
  session: { color: "#94a3b8", style: LineStyle.SparseDotted, width: 1 },
  wait: { color: "#facc15", style: LineStyle.Dashed, width: 2 },
  limit: { color: "#fb923c", style: LineStyle.LargeDashed, width: 1 },
};

const LAYERS = [
  ["zones", "Zones (OB / FVG / breaker / OTE)"],
  ["liquidity", "Liquidity & session levels"],
  ["structure", "Structure & sweeps"],
  ["plan", "Trade plan"],
  ["wait", "What we're waiting for"],
];

class ZonesPrimitive {
  constructor(zones) {
    this._zones = zones;
    this._chart = null;
    this._series = null;
  }

  attached({ chart, series }) {
    this._chart = chart;
    this._series = series;
  }

  detached() {
    this._chart = null;
    this._series = null;
  }

  updateAllViews() {}

  paneViews() {
    const self = this;
    return [{
      zOrder: () => "bottom",
      renderer: () => ({
        draw(target) {
          if (!self._chart || !self._series) return;
          target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
            const ts = self._chart.timeScale();
            for (const z of self._zones) {
              const y1 = self._series.priceToCoordinate(z.high);
              const y2 = self._series.priceToCoordinate(z.low);
              if (y1 == null || y2 == null) continue;
              let x1 = z.from != null ? ts.timeToCoordinate(z.from) : 0;
              if (x1 == null) x1 = 0;
              const colors = ZONE_COLORS[z.kind] || ZONE_COLORS.ob;
              const side = z.bull ? "bull" : "bear";
              const left = Math.round(x1 * hr);
              const top = Math.round(Math.min(y1, y2) * vr);
              const h = Math.max(2, Math.round(Math.abs(y2 - y1) * vr));
              ctx.fillStyle = colors[side];
              ctx.fillRect(left, top, bitmapSize.width - left, h);
              ctx.strokeStyle = colors.border[side];
              ctx.globalAlpha = 0.55;
              ctx.lineWidth = Math.max(1, hr);
              ctx.strokeRect(left, top, bitmapSize.width - left, h);
              ctx.globalAlpha = 1;
              if (z.label) {
                ctx.fillStyle = colors.border[side];
                ctx.font = `${Math.round(10 * vr)}px ui-sans-serif, system-ui`;
                ctx.fillText(z.label, left + 4 * hr, top + 11 * vr);
              }
            }
          });
        },
      }),
    }];
  }
}

function decimalsFor(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s.startsWith("XAU")) return 2;
  return s.endsWith("JPY") ? 3 : 5;
}

export default function AnalysisChart({ chart, height = 420, showAfter = true, title }) {
  const boxRef = useRef(null);
  const [layers, setLayers] = useState(() => Object.fromEntries(LAYERS.map(([k]) => [k, true])));
  const [hover, setHover] = useState(null);
  const wait = chart?.waiting_for;

  const data = useMemo(() => {
    if (!chart?.candles?.length) return [];
    const seen = new Set();
    const all = [...chart.candles, ...((showAfter && chart.after) || [])];
    return all
      .filter((c) => c.time && !seen.has(c.time) && seen.add(c.time))
      .sort((a, b) => a.time - b.time);
  }, [chart, showAfter]);

  useEffect(() => {
    const el = boxRef.current;
    if (!el || !data.length) return undefined;
    const dec = decimalsFor(chart.symbol);
    const api = createChart(el, {
      height,
      layout: { background: { type: ColorType.Solid, color: "#0b1220" }, textColor: "#94a3b8", fontSize: 11 },
      grid: { vertLines: { color: "#111c2e" }, horzLines: { color: "#111c2e" } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: "#1e293b", scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderColor: "#1e293b", timeVisible: true, secondsVisible: false, rightOffset: 6 },
      localization: { priceFormatter: (p) => p.toFixed(dec) },
    });
    const series = api.addSeries(CandlestickSeries, {
      upColor: "#22c55e", downColor: "#ef4444", borderVisible: false,
      wickUpColor: "#22c55e", wickDownColor: "#ef4444",
      priceFormat: { type: "price", precision: dec, minMove: 1 / 10 ** dec },
    });
    series.setData(data);

    const zones = [];
    if (layers.zones) zones.push(...(chart.zones || []));
    if (layers.wait && wait) {
      for (const c of wait.conditions || []) {
        if (c.type === "zone") {
          zones.push({ kind: "wait", bull: wait.direction === "BUY", low: c.low, high: c.high,
            from: c.time || data[0].time, label: "WAIT: refine zone" });
        }
      }
    }
    if (zones.length) series.attachPrimitive(new ZonesPrimitive(zones));

    const specs = [];
    const line = (price, kind, label, priority) => specs.push({ price: Number(price), kind, label, priority });
    const tradeable = !chart.action || /^(BUY|SELL)/.test(chart.action);
    for (const lv of chart.levels || []) {
      const isPlan = ["entry", "sl", "tp"].includes(lv.kind);
      if (isPlan && !tradeable) continue; // older saved charts: WAIT has no tradeable entry
      if ((isPlan && layers.plan) || (!isPlan && layers.liquidity)) line(lv.price, lv.kind, lv.label, isPlan ? 3 : 1);
    }
    if (layers.wait && wait) {
      for (const c of wait.conditions || []) {
        if (c.price != null) line(c.price, "wait", `WAIT: ${c.type === "break" ? "break" : c.type === "sweep" ? "sweep" : "level"}`, 2);
      }
      const lp = wait.limit_plan;
      if (lp?.acceptable) {
        line(lp.entry, "limit", "Limit entry", 4);
        line(lp.stop_loss, "sl", "Limit SL", 4);
        line(lp.take_profit, "tp", "Limit TP", 4);
      }
    }
    // Labels closer than ~2.2% of the visible range overlap: keep the higher-priority one,
    // still draw the other line (without its label) so nothing is lost.
    const hi = Math.max(...data.map((c) => c.high));
    const lo = Math.min(...data.map((c) => c.low));
    const gap = (hi - lo) * 0.022;
    const labelled = [];
    for (const s of [...specs].sort((a, b) => b.priority - a.priority)) {
      const clash = labelled.some((p) => Math.abs(p - s.price) < gap);
      const st = LEVEL_STYLE[s.kind] || LEVEL_STYLE.eq;
      const important = ["entry", "sl", "tp", "wait", "limit"].includes(s.kind);
      series.createPriceLine({
        price: s.price, color: st.color, lineStyle: st.style, lineWidth: st.width,
        axisLabelVisible: important && !clash, title: clash ? "" : s.label,
      });
      if (!clash) labelled.push(s.price);
    }

    const markers = [];
    if (layers.structure) {
      for (const m of chart.markers || []) {
        markers.push({
          time: m.time,
          position: m.kind === "sweep" ? (m.bull ? "belowBar" : "aboveBar") : (m.bull ? "aboveBar" : "belowBar"),
          shape: m.kind === "sweep" ? "circle" : m.bull ? "arrowUp" : "arrowDown",
          color: m.kind === "sweep" ? "#facc15" : m.bull ? "#22c55e" : "#ef4444",
          text: m.text,
        });
      }
    }
    if (showAfter && chart.after?.length) {
      markers.push({ time: chart.candles[chart.candles.length - 1].time, position: "aboveBar",
        shape: "square", color: "#38bdf8", text: "Signal" });
    }
    if (markers.length) {
      createSeriesMarkers(series, markers.filter((m) => data.some((c) => c.time === m.time)).sort((a, b) => a.time - b.time));
    }

    api.subscribeCrosshairMove((p) => {
      const bar = p?.seriesData?.get(series);
      setHover(bar ? { ...bar, t: p.time } : null);
    });
    api.timeScale().fitContent();
    const ro = new ResizeObserver(() => api.applyOptions({ width: el.clientWidth }));
    ro.observe(el);
    return () => {
      ro.disconnect();
      api.remove();
    };
  }, [chart, data, height, layers, wait, showAfter]);

  if (!chart?.candles?.length) {
    return <p className="py-6 text-center text-sm text-slate-500">No chart data for this signal.</p>;
  }
  const dec = decimalsFor(chart.symbol);

  return (
    <div className="rounded-xl border border-slate-800 bg-[#0b1220]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <div className="text-xs text-slate-400">
          <span className="font-semibold text-slate-200">{title || `${chart.symbol} · ${chart.interval}`}</span>
          {hover ? (
            <span className="ml-2 font-mono">
              O {hover.open?.toFixed(dec)} H {hover.high?.toFixed(dec)} L {hover.low?.toFixed(dec)} C {hover.close?.toFixed(dec)}
            </span>
          ) : (
            <span className="ml-2">times in your local zone · data UTC</span>
          )}
        </div>
        <div className="flex flex-wrap gap-1">
          {LAYERS.map(([k, label]) => (k !== "wait" || wait) && (
            <button
              key={k}
              type="button"
              onClick={() => setLayers((l) => ({ ...l, [k]: !l[k] }))}
              className={`rounded-full border px-2 py-0.5 text-[11px] ${
                layers[k] ? "border-sky-500/60 bg-sky-500/10 text-sky-300" : "border-slate-700 text-slate-500"
              }`}
              title={label}
            >
              {label.split(" (")[0]}
            </button>
          ))}
        </div>
      </div>
      <div ref={boxRef} className="w-full" style={{ height }} />
      {wait && <WaitingPanel wait={wait} dec={dec} />}
      <Legend />
    </div>
  );
}

function WaitingPanel({ wait, dec }) {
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

function Legend() {
  const items = [
    ["bg-green-500/40", "Bullish OB"], ["bg-red-500/40", "Bearish OB"], ["bg-sky-400/40", "Bull FVG"],
    ["bg-pink-400/40", "Bear FVG"], ["bg-yellow-500/40", "Breaker / wait zone"], ["bg-purple-500/40", "OTE"],
  ];
  return (
    <div className="flex flex-wrap gap-3 border-t border-slate-800 px-3 py-2 text-[11px] text-slate-500">
      {items.map(([c, l]) => (
        <span key={l} className="flex items-center gap-1"><span className={`inline-block h-2.5 w-2.5 rounded-sm ${c}`} />{l}</span>
      ))}
      <span>▲▼ BOS/CHoCH/MSS (* = displacement) · ● sweep · dotted = liquidity (BSL/SSL)</span>
    </div>
  );
}
