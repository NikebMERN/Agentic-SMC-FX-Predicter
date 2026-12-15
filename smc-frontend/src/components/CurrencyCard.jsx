import { motion } from "framer-motion";
const MotionButton = motion.button;

function scoreColor(score) {
  if (score >= 70) return "text-emerald-300 border-emerald-700/60 bg-emerald-950/40";
  if (score >= 45) return "text-amber-200 border-amber-700/60 bg-amber-950/30";
  return "text-slate-400 border-slate-700 bg-slate-900";
}

/** detail: optional ranking row from GET /pairs (score, status, reasons, spread_pips, atr_pct, analyses_7d). */
export default function CurrencyCard({ symbol, onClick, detail, metric }) {
  const base = symbol.slice(0, 3);
  const quote = symbol.slice(3);
  const inactive = detail && detail.status !== "open";

  let metricText = null;
  if (detail && metric === "tradeable") metricText = inactive ? detail.status : `${Math.round(detail.score)}/100`;
  if (detail && metric === "spread") metricText = detail.spread_pips != null ? `${detail.spread_pips} pips` : "spread n/a";
  if (detail && metric === "volatility") metricText = detail.atr_pct != null ? `ATR ${detail.atr_pct}%` : "ATR n/a";
  if (detail && metric === "popular") metricText = `${detail.analyses_7d ?? 0} analyses`;

  return (
    <MotionButton
      type="button"
      whileHover={{ scale: 1.03 }}
      whileTap={{ scale: 0.97 }}
      onClick={onClick}
      title={detail?.reasons?.join(" · ")}
      className={`rounded-xl border border-slate-700/80 bg-slate-900/80 p-4 text-left shadow-lg backdrop-blur transition hover:border-sky-500/60 hover:bg-slate-800/90 ${inactive ? "opacity-50" : ""}`}
    >
      <div className="flex items-start justify-between gap-2">
        <p className="text-xs uppercase tracking-wider text-slate-400">Forex pair</p>
        {metricText && (
          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${metric === "tradeable" ? scoreColor(detail.score) : "border-slate-700 text-slate-300"}`}>
            {metricText}
          </span>
        )}
      </div>
      <p className="mt-1 text-xl font-bold text-white">
        {base}
        <span className="text-sky-400">/{quote}</span>
      </p>
      <p className="mt-2 truncate text-xs text-slate-500">
        {metric === "tradeable" && detail?.reasons?.[0] ? detail.reasons[0] : "Tap to analyze"}
      </p>
    </MotionButton>
  );
}
