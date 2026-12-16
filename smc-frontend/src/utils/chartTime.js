export const TIMEFRAMES = [
  ["1min", "1m"], ["5min", "5m"], ["15min", "15m"], ["30min", "30m"],
  ["60min", "1H"], ["240min", "4H"], ["daily", "D"],
];

export const INTERVAL_SECONDS = {
  "1min": 60, "5min": 300, "15min": 900, "30min": 1800, "60min": 3600, "240min": 14400, daily: 86400, day: 86400,
};

export function tfLabel(tf) {
  return (TIMEFRAMES.find(([k]) => k === tf) || [tf, tf])[1];
}

/** Seconds as mm:ss (or h:mm:ss). */
export function fmtClock(sec) {
  if (sec == null || !Number.isFinite(sec)) return "--:--";
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const mm = String(m).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Time of the bar that contains t (largest bar time <= t), or null before the first bar. */
export function snapToBar(times, t) {
  if (!times.length || t == null || t < times[0]) return null;
  let lo = 0;
  let hi = times.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (times[mid] <= t) lo = mid;
    else hi = mid - 1;
  }
  return times[lo];
}

export function decimalsFor(symbol) {
  const s = (symbol || "").toUpperCase();
  if (s.startsWith("XAU")) return 2;
  return s.endsWith("JPY") ? 3 : 5;
}
