import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client.js";

function display(c, v) {
  const n = Number(v) * (c.scale || 1);
  return c.integer ? String(Math.round(n)) : String(Number(n.toFixed(2)));
}

function ControlRow({ c, value, onChange }) {
  const scale = c.scale || 1;
  const changed = Number(value) !== Number(c.value);
  return (
    <div className={`rounded-lg border p-4 ${changed ? "border-[#2f81f7]/70 bg-[#2f81f7]/5" : "border-[#30363d] bg-[#0d1117]"}`}>
      <div className="flex items-baseline justify-between gap-3">
        <div>
          <div className="text-sm font-medium text-[#e6edf3]">{c.label}</div>
          <div className="text-xs text-[#8b949e]">{c.help}</div>
        </div>
        <div className="flex items-center gap-1">
          <input
            type="number"
            value={display(c, value)}
            min={c.min * scale}
            max={c.max * scale}
            step={c.step * scale}
            onChange={(e) => onChange(Number(e.target.value) / scale)}
            className="w-24 rounded border border-[#30363d] bg-[#161b22] px-2 py-1 text-right text-sm"
          />
          <span className="w-16 text-xs text-[#8b949e]">{c.unit}</span>
        </div>
      </div>
      <input
        type="range"
        min={c.min}
        max={c.max}
        step={c.step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-3 w-full accent-[#2f81f7]"
      />
      <div className="flex justify-between text-[10px] text-[#8b949e]">
        <span>{display(c, c.min)} {c.unit}</span>
        {changed && <span className="text-[#2f81f7]">was {display(c, c.value)}</span>}
        <span>{display(c, c.max)} {c.unit}</span>
      </div>
    </div>
  );
}

export default function RiskControlsPage() {
  const [data, setData] = useState(null);
  const [draft, setDraft] = useState({});
  const [pairsText, setPairsText] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [msg, setMsg] = useState({ kind: "", text: "" });
  const [saving, setSaving] = useState(false);

  function apply(d) {
    setData(d);
    setDraft(Object.fromEntries(d.controls.map((c) => [c.key, c.value])));
    setEnabled(d.kill_switch.predictions_enabled);
    setPairsText(d.kill_switch.disabled_pairs.join(", "));
  }

  useEffect(() => {
    api("/risk-controls").then(apply).catch((e) => setMsg({ kind: "error", text: e.message }));
  }, []);

  const groups = useMemo(() => {
    const g = {};
    for (const c of data?.controls || []) (g[c.group] ||= []).push(c);
    return g;
  }, [data]);

  const changedKeys = (data?.controls || []).filter((c) => Number(draft[c.key]) !== Number(c.value)).map((c) => c.key);
  const pairsChanged = data && pairsText.split(",").map((p) => p.trim().toUpperCase()).filter(Boolean).sort().join(",") !== [...data.kill_switch.disabled_pairs].sort().join(",");
  const dirty = changedKeys.length > 0 || pairsChanged || (data && enabled !== data.kill_switch.predictions_enabled);

  async function save(extra = {}) {
    setSaving(true);
    setMsg({ kind: "", text: "" });
    const body = { ...Object.fromEntries(changedKeys.map((k) => [k, draft[k]])), ...extra };
    if (pairsChanged) body.disabled_pairs = pairsText.split(",").map((p) => p.trim()).filter(Boolean);
    if (!("predictions_enabled" in extra) && data && enabled !== data.kill_switch.predictions_enabled) body.predictions_enabled = enabled;
    try {
      apply(await api("/risk-controls", { method: "PUT", body: JSON.stringify(body) }));
      setMsg({ kind: "ok", text: "Saved. Takes effect on the next analysis (web and Telegram). Logged in Audit." });
    } catch (e) {
      setMsg({ kind: "error", text: e.message });
    } finally {
      setSaving(false);
    }
  }

  async function toggleKill() {
    const next = !enabled;
    if (!next && !window.confirm("Stop ALL new predictions for every user (web and Telegram)?")) return;
    setEnabled(next);
    await save({ predictions_enabled: next });
  }

  if (!data) return <p className="text-[#8b949e]">{msg.text || "Loading risk controls…"}</p>;

  return (
    <div className="mx-auto max-w-4xl space-y-5 pb-24">
      <div>
        <h1 className="text-xl font-semibold">Risk controls</h1>
        <p className="text-sm text-[#8b949e]">
          Platform-wide limits enforced by the engine for every user. Users can choose less risk, never more.
          Values outside the safe range are refused.
        </p>
      </div>

      <section className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4 ${enabled ? "border-green-800/70 bg-green-950/20" : "border-red-700 bg-red-950/30"}`}>
        <div>
          <div className="text-sm font-semibold">{enabled ? "Predictions are ON" : "KILL SWITCH ACTIVE: predictions are OFF"}</div>
          <div className="text-xs text-[#8b949e]">Turning this off immediately blocks new analyses and scans for everyone.</div>
        </div>
        <button
          onClick={toggleKill}
          disabled={saving}
          className={`rounded-md px-4 py-2 text-sm font-semibold text-white ${enabled ? "bg-red-600 hover:bg-red-500" : "bg-green-600 hover:bg-green-500"}`}
        >
          {enabled ? "Stop all predictions" : "Resume predictions"}
        </button>
      </section>

      {Object.entries(groups).map(([group, controls]) => (
        <section key={group} className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
          <h2 className="mb-3 text-sm font-semibold text-[#e6edf3]">{group}</h2>
          <div className="grid gap-3 md:grid-cols-2">
            {controls.map((c) => (
              <ControlRow key={c.key} c={c} value={draft[c.key]} onChange={(v) => setDraft((d) => ({ ...d, [c.key]: v }))} />
            ))}
          </div>
        </section>
      ))}

      <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
        <h2 className="text-sm font-semibold">Disabled pairs</h2>
        <p className="mb-2 text-xs text-[#8b949e]">Comma separated, e.g. XAUUSD, USDTRY. These pairs cannot be analyzed or scanned.</p>
        <input
          value={pairsText}
          onChange={(e) => setPairsText(e.target.value.toUpperCase())}
          className="w-full rounded border border-[#30363d] bg-[#0d1117] px-3 py-2 text-sm"
          placeholder="none"
        />
      </section>

      <div className="fixed inset-x-0 bottom-0 z-20 border-t border-[#30363d] bg-[#0d1117]/95 backdrop-blur">
        <div className="mx-auto flex max-w-4xl items-center gap-3 px-6 py-3">
          <p className={`flex-1 text-sm ${msg.kind === "error" ? "text-red-400" : msg.kind === "ok" ? "text-green-400" : "text-[#8b949e]"}`}>
            {msg.text || (dirty ? `${changedKeys.length + (pairsChanged ? 1 : 0)} unsaved change(s)` : "No unsaved changes")}
          </p>
          <button onClick={() => apply(data)} disabled={!dirty || saving} className="rounded border border-[#30363d] px-3 py-1.5 text-sm disabled:opacity-40">
            Discard
          </button>
          <button onClick={() => save()} disabled={!dirty || saving} className="rounded bg-[#2f81f7] px-4 py-1.5 text-sm font-semibold text-white disabled:opacity-40">
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}
