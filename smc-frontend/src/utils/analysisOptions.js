import { useEffect, useState } from "react";
import { api } from "../api/client.js";

const FALLBACK = {
  strategies: [
    { value: "both", label: "SMC + ICT", description: "Structure, liquidity and PD arrays plus ICT timing." },
    { value: "smc", label: "SMC only", description: "Structure, order blocks, FVGs, sweeps." },
    { value: "ict", label: "ICT only", description: "Kill zones, OTE, premium/discount." },
  ],
  styles: [
    { value: "scalping", label: "Scalp", hold: "minutes to ~1 hour", ladder: { bias: "60min", structure: "60min", entry: "15min", execution: "5min" } },
    { value: "intraday", label: "Intraday", hold: "1 to 4 hours", ladder: { bias: "15min", structure: "15min", entry: "5min", execution: "5min" } },
    { value: "swing", label: "Daily / swing", hold: "1 to 5 days", ladder: { bias: "daily", structure: "60min", entry: "60min", execution: "30min" } },
  ],
  timeframes: ["daily", "240min", "60min", "30min", "15min", "5min", "1min"].map((v) => ({
    value: v, label: { daily: "Daily", "240min": "4H", "60min": "1H", "30min": "30M", "15min": "15M", "5min": "5M", "1min": "1M" }[v],
  })),
  layers: [
    { key: "bias", label: "Bias", help: "Higher-timeframe direction." },
    { key: "structure", label: "Structure", help: "Swings, BOS/CHoCH, liquidity." },
    { key: "entry", label: "Entry", help: "Setup: OB, FVG, breaker, sweep." },
    { key: "execution", label: "Execution", help: "Lower-TF confirmation." },
  ],
};

let optionsPromise = null;
export function useAnalysisOptions() {
  const [opts, setOpts] = useState(FALLBACK);
  useEffect(() => {
    optionsPromise = optionsPromise || api("/analysis/options").catch(() => FALLBACK);
    optionsPromise.then((o) => setOpts({ ...FALLBACK, ...o }));
  }, []);
  return opts;
}

const TF_ORDER = ["daily", "240min", "60min", "30min", "15min", "5min", "1min"];

export function breakdownError(tfs) {
  if (!tfs) return "Pick all four timeframes";
  const keys = ["bias", "structure", "entry", "execution"];
  if (keys.some((k) => !tfs[k])) return "Pick all four timeframes";
  const ranks = keys.map((k) => TF_ORDER.indexOf(tfs[k]));
  for (let i = 1; i < ranks.length; i += 1) {
    if (ranks[i] < ranks[i - 1]) return "Go from higher to lower: bias ≥ structure ≥ entry ≥ execution";
  }
  if (tfs.bias === tfs.entry) return "Bias must be a higher timeframe than entry";
  return "";
}

export function strictnessLabel(pct) {
  const c = Number(pct);
  if (c < 45) return { level: "Very aggressive", color: "text-red-300", bar: "bg-red-500",
    text: "Most trades. Up to 3 quality rules (premium/discount, kill zone, sweep, MSS, zone refinement, ATR stop cap) can be relaxed and lower-TF confirmation is skipped. Lower win rate." };
  if (c < 55) return { level: "Aggressive", color: "text-orange-300", bar: "bg-orange-500",
    text: "More trades. Up to 2 quality rules can be relaxed; each one lowers confidence by 5 %." };
  if (c < 70) return { level: "Standard", color: "text-sky-300", bar: "bg-sky-500",
    text: "Every rule must pass. Balanced number of trades." };
  return { level: "Strict", color: "text-green-300", bar: "bg-green-500",
    text: "Fewest, cleanest trades: every rule, reward:risk ≥ 2 and lower-TF confirmation required." };
}

