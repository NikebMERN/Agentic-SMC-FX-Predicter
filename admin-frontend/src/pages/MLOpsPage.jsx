import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";
import LiveWinRate from "../components/LiveWinRate.jsx";
import PageAlerts from "../components/PageAlerts.jsx";
import TrainingReadiness from "../components/TrainingReadiness.jsx";
import { useRetrain } from "../hooks/useRetrain.js";

const TABS = ["overview", "models", "training", "backtests", "datasets", "promotions", "drift"];
const metric = (value, digits = 3) => value == null ? "—" : Number(value).toFixed(digits);

function statusLabel(row) {
  if (row?.is_champion || row?.status === "champion" || row?.status === "ACTIVE") return "champion";
  if (row?.status === "challenger" || row?.status === "CANDIDATE") return "challenger";
  if (row?.status === "retired" || row?.status === "ARCHIVED") return "retired";
  return row?.status || "—";
}

/** matrix = [[losses predicted as loss, as win], [wins predicted as loss, as win]] */
function ConfusionMatrix({ matrix }) {
  if (!Array.isArray(matrix) || matrix.length !== 2) {
    return <p className="text-xs text-[#8b949e]">No prediction breakdown recorded.</p>;
  }
  return (
    <table className="self-start rounded bg-[#0d1117] text-xs">
      <thead className="text-left text-[#8b949e]">
        <tr><th className="p-2">Test trades</th><th className="p-2">Model said loss</th><th className="p-2">Model said win</th></tr>
      </thead>
      <tbody>
        {["Lost", "Won"].map((name, i) => (
          <tr key={name}><td className="p-2 text-[#8b949e]">{name}</td><td className="p-2">{matrix[i][0]}</td><td className="p-2">{matrix[i][1]}</td></tr>
        ))}
      </tbody>
    </table>
  );
}

export default function MLOpsPage() {
  const [tab, setTab] = useState("overview");
  const [data, setData] = useState({ versions: [], runs: [], backtests: [], monitoring: null });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [warning, setWarning] = useState("");
  const [readinessKey, setReadinessKey] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [versions, runs, backtests, monitoring] = await Promise.all([
        api("/ml/model-versions"), api("/ml/training-runs"),
        api("/ml/backtests"), api("/ml/monitoring"),
      ]);
      setData({
        versions: versions.versions || [],
        runs: runs.runs || [],
        backtests: backtests.backtests || [],
        monitoring,
      });
      setError("");
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function activate(id) {
    if (!window.confirm(`Rollback / activate model version ${id} as champion?`)) return;
    try {
      await api(`/ml/model-versions/${id}/activate`, { method: "POST" });
      setNotice(`Model ${id} is now champion. Previous champion was retired (rollback available).`);
      load();
    } catch (e) { setError(e.message); }
  }

  const { start: startRetrain, running: retraining } = useRetrain({
    onFinish: (_run, summary) => {
      setNotice(""); setWarning(""); setError("");
      if (summary.level === "success") setNotice(summary.text);
      else if (summary.level === "warning") setWarning(summary.text);
      else setError(summary.text);
      setReadinessKey((k) => k + 1);
      load();
    },
  });

  async function retrain() {
    setNotice(""); setWarning(""); setError("");
    try {
      const res = await startRetrain("/ml/retrain-now", {});
      setNotice(`Retrain #${res.run_id} started — this page updates when it finishes.`);
      load();
    } catch (e) { setError(e.message); }
  }

  async function setDefaults() {
    if (!window.confirm(
      "Set all training settings to the recommended defaults?\n\n"
      + "Automatic mode, retrain after 50 new records or 7 days, collection on with the 20 recommended pairs, "
      + "and the standard minimums. Your records and models are kept."
    )) return;
    setNotice(""); setWarning(""); setError("");
    try {
      const res = await api("/ml/training-defaults", { method: "POST", body: "{}" });
      setNotice(res.message);
      setReadinessKey((k) => k + 1);
    } catch (e) { setError(e.message); }
  }

  const monitoring = data.monitoring || {};
  const champions = data.versions.filter((item) => statusLabel(item) === "champion").length;
  const driftEntries = Object.entries(monitoring.drift_status || {});

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">ML Monitoring</h1>
          <p className="text-sm text-[#8b949e]">Champion/challenger registry, drift PSI, shadow feedback, promotion.</p>
        </div>
        <div className="flex gap-2">
          <button type="button" onClick={setDefaults} className="rounded border border-[#30363d] px-4 py-2 text-sm">
            Set to default
          </button>
          <button type="button" onClick={retrain} disabled={retraining} className="rounded bg-[#238636] px-4 py-2 text-sm text-white disabled:opacity-50">
            {retraining ? "Retraining…" : "Retrain now"}
          </button>
        </div>
      </div>
      <PageAlerts error={error} notice={notice} warning={warning} onClearNotice={() => setNotice("")} onClearWarning={() => setWarning("")} />
      <div className="flex flex-wrap gap-2 border-b border-[#30363d] pb-2">
        {TABS.map((name) => (
          <button key={name} type="button" onClick={() => setTab(name)}
            className={`rounded px-3 py-1 text-sm capitalize ${tab === name ? "bg-[#21262d]" : "text-[#8b949e]"}`}>
            {name}
          </button>
        ))}
      </div>
      {loading && <p className="text-sm text-[#8b949e]">Loading…</p>}

      {tab === "overview" && (
        <div className="space-y-4">
          <TrainingReadiness refreshKey={readinessKey} />
          <LiveWinRate refreshKey={readinessKey} />
          <div className="grid gap-3 md:grid-cols-4">
            {[
              ["Dataset size", monitoring.dataset_size || 0],
              ["Training dataset", monitoring.training_dataset_size || 0],
              ["Feedback", monitoring.feedback_total || 0],
              ["Shadow setups", monitoring.shadow_count || 0],
              ["Champions", champions],
              ["Paused (drift)", driftEntries.length],
              ["Training runs", data.runs.length],
              ...Object.entries(monitoring.tiers || {}).map(([key, value]) => [key.replaceAll("_", " "), value]),
            ].map(([label, value]) => (
              <div key={label} className="rounded border border-[#30363d] bg-[#161b22] p-4">
                <div className="text-2xl font-semibold">{value}</div>
                <div className="text-xs text-[#8b949e]">{label}</div>
              </div>
            ))}
          </div>

          <div>
            <h2 className="mb-2 text-sm font-semibold text-[#8b949e]">Champion vs latest challenger</h2>
            <div className="space-y-2">
              {(monitoring.champion_vs_challenger || []).map((row) => (
                <article key={`${row.symbol}-${row.interval}-${row.trading_style}`} className="rounded border border-[#30363d] bg-[#161b22] p-3 text-sm">
                  <div className="font-medium">{row.symbol} · {row.interval} · {row.trading_style}</div>
                  <div className="mt-2 grid gap-2 md:grid-cols-2">
                    <div>
                      <div className="text-xs text-[#3fb950]">Champion #{row.champion?.id ?? "—"}</div>
                      <div className="text-xs text-[#8b949e]">
                        F1 {metric(row.champion?.metrics?.f1)} · PF {metric(row.champion?.metrics?.profit_factor, 2)} ·
                        Exp {metric(row.champion?.metrics?.expectancy)} · DD {metric(row.champion?.metrics?.max_drawdown, 2)}
                      </div>
                    </div>
                    <div>
                      <div className="text-xs text-[#2f81f7]">Challenger #{row.challenger?.id ?? "—"}</div>
                      <div className="text-xs text-[#8b949e]">
                        F1 {metric(row.challenger?.metrics?.f1)} · PF {metric(row.challenger?.metrics?.profit_factor, 2)} ·
                        Exp {metric(row.challenger?.metrics?.expectancy)} · DD {metric(row.challenger?.metrics?.max_drawdown, 2)}
                      </div>
                    </div>
                  </div>
                </article>
              ))}
              {!(monitoring.champion_vs_challenger || []).length && (
                <p className="text-sm text-[#8b949e]">No champion/challenger pairs yet.</p>
              )}
            </div>
          </div>
        </div>
      )}

      {tab === "models" && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-[#8b949e]"><tr><th className="pb-2">Name</th><th>Trained on</th><th>Status</th><th>Precision</th><th>Recall</th><th>F1</th><th>PF</th><th>Expectancy</th><th>Sharpe</th><th>Max DD</th><th /></tr></thead>
            <tbody>{data.versions.map((row) => (
              <tr key={row.id} className="border-t border-[#30363d]">
                <td className="py-2">{row.name}</td><td>{row.market_label} · {row.interval} · {row.trading_style}</td><td>{statusLabel(row)}</td>
                <td>{metric(row.precision)}</td><td>{metric(row.recall)}</td><td>{metric(row.f1)}</td>
                <td>{metric(row.metrics?.profit_factor, 2)}</td><td>{metric(row.metrics?.expectancy)}</td>
                <td>{metric(row.metrics?.sharpe_ratio, 2)}</td><td>{metric(row.metrics?.max_drawdown, 2)}</td>
                <td>{statusLabel(row) !== "champion" && <button type="button" onClick={() => activate(row.id)} className="text-[#2f81f7]">Rollback / activate</button>}</td>
              </tr>
            ))}
            {!data.versions.length && <tr><td colSpan={11} className="py-3 text-[#8b949e]">No meta-models trained yet. Predictions run rule-only (with a confidence cap) until a retrain creates one.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "training" && (
        <table className="w-full text-left text-sm">
          <thead className="text-[#8b949e]"><tr><th className="pb-2">ID</th><th>Type</th><th>Status</th><th>Groups</th><th>Started (UTC)</th><th>Candidates</th><th>Promoted</th><th>Details</th></tr></thead>
          <tbody>{data.runs.map((row) => (
            <tr key={row.id} className="border-t border-[#30363d] align-top">
              <td className="py-2">{row.id}</td><td>{row.run_type}</td>
              <td className={row.status === "FAILED" ? "text-[#f85149]" : row.status === "SKIPPED" ? "text-[#e3b341]" : row.status === "RUNNING" ? "text-[#58a6ff]" : "text-[#3fb950]"}>{row.status}</td>
              <td>{row.pairs_processed}</td><td>{row.started_at?.slice?.(0, 19).replace("T", " ") || "—"}</td>
              <td>{row.models_created}</td><td>{row.models_promoted}</td>
              <td className="max-w-md text-xs">
                {row.error_message && <div className={row.status === "SKIPPED" ? "text-[#e3b341]" : "text-[#f85149]"}>{row.error_message}</div>}
                {(row.notes || []).map((n) => <div key={n} className="text-[#8b949e]">{n}</div>)}
                {!row.error_message && !(row.notes || []).length && "—"}
              </td>
            </tr>
          ))}
          {!data.runs.length && <tr><td colSpan={8} className="py-3 text-[#8b949e]">No training runs yet.</td></tr>}
          </tbody>
        </table>
      )}

      {tab === "backtests" && (
        <div className="space-y-3">
          {!data.backtests.length && <p className="text-sm text-[#8b949e]">No walk-forward backtests yet — each trained candidate gets one.</p>}
          {data.backtests.map((row) => (
          <article key={row.id} className="rounded border border-[#30363d] bg-[#161b22] p-4 text-sm">
            <div className="flex justify-between"><strong>{row.symbol} · {row.interval}</strong><span>{row.passed_promotion_gate ? "PASS" : "NOT PROMOTED"}</span></div>
            <div className="mt-2 grid gap-2 md:grid-cols-4">
              {[
                ["Precision", metric(row.precision)], ["Recall", metric(row.recall)], ["F1", metric(row.f1)],
                ["Profit factor", metric(row.profit_factor, 2)], ["Expectancy", metric(row.expectancy)],
                ["Sharpe", metric(row.sharpe_ratio, 2)], ["Maximum drawdown", metric(row.max_drawdown, 2)],
              ].map(([label, value]) => <div key={label}><span className="text-[#8b949e]">{label}: </span>{value}</div>)}
            </div>
            <div className="mt-3 grid gap-4 md:grid-cols-2">
              <ConfusionMatrix matrix={row.confusion_matrix} />
              <div>{(row.feature_importance || []).slice(0, 10).map((item) => (
                <div key={item.feature} className="mb-1 flex justify-between text-xs"><span>{item.feature}</span><span>{metric(item.importance, 4)}</span></div>
              ))}</div>
            </div>
          </article>
        ))}</div>
      )}

      {tab === "datasets" && !(monitoring.datasets || []).length && (
        <p className="text-sm text-[#8b949e]">No dataset snapshots yet — a retrain that trains saves one.</p>
      )}
      {tab === "datasets" && (
        <table className="w-full text-left text-sm">
          <thead className="text-[#8b949e]"><tr><th className="pb-2">Version</th><th>Tier</th><th>Records</th><th>Status</th><th>Hash</th><th>Created</th></tr></thead>
          <tbody>{(monitoring.datasets || []).map((row) => (
            <tr key={row.id} className="border-t border-[#30363d]"><td className="py-2">{row.version_tag}</td><td>{row.tier}</td><td>{row.record_count}</td><td>{row.status}</td><td className="font-mono text-xs">{row.content_hash?.slice(0, 12)}</td><td>{row.created_at?.slice?.(0, 19)}</td></tr>
          ))}</tbody>
        </table>
      )}

      {tab === "promotions" && (
        <div className="space-y-3">
          {!(monitoring.promotion_history || []).length && <p className="text-sm text-[#8b949e]">No promotion decisions yet.</p>}
          {(monitoring.promotion_history || []).map((row) => (
          <article key={row.id} className="rounded border border-[#30363d] bg-[#161b22] p-4 text-sm">
            <div className="flex justify-between"><strong>Candidate #{row.candidate_model_version_id}</strong><span className={row.statistically_better ? "text-[#3fb950]" : "text-[#f85149]"}>{row.statistically_better ? "IMPROVED" : "REJECTED"}</span></div>
            <p className="mt-1 text-xs text-[#8b949e]">{(row.reasons || []).join("; ") || "All promotion gates passed"}</p>
          </article>
        ))}</div>
      )}

      {tab === "drift" && (
        <div className="space-y-3">
          {!driftEntries.length && <p className="text-sm text-[#8b949e]">No pairs currently paused for drift.</p>}
          {driftEntries.map(([key, info]) => (
            <article key={key} className="rounded border border-[#30363d] bg-[#161b22] p-4 text-sm">
              <div className="flex justify-between">
                <strong>{key}</strong>
                <span className="text-[#f85149]">PAUSED</span>
              </div>
              <p className="mt-1 text-xs text-[#8b949e]">{info.reason}</p>
              <div className="mt-2 grid gap-2 md:grid-cols-4 text-xs">
                <div>Win rate: {metric(info.metrics?.win_rate)}</div>
                <div>Expectancy: {metric(info.metrics?.expectancy)}</div>
                <div>PSI: {metric(info.metrics?.psi)}</div>
                <div>Feature: {info.metrics?.max_psi_feature || "—"}</div>
              </div>
              <p className="mt-2 text-xs text-[#8b949e]">Paused at {info.paused_at || "—"} · re-enable only after passing promotion</p>
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
