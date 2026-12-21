import { useState } from "react";
import { api } from "../api/client.js";

function lastRunText(run) {
  if (!run) return "never";
  const when = new Date(`${run.at}Z`).toLocaleString();
  if (run.paused) return `${when}: paused, ${run.paused}`;
  return `${when}: checked ${run.checked} pair(s), saved ${run.recorded}${run.failed ? `, ${run.failed} failed` : ""}`;
}

/** Background collection of training setups: on/off, pairs and progress. */
export default function TrainingCollector({ collector, onSaved }) {
  const [pairs, setPairs] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const saved = collector.pairs.join(", ");
  const rounds = Math.ceil(collector.pairs.length / collector.pairs_per_check);
  const changed = pairs !== null && pairs !== saved;

  async function save(body) {
    setBusy(true);
    setError("");
    try {
      await api("/ml/training-collector", { method: "PUT", body: JSON.stringify(body) });
      setPairs(null);
      await onSaved?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mb-3 rounded border border-[#30363d] bg-[#0d1117] p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label className="flex items-center gap-2 text-sm font-medium">
          <input
            type="checkbox"
            checked={collector.enabled}
            disabled={busy}
            onChange={(e) => save({ enabled: e.target.checked })}
          />
          Collect training data automatically
        </label>
        <span className="text-[#8b949e]">Last run: {lastRunText(collector.last_run)}</span>
      </div>
      <p className="mt-1 text-[#8b949e]">
        Up to {collector.max_pairs} pairs. {collector.pairs_per_check} are checked every {collector.scan_minutes} minutes,
        {" "}so each pair gets its turn about every {rounds * collector.scan_minutes} minutes ({collector.style}). Saves at
        {" "}most one setup per pair every {collector.spacing_hours} hours. Uses no predictions and sends nothing to users.
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <textarea
          aria-label="Pairs to collect"
          rows={3}
          value={pairs ?? saved}
          disabled={busy}
          onChange={(e) => setPairs(e.target.value)}
          className="min-w-64 flex-1 rounded border border-[#30363d] bg-[#161b22] px-2 py-1 text-sm text-[#e6edf3]"
        />
        <button
          type="button"
          disabled={busy || !changed}
          onClick={() => save({ pairs: pairs.split(/[\s,]+/).filter(Boolean) })}
          className="rounded bg-[#2f81f7] px-3 py-1 text-white disabled:opacity-50"
        >
          Save pairs
        </button>
      </div>
      <p className="mt-2 text-[#8b949e]">
        Collected {collector.collected} ({collector.collected_7d} in the last 7 days, {collector.signals} full signals) ·
        {" "}hit stop or target {collector.resolved} · approved {collector.approved}
      </p>
      {error && <p className="mt-2 text-[#f85149]">{error}</p>}
    </div>
  );
}
