import { useEffect, useState } from "react";
import { api } from "../api/client.js";

export default function PerformancePage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // Prefer user history stats; fall back gracefully
        const hist = await api("/my/history?limit=100").catch(() => null);
        if (!cancelled) {
          setData({
            reviews: hist?.reviews || hist?.items || [],
            stats: hist?.stats || hist?.stats_24h || {},
          });
        }
      } catch (exc) {
        if (!cancelled) setError(String(exc.message || exc));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const reviews = data?.reviews || [];
  const wins = reviews.filter((r) => String(r.outcome || r.user_feedback || "").toLowerCase().includes("success") || r.outcome === "win").length;
  const n = reviews.length;
  const wr = n ? (wins / n) * 100 : 0;

  return (
    <div className="mx-auto max-w-5xl px-4 py-8 text-slate-200">
      <h1 className="text-2xl font-semibold">Performance</h1>
      <p className="mt-1 text-sm text-slate-400">
        Equity-style view of your recent signals. Probabilistic only — not financial advice.
      </p>
      {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
      <div className="mt-6 grid gap-3 sm:grid-cols-3">
        <div className="rounded border border-slate-700 bg-slate-900 p-4">
          <div className="text-xs uppercase text-slate-500">Signals</div>
          <div className="mt-1 text-2xl font-semibold">{n}</div>
        </div>
        <div className="rounded border border-slate-700 bg-slate-900 p-4">
          <div className="text-xs uppercase text-slate-500">Win rate</div>
          <div className="mt-1 text-2xl font-semibold">{wr.toFixed(0)}%</div>
        </div>
        <div className="rounded border border-slate-700 bg-slate-900 p-4">
          <div className="text-xs uppercase text-slate-500">Sample note</div>
          <div className="mt-1 text-sm text-slate-400">
            Calibration improves as outcomes accumulate (n≥8 recommended).
          </div>
        </div>
      </div>
      <div className="mt-6 overflow-x-auto rounded border border-slate-700">
        <table className="min-w-full text-left text-sm">
          <thead className="bg-slate-900 text-xs uppercase text-slate-500">
            <tr>
              <th className="px-3 py-2">Pair</th>
              <th className="px-3 py-2">Action</th>
              <th className="px-3 py-2">Confidence</th>
              <th className="px-3 py-2">Setup</th>
              <th className="px-3 py-2">Outcome</th>
            </tr>
          </thead>
          <tbody>
            {reviews.slice(0, 40).map((r) => (
              <tr key={r.id || `${r.symbol}-${r.created_at}`} className="border-t border-slate-800">
                <td className="px-3 py-2">{r.symbol || r.pair}</td>
                <td className="px-3 py-2">{r.predicted_action || r.action}</td>
                <td className="px-3 py-2">
                  {r.predicted_confidence != null
                    ? `${(r.predicted_confidence * 100).toFixed(0)}%`
                    : r.confidence_score ?? "—"}
                </td>
                <td className="px-3 py-2 text-slate-400">{r.setup_name || r.named_setup || "—"}</td>
                <td className="px-3 py-2">{r.outcome || r.user_feedback || "—"}</td>
              </tr>
            ))}
            {!reviews.length && (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-center text-slate-500">
                  No history yet — run analyzes from Predict.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
