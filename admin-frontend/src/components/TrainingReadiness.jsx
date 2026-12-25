import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client.js";
import TrainingCollector from "./TrainingCollector.jsx";
import TrainingMode from "./TrainingMode.jsx";

const FIELDS = [
  ["min_total_records", "Approved records (whole dataset)"],
  ["min_markets", "Different markets"],
  ["min_styles", "Different trading styles"],
  ["min_group_records", "Records per model (50+)"],
  ["walk_forward_train_days", "Walk-forward train window (days)"],
  ["walk_forward_test_days", "Walk-forward test window (days)"],
];

function Bar({ value, target }) {
  const pct = target ? Math.min(100, Math.round((value / target) * 100)) : 0;
  return (
    <div className="h-1.5 w-full rounded bg-[#21262d]">
      <div className={`h-1.5 rounded ${pct >= 100 ? "bg-[#3fb950]" : "bg-[#2f81f7]"}`} style={{ width: `${pct}%` }} />
    </div>
  );
}

/**
 * Model training: what happens next, progress, mode, and advanced details.
 * refreshKey: change it to reload (e.g. after a retrain or a re-check).
 */
export default function TrainingReadiness({ refreshKey = 0, compact = false, onChanged }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({});
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [message, setMessage] = useState("");

  const load = useCallback(async () => {
    try {
      const d = await api("/ml/training-readiness");
      setData(d);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }, []);

  useEffect(() => { load(); }, [load, refreshKey]);

  async function save() {
    setSaving(true);
    try {
      const body = {};
      for (const [key] of FIELDS) {
        if (form[key] !== undefined && form[key] !== "") body[key] = Number(form[key]);
      }
      await api("/ml/training-requirements", { method: "PUT", body: JSON.stringify(body) });
      setEditing(false);
      await load();
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  async function approveClean() {
    if (!confirm("Approve every clean, market-verified record that is waiting for you? You can undo any single one on Training records.")) return;
    setApproving(true);
    setMessage("");
    try {
      const res = await api("/training-records/approve-clean", { method: "POST", body: "{}" });
      setMessage(res.message);
      await load();
      onChanged?.();
    } catch (e) {
      setError(e.message);
    } finally {
      setApproving(false);
    }
  }

  if (error && !data) return <p className="text-sm text-[#f85149]">Model training: {error}</p>;
  if (!data) return <p className="text-sm text-[#8b949e]">Loading model training…</p>;

  const req = data.requirements;
  const funnel = data.funnel;
  const auto = data.autopilot;
  const groups = data.groups || [];
  const waiting = funnel.clean_awaiting_approval || 0;
  const best = groups.reduce((a, g) => (!a || g.records > a.records ? g : a), null);
  const minGroup = Math.max(req.min_group_records, req.min_train_window_records + req.min_test_window_records);
  const [badge, badgeStyle] = data.running
    ? ["Training now", "bg-[#0d2a4a] text-[#58a6ff]"]
    : data.can_train
      ? ["Enough data", "bg-[#1a3a24] text-[#3fb950]"]
      : ["Collecting data", "bg-[#3b2e0b] text-[#e3b341]"];
  // After the first training the useful progress is towards the next one.
  const progress = [
    auto.first_training || !data.can_train
      ? ["Approved records", data.eligible_records, req.min_total_records]
      : ["New records since the last training", auto.new_records, auto.retrain_every],
    [`Records for the largest model${best ? ` (${best.scope_label})` : ""}`, best?.records ?? 0, minGroup],
    ["Days covered by those records", Math.floor(best?.span_days ?? 0), req.min_group_span_days],
  ];

  return (
    <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4 text-sm">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="font-semibold">Model training</h2>
          <p className="mt-1 text-[#c9d1d9]">{auto.next_step}</p>
          {auto.note && <p className="mt-1 text-xs text-[#e3b341]">{auto.note}</p>}
        </div>
        <span className={`rounded px-2 py-0.5 text-xs ${badgeStyle}`}>{badge}</span>
      </div>

      <div className="mb-4 grid gap-3 sm:grid-cols-3">
        {progress.map(([label, value, target]) => (
          <div key={label}>
            <div className="flex justify-between gap-2 text-xs"><span>{label}</span><span>{value} / {target}</span></div>
            <Bar value={value} target={target} />
          </div>
        ))}
      </div>

      {!compact && <TrainingMode autopilot={auto} onSaved={load} />}

      {(message || (waiting > 0 && auto.mode === "manual")) && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded border border-[#30363d] bg-[#0d1117] p-2 text-xs">
          {waiting > 0 && auto.mode === "manual" && (
            <button type="button" disabled={approving} onClick={approveClean} className="rounded bg-[#238636] px-2 py-1 text-white disabled:opacity-50">
              {approving ? "Approving…" : `Approve ${waiting} clean record(s)`}
            </button>
          )}
          {message && <span className="text-[#3fb950]">{message}</span>}
        </div>
      )}

      {compact ? (
        <Link to="/ml-ops" className="text-xs text-[#58a6ff] hover:underline">Training settings</Link>
      ) : (
        <details>
          <summary className="cursor-pointer text-xs text-[#58a6ff]">Advanced</summary>
          <div className="mt-3 space-y-3">
            {data.collector && <TrainingCollector collector={data.collector} onSaved={load} />}

            <div className="text-xs text-[#8b949e]">
              {data.blockers?.length > 0 && (
                <>
                  <p>Still missing for a training:</p>
                  <ul className="mb-2 list-disc pl-5">{data.blockers.map((b) => <li key={b}>{b}</li>)}</ul>
                </>
              )}
              <p>
                Records: {funnel.total_records ?? 0} in total · {funnel.by_admin_status?.APPROVED ?? 0} approved ·
                {" "}{waiting} clean and waiting · {funnel.suspicious ?? 0} suspicious ·
                {" "}{funnel.below_validation_score ?? 0} with too little evidence (score below {req.min_validation_score}).
                {" "}A new model is used only if it passes the quality check.
              </p>
            </div>

            {groups.length > 0 && (
              <div className="max-h-64 overflow-auto rounded border border-[#30363d]">
                <table className="w-full text-xs">
                  <thead className="sticky top-0 bg-[#161b22] text-left text-[#8b949e]">
                    <tr><th className="p-2">Trained on</th><th>Timeframe</th><th>Style</th><th>Records</th><th>Days</th><th>Wins</th><th>Status</th></tr>
                  </thead>
                  <tbody>
                    {groups.map((g) => (
                      <tr key={`${g.symbol}-${g.interval}-${g.trading_style}`} className="border-t border-[#30363d]">
                        <td className="p-2" title={Object.entries(g.pairs || {}).map(([p, n]) => `${p}: ${n}`).join(", ")}>{g.scope_label}</td><td>{g.interval}</td><td>{g.trading_style}</td>
                        <td>{g.records} / {minGroup}</td>
                        <td>{g.span_days} / {req.min_group_span_days}</td>
                        <td>{g.wins}</td>
                        <td>{g.ready ? <span className="text-[#3fb950]">ready</span> : <span className="text-[#8b949e]">needs more: {g.missing.join(", ")}</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <button
              type="button"
              onClick={() => { setEditing(!editing); setForm({}); }}
              className="text-xs text-[#58a6ff] hover:underline"
            >
              {editing ? "Cancel" : "Change the minimums"}
            </button>
            {editing && (
              <div className="grid gap-2 sm:grid-cols-3">
                {FIELDS.map(([key, label]) => (
                  <label key={key} className="text-xs text-[#8b949e]">
                    {label}
                    <input
                      type="number"
                      min="1"
                      placeholder={String(req[key] ?? "")}
                      value={form[key] ?? ""}
                      onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                      className="mt-1 w-full rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm text-[#e6edf3]"
                    />
                  </label>
                ))}
                <div className="sm:col-span-3">
                  <p className="mb-2 text-xs text-[#8b949e]">
                    Lower minimums train sooner but on less evidence. Models still have to pass the quality check.
                  </p>
                  <button type="button" disabled={saving} onClick={save} className="rounded bg-[#2f81f7] px-3 py-1 text-xs text-white disabled:opacity-50">
                    {saving ? "Saving…" : "Save minimums"}
                  </button>
                </div>
              </div>
            )}
          </div>
        </details>
      )}
      {error && <p className="mt-2 text-xs text-[#f85149]">{error}</p>}
    </section>
  );
}
