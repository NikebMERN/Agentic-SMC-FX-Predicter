import { useEffect, useState } from "react";
import { api } from "../api/client.js";

const CHOICES = [
  ["currency", "Currencies only (FX-)"],
  ["gold", "Gold only (XAU-)"],
  ["both", "Currencies + gold combined (MIX-)"],
  ["all", "All three"],
];

/**
 * Choose which models to train, then start. onStart(body, label) sends the request.
 * refreshKey: change it to reload which choices have enough data.
 */
export default function RetrainPicker({ onStart, running, disabled = false, refreshKey = 0 }) {
  const [choice, setChoice] = useState("");
  const [ready, setReady] = useState(null);

  useEffect(() => {
    let alive = true;
    api("/ml/training-readiness")
      .then((d) => {
        if (!alive) return;
        // can_train covers the whole-dataset minimums, which apply to every choice
        const groups = d.can_train ? (d.groups || []).filter((g) => g.ready) : [];
        setReady(new Set(groups.map((g) => g.scope)));
      })
      .catch(() => alive && setReady(null)); // unknown: show the choices without a status
    return () => { alive = false; };
  }, [refreshKey]);

  const status = (key) => {
    if (!ready) return "";
    const enough = key === "all" ? ready.size > 0 : ready.has(key);
    return enough ? " — ready" : " — needs more data";
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      <select
        value={choice}
        onChange={(e) => setChoice(e.target.value)}
        aria-label="Models to train"
        className="rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm"
      >
        <option value="" disabled>Choose what to train…</option>
        {CHOICES.map(([key, label]) => <option key={key} value={key}>{label}{status(key)}</option>)}
      </select>
      <button
        type="button"
        disabled={!choice || running || disabled}
        onClick={() => onStart(choice === "all" ? {} : { scope: choice }, CHOICES.find(([key]) => key === choice)[1])}
        className="rounded bg-[#238636] px-3 py-1 text-sm text-white disabled:opacity-50"
      >
        {running ? "Training…" : "Train now"}
      </button>
    </div>
  );
}
