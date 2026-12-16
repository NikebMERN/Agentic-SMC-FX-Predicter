/** Split the server-sorted pair list into labelled groups for the chosen sort.
 * Order inside each group keeps the server's ranking. */
function tertiles(values) {
  const v = values.filter((x) => x != null).sort((a, b) => a - b);
  if (v.length < 3) return [Infinity, Infinity];
  return [v[Math.floor(v.length / 3)], v[Math.floor((2 * v.length) / 3)]];
}

const GROUPS = {
  tradeable: [
    { key: "best", title: "Best to trade now", hint: "Session open, tight spread, liquid", tone: "emerald" },
    { key: "good", title: "Good", hint: "Tradeable with some drawbacks", tone: "sky" },
    { key: "low", title: "Low activity", hint: "Quiet session or wider spread", tone: "amber" },
    { key: "closed", title: "Closed or paused", hint: "Market closed, pair disabled or no data", tone: "slate" },
  ],
  spread: [
    { key: "tight", title: "Tight spread", hint: "≤ 1 basis point", tone: "emerald" },
    { key: "normal", title: "Normal spread", hint: "1 to 2.5 basis points", tone: "sky" },
    { key: "wide", title: "Wide spread", hint: "> 2.5 basis points: costly to trade", tone: "amber" },
    { key: "na", title: "Spread unavailable", hint: "No live quote right now", tone: "slate" },
  ],
  volatility: [
    { key: "high", title: "High volatility", hint: "Top third by ATR: bigger moves, wider stops", tone: "rose" },
    { key: "medium", title: "Medium volatility", hint: "Middle third", tone: "sky" },
    { key: "low", title: "Low volatility", hint: "Bottom third: smaller ranges", tone: "slate" },
    { key: "na", title: "Volatility unavailable", hint: "Not enough cached candles", tone: "slate" },
  ],
  majors: [
    { key: "major", title: "Majors", hint: "Deepest liquidity, lowest cost", tone: "emerald" },
    { key: "cross", title: "Crosses", hint: "Two major currencies, no USD", tone: "sky" },
    { key: "exotic", title: "Exotics & metals", hint: "Wider spreads, news-sensitive", tone: "amber" },
  ],
  popular: [
    { key: "hot", title: "Most analyzed", hint: "10+ analyses in the last 7 days", tone: "emerald" },
    { key: "some", title: "Analyzed this week", hint: "1 to 9 analyses", tone: "sky" },
    { key: "none", title: "Not analyzed yet", hint: "No analyses in the last 7 days", tone: "slate" },
  ],
};

export const TONES = {
  emerald: { ring: "border-emerald-800/60", head: "text-emerald-300", dot: "bg-emerald-400", bg: "bg-emerald-950/10" },
  sky: { ring: "border-sky-800/60", head: "text-sky-300", dot: "bg-sky-400", bg: "bg-sky-950/10" },
  amber: { ring: "border-amber-800/50", head: "text-amber-300", dot: "bg-amber-400", bg: "bg-amber-950/10" },
  rose: { ring: "border-rose-800/60", head: "text-rose-300", dot: "bg-rose-400", bg: "bg-rose-950/10" },
  slate: { ring: "border-slate-800", head: "text-slate-300", dot: "bg-slate-500", bg: "bg-slate-900/30" },
};

export function groupPairs(pairs, sort, detailBySymbol) {
  if (sort === "alphabetic" || !GROUPS[sort]) {
    const byLetter = {};
    for (const p of pairs) {
      const letter = p[0]?.toUpperCase() || "#";
      (byLetter[letter] ||= []).push(p);
    }
    return Object.keys(byLetter)
      .sort()
      .map((letter) => ({ key: letter, title: letter, hint: `Base currencies starting with ${letter}`, tone: "sky", letter: true, pairs: byLetter[letter] }));
  }
  const [t1, t2] = tertiles(pairs.map((p) => detailBySymbol[p]?.atr_pct));
  const pick = (p) => {
    const d = detailBySymbol[p] || {};
    switch (sort) {
      case "tradeable":
        if (d.status && d.status !== "open") return "closed";
        if (d.score >= 70) return "best";
        if (d.score >= 45) return "good";
        return d.score > 0 ? "low" : "closed";
      case "spread":
        if (d.spread_bps == null) return "na";
        return d.spread_bps <= 1 ? "tight" : d.spread_bps <= 2.5 ? "normal" : "wide";
      case "volatility":
        if (d.atr_pct == null) return "na";
        return d.atr_pct >= t2 ? "high" : d.atr_pct >= t1 ? "medium" : "low";
      case "majors":
        if (/^X(AU|AG|PT|PD)/.test(d.symbol || "")) return "exotic";
        return d.tier >= 1 ? "major" : d.tier >= 0.8 ? "cross" : "exotic";
      case "popular":
        return (d.analyses_7d || 0) >= 10 ? "hot" : (d.analyses_7d || 0) >= 1 ? "some" : "none";
      default:
        return "other";
    }
  };
  const buckets = {};
  for (const p of pairs) (buckets[pick(p)] ||= []).push(p);
  return GROUPS[sort].filter((g) => buckets[g.key]?.length).map((g) => ({ ...g, pairs: buckets[g.key] }));
}
