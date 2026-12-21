import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  createSeriesMarkers,
} from "lightweight-charts";
import { api } from "../api/client.js";
import { INTERVAL_SECONDS, TIMEFRAMES, decimalsFor, fmtClock, snapToBar, tfLabel } from "../utils/chartTime.js";
import { LineGuide, Legend, LiveBadge, WaitingPanel } from "./ChartPanels.jsx";

/*
 * Live candlestick chart with the SMC/ICT analysis drawn on it (TradingView-style):
 * timeframe switcher, live forming candle, candle-close countdown on the price axis,
 * go-to-latest / fit / snapshot / full screen, and a line guide.
 * chart = { symbol, interval, candles, zones, levels, markers, waiting_for, after, action }
 * All times are UTC epoch seconds. With no candles the chart loads live bars itself.
 */

const POLL_MS = 3000;
const HISTORY_BARS = 300;
const RETRY_MS = 15000;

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

const btn = "rounded border px-2 py-0.5 text-[11px] transition-colors";

export default function AnalysisChart({ chart, height = 420, showAfter = true, title, live = true }) {
  const wrapRef = useRef(null);
  const boxRef = useRef(null);
  const apiRef = useRef(null);
  const seriesRef = useRef(null);
  const timerLineRef = useRef(null);
  const lastBarRef = useRef(null);
  const feedRef = useRef(null);
  const liveRef = useRef(new Map());
  const rangeRef = useRef(null);
  const symbol = chart?.symbol;
  const analysisTf = chart?.interval || "15min";
  const [tf, setTf] = useState(analysisTf);
  const [layers, setLayers] = useState(() => Object.fromEntries(LAYERS.map(([k]) => [k, true])));
  const [hover, setHover] = useState(null);
  const [feed, setFeed] = useState(null);
  const [remote, setRemote] = useState({ key: "", candles: [], error: "", stale: false });
  const [full, setFull] = useState(false);
  const wait = chart?.waiting_for;
  const dec = decimalsFor(symbol);

  useEffect(() => setTf(chart?.interval || "15min"), [chart?.interval, symbol]);

  const analysisData = useMemo(() => {
    if (!chart?.candles?.length) return [];
    const seen = new Set();
    const all = [...chart.candles, ...((showAfter && chart.after) || [])];
    return all
      .filter((c) => c.time && !seen.has(c.time) && seen.add(c.time))
      .sort((a, b) => a.time - b.time);
  }, [chart, showAfter]);
  const firstAnalysis = analysisData.length ? analysisData[0].time : 0;
  const lastAnalysis = analysisData.length ? analysisData[analysisData.length - 1].time : 0;
  const recent = !lastAnalysis || Date.now() / 1000 - lastAnalysis < 3 * 86400;
  const useAnalysis = tf === analysisTf && analysisData.length > 0;
  const remoteKey = `${symbol}|${tf}`;

  // Other timeframes (or no analysis candles): load bars from the live feed.
  useEffect(() => {
    if (useAnalysis || !symbol) return undefined;
    let cancelled = false;
    let timer = null;
    const q = recent ? `count=${HISTORY_BARS}` : `since=${firstAnalysis}`;
    // Keep trying while the feed is down, so the chart comes back without a page reload.
    const load = () => api(`/api/market/candles/${symbol}?interval=${tf}&${q}`)
      .then((res) => {
        if (cancelled) return;
        if (res.stale) timer = setTimeout(load, RETRY_MS * 4);
        const candles = (res.candles || []).map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
        setRemote((prev) => {
          const last = (list) => list[list.length - 1]?.time;
          // Same saved candles again: keep the drawn chart (and the user's zoom) as it is.
          if (res.stale && prev.stale && prev.key === remoteKey && last(prev.candles) === last(candles)) return prev;
          return { key: remoteKey, candles, error: "", stale: Boolean(res.stale) };
        });
      })
      .catch((err) => {
        if (cancelled) return;
        // A failed retry must not wipe candles that are already on the chart.
        setRemote((prev) => (prev.key === remoteKey && prev.candles.length
          ? prev
          : { key: remoteKey, candles: [], error: err.message, stale: false }));
        timer = setTimeout(load, RETRY_MS);
      });
    load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [symbol, tf, useAnalysis, recent, firstAnalysis, remoteKey]);

  const data = useMemo(
    () => (useAnalysis ? analysisData : remote.key === remoteKey ? remote.candles : []),
    [useAnalysis, analysisData, remote, remoteKey],
  );
  const dataLast = data.length ? data[data.length - 1].time : 0;
  const step = INTERVAL_SECONDS[tf] || 0;
  const delayed = !useAnalysis && remote.key === remoteKey && remote.stale;
  const liveOn = live && !delayed && step > 0 && dataLast > 0 && Date.now() / 1000 - dataLast < Math.max(step * 480, 4 * 86400);

  useEffect(() => {
    liveRef.current = new Map();
    feedRef.current = null;
    setFeed(null);
  }, [symbol, tf, dataLast]);

  useEffect(() => {
    const onFs = () => setFull(document.fullscreenElement === wrapRef.current);
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  const chartHeight = full ? Math.max(300, window.innerHeight - 110) : height;

  useEffect(() => {
    const el = boxRef.current;
    if (!el || !data.length) return undefined;
    const times = data.map((c) => c.time);
    const snap = (t) => snapToBar(times, t);
    const api_ = createChart(el, {
      height: chartHeight,
      layout: { background: { type: ColorType.Solid, color: "#0b1220" }, textColor: "#94a3b8", fontSize: 11 },
      grid: { vertLines: { color: "#111c2e" }, horzLines: { color: "#111c2e" } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: "#1e293b", scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderColor: "#1e293b", timeVisible: tf !== "daily", secondsVisible: false, rightOffset: 8 },
      localization: { priceFormatter: (p) => p.toFixed(dec) },
    });
    const series = api_.addSeries(CandlestickSeries, {
      upColor: "#22c55e", downColor: "#ef4444", borderVisible: false,
      wickUpColor: "#22c55e", wickDownColor: "#ef4444",
      priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "price", precision: dec, minMove: 1 / 10 ** dec },
    });
    series.setData(data);
    apiRef.current = api_;
    seriesRef.current = series;
    let lastBar = data[data.length - 1];
    for (const c of [...liveRef.current.values()].sort((a, b) => a.time - b.time)) {
      if (c.time >= lastBar.time) {
        series.update(c);
        lastBar = c;
      }
    }
    lastBarRef.current = lastBar;
    // Live price line; its title is the candle-close countdown (like TradingView).
    timerLineRef.current = series.createPriceLine({
      price: lastBar.close, color: lastBar.close >= lastBar.open ? "#22c55e" : "#ef4444",
      lineStyle: LineStyle.Dotted, lineWidth: 1, axisLabelVisible: true, title: "",
    });

    const zones = [];
    const fromOf = (t) => (t != null ? snap(t) ?? times[0] : times[0]);
    if (layers.zones) zones.push(...(chart?.zones || []).map((z) => ({ ...z, from: fromOf(z.from) })));
    if (layers.wait && wait) {
      for (const c of wait.conditions || []) {
        if (c.type === "zone") {
          zones.push({ kind: "wait", bull: wait.direction === "BUY", low: c.low, high: c.high,
            from: fromOf(c.time), label: "WAIT: refine zone" });
        }
      }
    }
    if (zones.length) series.attachPrimitive(new ZonesPrimitive(zones));

    const specs = [];
    const line = (price, kind, label, priority) => specs.push({ price: Number(price), kind, label, priority });
    const tradeable = !chart?.action || /^(BUY|SELL)/.test(chart.action);
    for (const lv of chart?.levels || []) {
      const isPlan = ["entry", "sl", "tp"].includes(lv.kind);
      if (isPlan && !tradeable) continue;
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
      for (const m of chart?.markers || []) {
        const t = snap(m.time);
        if (t == null) continue;
        markers.push({
          time: t,
          position: m.kind === "sweep" ? (m.bull ? "belowBar" : "aboveBar") : (m.bull ? "aboveBar" : "belowBar"),
          shape: m.kind === "sweep" ? "circle" : m.bull ? "arrowUp" : "arrowDown",
          color: m.kind === "sweep" ? "#facc15" : m.bull ? "#22c55e" : "#ef4444",
          text: m.text,
        });
      }
    }
    if (showAfter && chart?.after?.length && chart.candles?.length) {
      const t = snap(chart.candles[chart.candles.length - 1].time);
      if (t != null) markers.push({ time: t, position: "aboveBar", shape: "square", color: "#38bdf8", text: "Signal" });
    }
    if (markers.length) createSeriesMarkers(series, markers.sort((a, b) => a.time - b.time));

    api_.subscribeCrosshairMove((p) => {
      const bar = p?.seriesData?.get(series);
      setHover(bar ? { ...bar, t: p.time } : null);
    });
    const ts = api_.timeScale();
    const saved = rangeRef.current;
    if (saved && saved.tf === tf && saved.symbol === symbol) ts.setVisibleLogicalRange(saved.range);
    else if (data.length > 160) ts.setVisibleLogicalRange({ from: data.length - 150, to: data.length + 8 });
    else ts.fitContent();
    const ro = new ResizeObserver(() => api_.applyOptions({ width: el.clientWidth }));
    ro.observe(el);
    return () => {
      const range = ts.getVisibleLogicalRange();
      if (range) rangeRef.current = { tf, symbol, range };
      ro.disconnect();
      seriesRef.current = null;
      timerLineRef.current = null;
      apiRef.current = null;
      api_.remove();
    };
  }, [chart, data, chartHeight, layers, wait, showAfter, tf, symbol, dec]);

  // Countdown + live price on the axis, every second.
  useEffect(() => {
    const id = setInterval(() => {
      const ln = timerLineRef.current;
      const bar = lastBarRef.current;
      if (!ln || !bar) return;
      const f = feedRef.current;
      const left = f?.closesAt ? f.closesAt - (Date.now() / 1000 + (f.offset || 0)) : null;
      ln.applyOptions({
        price: bar.close,
        color: bar.close >= bar.open ? "#22c55e" : "#ef4444",
        title: left != null && left > -3 ? fmtClock(left) : "",
      });
    }, 1000);
    return () => clearInterval(id);
  }, []);

  // Live feed: keep the forming candle moving and add new candles as they open.
  useEffect(() => {
    if (!liveOn) return undefined;
    let stopped = false;
    let timer = null;
    async function poll() {
      if (stopped) return;
      if (document.hidden) {
        timer = setTimeout(poll, POLL_MS);
        return;
      }
      const since = Math.max(dataLast, ...liveRef.current.keys());
      try {
        const res = await api(`/api/market/candles/${symbol}?interval=${tf}&since=${since}`);
        if (stopped) return;
        const fresh = (res.candles || []).filter((c) => c.time >= dataLast).sort((a, b) => a.time - b.time);
        for (const c of fresh) {
          const bar = { time: c.time, open: c.open, high: c.high, low: c.low, close: c.close };
          liveRef.current.set(c.time, { ...bar, complete: c.complete });
          try {
            seriesRef.current?.update(bar);
            if (!lastBarRef.current || bar.time >= lastBarRef.current.time) lastBarRef.current = bar;
          } catch {
            /* chart is being rebuilt; the candle is replayed from liveRef */
          }
        }
        const all = [...liveRef.current.values()].sort((a, b) => a.time - b.time);
        const last = all[all.length - 1];
        const lastDone = [...all].reverse().find((c) => c.complete);
        const next = {
          price: last?.close ?? null,
          lastClose: lastDone?.close ?? null,
          closesAt: res.closes_at,
          offset: (res.server_time || Date.now() / 1000) - Date.now() / 1000,
          error: "",
        };
        feedRef.current = next;
        setFeed(next);
        timer = setTimeout(poll, POLL_MS);
      } catch (err) {
        if (stopped) return;
        setFeed((f) => ({ ...(f || {}), error: err.message }));
        timer = setTimeout(poll, POLL_MS * 5);
      }
    }
    poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [liveOn, symbol, tf, dataLast]);

  function snapshot() {
    const canvas = apiRef.current?.takeScreenshot();
    if (!canvas) return;
    const a = document.createElement("a");
    a.href = canvas.toDataURL("image/png");
    a.download = `${symbol}_${tfLabel(tf)}_${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.png`;
    a.click();
  }

  function toggleFull() {
    if (document.fullscreenElement) document.exitFullscreen?.();
    else wrapRef.current?.requestFullscreen?.();
  }

  const bar = hover || (data.length ? lastBarRef.current || data[data.length - 1] : null);
  const chg = bar && bar.open ? ((bar.close - bar.open) / bar.open) * 100 : null;
  const hasAnalysis = analysisData.length > 0;

  return (
    <div ref={wrapRef} className={`rounded-xl border border-slate-800 bg-[#0b1220] ${full ? "overflow-auto" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2">
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
          <span className="font-semibold text-slate-200">{title || `${symbol} · ${tfLabel(analysisTf)}`}</span>
          {liveOn && <LiveBadge feed={feed} dec={dec} />}
          {delayed && (
            <span
              className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-bold text-amber-300"
              title="Live prices are unavailable right now. These are the last saved candles."
            >
              DELAYED · last candle {new Date(dataLast * 1000).toISOString().slice(0, 16).replace("T", " ")} UTC
            </span>
          )}
          {bar && (
            <span className="font-mono">
              O {bar.open?.toFixed(dec)} H {bar.high?.toFixed(dec)} L {bar.low?.toFixed(dec)} C {bar.close?.toFixed(dec)}
              {chg != null && (
                <span className={chg >= 0 ? "ml-1 text-emerald-400" : "ml-1 text-red-400"}>
                  {chg >= 0 ? "+" : ""}{chg.toFixed(2)}%
                </span>
              )}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1">
          {TIMEFRAMES.map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setTf(k)}
              className={`${btn} ${tf === k ? "border-sky-500 bg-sky-500/20 text-sky-200" : "border-slate-700 text-slate-400 hover:text-slate-200"}`}
              title={k === analysisTf && hasAnalysis ? "Timeframe the analysis was made on" : `Switch to ${label}`}
            >
              {label}{k === analysisTf && hasAnalysis ? "•" : ""}
            </button>
          ))}
          <span className="mx-1 h-4 w-px bg-slate-700" />
          <button type="button" className={`${btn} border-slate-700 text-slate-400 hover:text-slate-200`} onClick={() => apiRef.current?.timeScale().scrollToRealTime()} title="Jump to the latest candle">Latest</button>
          <button type="button" className={`${btn} border-slate-700 text-slate-400 hover:text-slate-200`} onClick={() => apiRef.current?.timeScale().fitContent()} title="Show every candle">Fit</button>
          <button type="button" className={`${btn} border-slate-700 text-slate-400 hover:text-slate-200`} onClick={snapshot} title="Download the chart as an image">Snapshot</button>
          <button type="button" className={`${btn} border-slate-700 text-slate-400 hover:text-slate-200`} onClick={toggleFull}>{full ? "Exit full screen" : "Full screen"}</button>
        </div>
      </div>
      {hasAnalysis && (
        <div className="flex flex-wrap items-center gap-1 border-b border-slate-800 px-3 py-1.5">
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
          {tf !== analysisTf && (
            <span className="ml-1 text-[11px] text-amber-300/80">
              Analysis made on {tfLabel(analysisTf)}; its zones and levels are drawn on this {tfLabel(tf)} chart.
            </span>
          )}
        </div>
      )}
      <div className="relative">
        <div ref={boxRef} className="w-full" style={{ height: chartHeight }} />
        {!data.length && (
          <div className="absolute inset-0 flex items-center justify-center px-4 text-center text-sm text-slate-500">
            {remote.key === remoteKey && remote.error ? `${remote.error} Retrying automatically…` : `Loading ${tfLabel(tf)} candles…`}
          </div>
        )}
      </div>
      {wait && <WaitingPanel wait={wait} dec={dec} />}
      {hasAnalysis && <LineGuide chart={chart} layers={layers} feed={tf === analysisTf ? feed : null} dec={dec} />}
      {hasAnalysis && <Legend />}
    </div>
  );
}
