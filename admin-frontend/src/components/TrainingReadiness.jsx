import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";
import TrainingCollector from "./TrainingCollector.jsx";

const FIELDS = [
  ["min_total_records", "Approved records (whole dataset)"],
  ["min_markets", "Different markets"],
  ["min_styles", "Different trading styles"],
  ["min_group_records", "Records per pair + timeframe + style (50+)"],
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
 * How many approved training records exist vs what a retrain needs.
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

  if (error && !data) return <p className="text-sm text-[#f85149]">Training readiness: {error}</p>;
  if (!data) return <p className="text-sm text-[#8b949e]">Loading training readiness…</p>;

  const req = data.requirements || {};
  const funnel = data.funnel || {};
  const groups = data.groups || [];
  const policy = data.policy || {};
  const waiting = funnel.clean_awaiting_approval || 0;

  return (
    <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4 text-sm">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="font-semibold">Training data readiness</h2>
          <p className="text-xs text-[#8b949e]">
            A retrain trains one model per <strong>pair + timeframe + trading style</strong>. It needs
            {" "}{req.min_total_records} approved records overall from at least {req.min_markets} markets. A
            {" "}pair/timeframe/style gets a model once it has {req.min_train_window_records}+ approved records inside one
            {" "}{req.walk_forward_train_days}-day training window and {req.min_test_window_records}+ in the
            {" "}{req.walk_forward_test_days} days after it (walk-forward test) — in practice about
            {" "}{req.min_train_window_records + req.min_test_window_records} records over {req.min_group_span_days}+ days.
            {" "}A new model only becomes champion if it passes the promotion gate.
          </p>
        </div>
        <span className={`rounded px-2 py-0.5 text-xs ${data.can_train ? "bg-[#1a3a24] text-[#3fb950]" : "bg-[#3b2e0b] text-[#e3b341]"}`}>
          {data.running ? "RETRAIN RUNNING" : data.can_train ? "READY TO TRAIN" : "NOT ENOUGH DATA YET"}
        </span>
      </div>

      <div className="mb-3 grid gap-3 sm:grid-cols-3">
        <div>
          <div className="flex justify-between text-xs"><span>Approved records</span><span>{data.eligible_records} / {req.min_total_records}</span></div>
          <Bar value={data.eligible_records} target={req.min_total_records} />
        </div>
        <div>
          <div className="flex justify-between text-xs"><span>Markets</span><span>{data.markets.length} / {req.min_markets}</span></div>
          <Bar value={data.markets.length} target={req.min_markets} />
        </div>
        <div>
          <div className="flex justify-between text-xs"><span>Model groups ready</span><span>{data.groups_ready}</span></div>
          <Bar value={data.groups_ready} target={1} />
        </div>
      </div>

      {data.blockers?.length > 0 && (
        <ul className="mb-3 list-disc pl-5 text-xs text-[#e3b341]">
          {data.blockers.map((b) => <li key={b}>{b}</li>)}
        </ul>
      )}

      <p className="mb-3 text-xs text-[#8b949e]">
        All training records: {funnel.total_records ?? 0} ·
        approved by status {funnel.by_admin_status?.APPROVED ?? 0} ·
        flagged suspicious {funnel.suspicious ?? 0} ·
        automatic score below {req.min_validation_score} {funnel.below_validation_score ?? 0}.
        {" "}A record counts once it is approved, not suspicious, and either scores {req.min_validation_score}+
        {" "}(market replay + SL/TP outcome + realized R) or you approved it on Training records.
      </p>

      {(waiting > 0 || message) && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded border border-[#30363d] bg-[#0d1117] p-2 text-xs">
          {waiting > 0 && (
            <>
              <span>
                <strong>{waiting}</strong> clean, market-verified record(s) wait for your approval
                {policy.auto_approve_clean_records ? "" : " (auto-approve is off in Thresholds → training)"}.
              </span>
              <button type="button" disabled={approving} onClick={approveClean} className="rounded bg-[#238636] px-2 py-1 text-white disabled:opacity-50">
                {approving ? "Approving…" : `Approve ${waiting} clean record(s)`}
              </button>
            </>
          )}
          {message && <span className="text-[#3fb950]">{message}</span>}
        </div>
      )}

      {!compact && data.collector && <TrainingCollector collector={data.collector} onSaved={load} />}

      {!compact && groups.length > 0 && (
        <div className="mb-3 max-h-64 overflow-auto rounded border border-[#30363d]">
          <table className="w-full text-xs">
            <thead className="sticky top-0 bg-[#161b22] text-left text-[#8b949e]">
              <tr><th className="p-2">Pair</th><th>Timeframe</th><th>Style</th><th>Records</th><th>Span (days)</th><th>Best training window</th><th>Wins</th><th>Status</th></tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <tr key={`${g.symbol}-${g.interval}-${g.trading_style}`} className="border-t border-[#30363d]">
                  <td className="p-2">{g.symbol}</td><td>{g.interval}</td><td>{g.trading_style}</td>
                  <td>{g.records}</td>
                  <td>{g.span_days} / {req.min_group_span_days}</td>
                  <td>{g.best_train_window_records} / {req.min_train_window_records}</td>
                  <td>{g.wins}</td>
                  <td>{g.ready ? <span className="text-[#3fb950]">ready</span> : <span className="text-[#8b949e]">collecting</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {!compact && (
        <div>
          <button
            type="button"
            onClick={() => { setEditing(!editing); setForm({}); }}
            className="text-xs text-[#58a6ff] hover:underline"
          >
            {editing ? "Cancel" : "Change the minimums"}
          </button>
          {editing && (
            <div className="mt-2 grid gap-2 sm:grid-cols-3">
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
                  Lower minimums train sooner but on less evidence; models still have to pass the promotion gate.
                </p>
                <button type="button" disabled={saving} onClick={save} className="rounded bg-[#2f81f7] px-3 py-1 text-xs text-white disabled:opacity-50">
                  {saving ? "Saving…" : "Save minimums"}
                </button>
              </div>
            </div>
          )}
          {error && <p className="mt-2 text-xs text-[#f85149]">{error}</p>}
        </div>
      )}
    </section>
  );
}
