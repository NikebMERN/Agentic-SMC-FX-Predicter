import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";
import LiveWinRate from "../components/LiveWinRate.jsx";
import PageAlerts from "../components/PageAlerts.jsx";
import TrainingReadiness from "../components/TrainingReadiness.jsx";
import { usePageLoad } from "../hooks/usePageLoad.js";
import { useRetrain } from "../hooks/useRetrain.js";

const SCOPES = [
  ["", "All models"],
  ["currency", "Currencies only (FX-)"],
  ["gold", "Gold only (XAU-)"],
  ["both", "Currencies + gold (MIX-)"],
];

const metric = (value, digits = 3) => (value == null ? "—" : Number(value).toFixed(digits));

function StatusBadge({ row }) {
  if (row.is_champion) return <span className="rounded bg-[#1a3a24] px-2 py-0.5 text-xs text-[#3fb950]">CHAMPION</span>;
  if (row.status === "retired") return <span className="text-xs text-[#8b949e]">retired</span>;
  return <span className="text-xs text-[#58a6ff]">{row.status || "candidate"}</span>;
}

export default function ModelsPage() {
  const [symbol, setSymbol] = useState("EURUSD");
  const [scope, setScope] = useState("");
  const [versions, setVersions] = useState([]);
  const [legacy, setLegacy] = useState([]);
  const [showLegacy, setShowLegacy] = useState(false);
  const [backtest, setBacktest] = useState(null);
  const [busy, setBusy] = useState("");
  const [refreshRunning, setRefreshRunning] = useState(false);
  const [notice, setNotice] = useState("");
  const [warning, setWarning] = useState("");
  const [actionError, setActionError] = useState("");
  const [readinessKey, setReadinessKey] = useState(0);

  const loadAll = useCallback(async () => {
    const [v, st] = await Promise.all([
      api("/ml/model-versions"),
      api("/data/refresh/status").catch(() => ({ running: false })),
    ]);
    setVersions(v.versions || []);
    setRefreshRunning(Boolean(st.running));
  }, []);

  const { loading, error, reload } = usePageLoad(loadAll, []);

  function clearAlerts() {
    setNotice(""); setWarning(""); setActionError("");
  }

  const { start: startRetrain, running: retraining } = useRetrain({
    onFinish: (_run, summary) => {
      clearAlerts();
      if (summary.level === "success") setNotice(summary.text);
      else if (summary.level === "warning") setWarning(summary.text);
      else setActionError(summary.text);
      setReadinessKey((k) => k + 1);
      reload();
    },
  });

  useEffect(() => {
    if (!refreshRunning) return undefined;
    const id = window.setInterval(async () => {
      try {
        const st = await api("/data/refresh/status");
        if (!st.running) {
          setRefreshRunning(false);
          setNotice("Refresh of all pairs finished");
        }
      } catch {
        /* keep polling */
      }
    }, 3000);
    return () => window.clearInterval(id);
  }, [refreshRunning]);

  async function run(label, fn) {
    clearAlerts();
    setBusy(label);
    try {
      await fn();
    } catch (e) {
      setActionError(e.message || "Request failed");
    } finally {
      setBusy("");
    }
  }

  const retrain = () => run("retrain", async () => {
    const res = await startRetrain("/models/retrain", scope ? { scope } : {});
    setNotice(`Retrain #${res.run_id} started: ${SCOPES.find(([key]) => key === scope)[1]} — this page updates when it finishes.`);
  });

  const refreshPair = () => run("refresh", async () => {
    const r = await api("/data/refresh", { method: "POST", body: JSON.stringify({ symbol }) });
    setNotice(r.message || `${symbol} refreshed`);
  });

  const refreshAll = () => {
    if (!confirm("Download fresh candles for ALL pairs in the background? This uses your data-provider quota.")) return;
    run("refresh-all", async () => {
      await api("/data/refresh", { method: "POST", body: JSON.stringify({ all: true }) });
      setRefreshRunning(true);
      setNotice("Refresh of all pairs started");
    });
  };

  const runBacktest = () => run("backtest", async () => {
    setBacktest(null);
    const r = await api("/backtest", { method: "POST", body: JSON.stringify({ symbol, fetch: false }) });
    setBacktest(r);
    if (r.error) setWarning(r.error);
    else setNotice(`Rule backtest for ${symbol} saved — see Dashboard → Performance.`);
  });

  const activate = (row) => {
    if (!confirm(`Make ${row.name} the champion for ${row.market_label} ${row.interval} ${row.trading_style}? The current champion is retired (you can switch back).`)) return;
    run("activate", async () => {
      await api(`/ml/model-versions/${row.id}/activate`, { method: "POST" });
      setNotice(`${row.name} is now the champion for ${row.market_label} ${row.interval} ${row.trading_style}`);
      await reload();
    });
  };

  const rename = (row) => {
    const name = window.prompt("Model display name (1–64 characters)", row.name || "");
    if (!name?.trim()) return;
    run("rename", async () => {
      await api(`/models/versions/${row.id}/name`, { method: "PATCH", body: JSON.stringify({ name: name.trim() }) });
      setNotice("Model name updated");
      await reload();
    });
  };

  const loadLegacy = () => run("legacy", async () => {
    const d = await api("/models");
    setLegacy((d.models || []).filter((m) => m.source === "legacy"));
    setShowLegacy(true);
  });

  const deleteLegacy = (file) => {
    if (!confirm(`Delete ${file}? This removes the file from the server.`)) return;
    run("delete", async () => {
      await api(`/models/${encodeURIComponent(file)}`, { method: "DELETE" });
      setLegacy((items) => items.filter((m) => m.file !== file));
      setNotice(`${file} deleted`);
    });
  };

  const btn = "rounded border border-[#30363d] px-3 py-1 text-sm disabled:opacity-50";

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold">Models &amp; data</h1>
        <p className="text-sm text-[#8b949e]">
          Predictions always combine the SMC/ICT rules with the <strong>champion meta-model</strong> for the
          {" "}market, timeframe and style when one exists: gold uses the XAU- model, currencies the FX- model, and
          {" "}both fall back to the combined MIX- model. Retraining learns from approved training records
          {" "}(real signal outcomes) and only promotes a new model that passes the walk-forward gate.
        </p>
      </div>

      <PageAlerts
        error={error || actionError}
        notice={notice}
        warning={warning}
        onClearNotice={() => setNotice("")}
        onClearWarning={() => setWarning("")}
      />

      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[#30363d] bg-[#161b22] p-3">
        <select
          value={scope}
          onChange={(e) => setScope(e.target.value)}
          aria-label="Models to retrain"
          className="rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm"
        >
          {SCOPES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <button type="button" onClick={retrain} disabled={retraining || !!busy} className="rounded bg-[#2f81f7] px-3 py-1 text-sm text-white disabled:opacity-50">
          {retraining ? "Retraining…" : "Retrain"}
        </button>
        <span className="mx-1 h-5 w-px bg-[#30363d]" />
        <input
          value={symbol}
          onChange={(e) => setSymbol(e.target.value.toUpperCase().replace(/[^A-Z]/g, "").slice(0, 6))}
          aria-label="Pair"
          className="w-28 rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm"
        />
        <button type="button" onClick={refreshPair} disabled={!!busy || symbol.length !== 6} className={btn}>
          {busy === "refresh" ? "Refreshing…" : "Refresh candles"}
        </button>
        <button type="button" onClick={refreshAll} disabled={refreshRunning || !!busy} className={btn}>
          {refreshRunning ? "Refreshing all…" : "Refresh all pairs"}
        </button>
        <button type="button" onClick={runBacktest} disabled={!!busy || symbol.length !== 6} className={btn}>
          {busy === "backtest" ? "Backtesting…" : "Rule backtest"}
        </button>
        <button type="button" onClick={reload} disabled={loading} className={btn}>{loading ? "Loading…" : "Reload"}</button>
      </div>

      {backtest && !backtest.error && (
        <div className="rounded-lg border border-[#30363d] bg-[#161b22] p-4 text-sm">
          <h2 className="mb-2 font-medium">Rule backtest — {backtest.symbol}</h2>
          <div className="grid gap-1 text-[#8b949e] sm:grid-cols-2 lg:grid-cols-4">
            <span>Trades: {backtest.trades ?? 0}</span>
            <span>Win rate: {((backtest.win_rate ?? 0) * 100).toFixed(1)}%</span>
            <span>Avg RR: {backtest.avg_rr ?? "—"}</span>
            <span>Max drawdown: {backtest.max_drawdown_pct ?? "—"}%</span>
          </div>
          {!backtest.trades && (
            <p className="mt-2 text-xs text-[#8b949e]">No setup met the rules in the tested candles — try another pair or refresh candles first.</p>
          )}
        </div>
      )}

      <LiveWinRate refreshKey={readinessKey} />

      <TrainingReadiness refreshKey={readinessKey} compact />

      <section>
        <h2 className="mb-2 text-sm font-semibold text-[#8b949e]">Meta-model registry</h2>
        <div className="max-h-96 overflow-auto rounded-lg border border-[#30363d]">
          <table className="w-full text-sm [&_td]:pr-3 [&_th]:pr-3">
            <thead className="sticky top-0 bg-[#161b22] text-left text-[#8b949e]">
              <tr>
                <th className="p-2">Name</th><th>Trained on</th><th>Created</th><th>Samples</th>
                <th>Precision</th><th>F1</th><th title="Walk-forward test: win rate of the setups the model accepted">Test win rate</th><th>Status</th><th />
              </tr>
            </thead>
            <tbody>
              {versions.map((v) => (
                <tr key={v.id} className="border-t border-[#30363d]">
                  <td className="p-2">
                    <button type="button" onClick={() => rename(v)} title="Rename" className="text-[#58a6ff] hover:underline">{v.name}</button>
                  </td>
                  <td>{v.market_label} <span className="text-xs text-[#8b949e]">{v.interval} · {v.trading_style}</span></td>
                  <td className="text-xs text-[#8b949e]">{v.created_at ? new Date(`${v.created_at}Z`).toLocaleString() : "—"}</td>
                  <td>{v.samples ?? "—"}</td>
                  <td>{metric(v.precision)}</td>
                  <td>{metric(v.f1)}</td>
                  <td>{v.metrics?.accepted_win_rate != null ? `${(v.metrics.accepted_win_rate * 100).toFixed(1)}%` : "—"}</td>
                  <td><StatusBadge row={v} /></td>
                  <td>
                    {!v.is_champion && (
                      <button type="button" disabled={!!busy} onClick={() => activate(v)} className="rounded bg-[#238636] px-2 py-0.5 text-xs text-white disabled:opacity-50">
                        Make champion
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {!versions.length && !loading && (
                <tr>
                  <td colSpan={9} className="p-3 text-sm text-[#8b949e]">
                    No meta-models yet. Predictions run on the rules alone (confidence capped) until a retrain has
                    {" "}enough approved records — see the readiness panel above.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <button type="button" onClick={showLegacy ? () => setShowLegacy(false) : loadLegacy} className="text-xs text-[#58a6ff] hover:underline">
          {showLegacy ? "Hide legacy model files" : busy === "legacy" ? "Loading legacy files…" : "Show legacy model files (not used by predictions)"}
        </button>
        {showLegacy && (
          <div className="mt-2 overflow-x-auto rounded-lg border border-[#30363d]">
            <table className="w-full text-sm">
              <thead className="text-left text-[#8b949e]">
                <tr><th className="p-2">File</th><th>Pair</th><th>Size</th><th>Modified</th><th>Val acc</th><th /></tr>
              </thead>
              <tbody>
                {legacy.map((m) => (
                  <tr key={m.file} className="border-t border-[#30363d]">
                    <td className="p-2">{m.file}</td>
                    <td>{m.symbol ?? "—"}</td>
                    <td>{m.size_kb != null ? `${(m.size_kb / 1024).toFixed(1)} MB` : "—"}</td>
                    <td className="text-xs text-[#8b949e]">{m.modified ? new Date(m.modified).toLocaleString() : "—"}</td>
                    <td>{m.metrics?.val_accuracy != null ? `${(m.metrics.val_accuracy * 100).toFixed(1)}%` : "—"}</td>
                    <td><button type="button" onClick={() => deleteLegacy(m.file)} className="text-xs text-[#f85149]">Delete</button></td>
                  </tr>
                ))}
                {!legacy.length && <tr><td colSpan={6} className="p-3 text-[#8b949e]">No legacy model files on this server.</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
