import { useEffect, useState } from "react";
import { api } from "../api/client.js";

const MODES = [
  ["automatic", "Automatic", "Collects data, approves clean records and trains by itself."],
  ["manual", "Manual", "You approve the records and press Retrain now."],
];

const localTime = (iso) => new Date(`${iso}Z`).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

/** Training mode, when to retrain, and whether the background check is alive. */
export default function TrainingMode({ autopilot, onSaved }) {
  const [every, setEvery] = useState("");
  const [days, setDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { mode, check, limits, defaults } = autopilot;
  const checking = check.state === "running";

  useEffect(() => {
    setEvery(String(autopilot.retrain_every));
    setDays(String(autopilot.max_days));
  }, [autopilot.retrain_every, autopilot.max_days]);

  // Follow a running check until it ends.
  useEffect(() => {
    if (!checking) return undefined;
    const id = window.setInterval(() => onSaved?.(), 5000);
    return () => window.clearInterval(id);
  }, [checking, onSaved]);

  async function send(path, method, body) {
    setBusy(true);
    setError("");
    try {
      await api(path, { method, body: JSON.stringify(body) });
      await onSaved?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const save = (body) => send("/ml/training-autopilot", "PUT", body);

  const changed = every !== String(autopilot.retrain_every) || days !== String(autopilot.max_days);
  const isDefault = autopilot.retrain_every === defaults.retrain_every && autopilot.max_days === defaults.max_days;
  const input = "mx-1 w-20 rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm text-[#e6edf3]";

  return (
    <div className="mb-4 space-y-3">
      <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Training mode">
        {MODES.map(([key, name, text]) => (
          <button
            key={key}
            type="button"
            role="radio"
            aria-checked={mode === key}
            disabled={busy}
            onClick={() => mode !== key && save({ mode: key })}
            className={`rounded border p-3 text-left ${mode === key ? "border-[#2f81f7] bg-[#0d1b2e]" : "border-[#30363d] bg-[#0d1117]"}`}
          >
            <span className="font-medium">{name}</span>
            {key === "automatic" && <span className="ml-2 text-xs text-[#3fb950]">Recommended</span>}
            <span className="mt-1 block text-xs text-[#8b949e]">{text}</span>
          </button>
        ))}
      </div>

      {mode === "automatic" && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span>
            Retrain after
            <input
              type="number" aria-label="New approved records" className={input} disabled={busy}
              min={limits.retrain_every[0]} max={limits.retrain_every[1]}
              value={every} onChange={(e) => setEvery(e.target.value)}
            />
            new approved records, or after
            <input
              type="number" aria-label="Days" className={input} disabled={busy}
              min={limits.max_days[0]} max={limits.max_days[1]}
              value={days} onChange={(e) => setDays(e.target.value)}
            />
            days.
          </span>
          {changed && (
            <button
              type="button" disabled={busy}
              onClick={() => save({ retrain_every: Number(every), max_days: Number(days) })}
              className="rounded bg-[#2f81f7] px-3 py-1 text-xs text-white disabled:opacity-50"
            >
              Save
            </button>
          )}
          {!changed && !isDefault && (
            <button type="button" disabled={busy} onClick={() => save(defaults)} className="text-xs text-[#58a6ff] hover:underline">
              Use defaults
            </button>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 text-xs text-[#8b949e]">
        <span>
          Last check: {check.last ? localTime(check.last) : "never"} · runs every {autopilot.check_minutes} minutes ·
          {" "}last training: {autopilot.last_trained ? localTime(autopilot.last_trained) : "never"}
        </span>
        <button
          type="button" disabled={busy || checking}
          onClick={() => send("/ml/training-check", "POST", {})}
          className="rounded border border-[#30363d] px-2 py-1 text-[#e6edf3] disabled:opacity-50"
        >
          {checking ? "Checking…" : "Check now"}
        </button>
      </div>
      {check.message && !checking && (
        <p className={`text-xs ${check.state === "problem" ? "text-[#f85149]" : "text-[#8b949e]"}`}>{check.message}</p>
      )}
      {error && <p className="text-xs text-[#f85149]">{error}</p>}
    </div>
  );
}
