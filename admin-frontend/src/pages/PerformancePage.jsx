import { useEffect, useState } from "react";
import { api } from "../api/client.js";
import PageAlerts from "../components/PageAlerts.jsx";
import EquityChart from "../components/EquityChart.jsx";

const GROUPS = [
  ["market", "Market"],
  ["pairs", "Currency Pair"],
  ["strategies", "Strategy"],
  ["timeframes", "Timeframe"],
];

function MetricTable({ title, rows }) {
  return (
    <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
      <h2 className="mb-3 font-medium">{title} performance</h2>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="text-[#8b949e]">
            <tr><th className="pb-2">Name</th><th>Signals</th><th>Win rate</th><th>Profit factor</th><th>Expectancy</th><th>Sharpe</th><th>Max DD</th></tr>
          </thead>
          <tbody>
            {(rows || []).map((row) => (
              <tr key={row.name} className="border-t border-[#30363d]">
                <td className="py-2 font-medium">{row.name}</td>
                <td>{row.signals}</td>
                <td>{row.win_rate == null ? "—" : `${(row.win_rate * 100).toFixed(1)}%`}</td>
                <td>{row.profit_factor?.toFixed?.(2) ?? "—"}</td>
                <td>{row.expectancy?.toFixed?.(3) ?? "—"} R</td>
                <td>{row.sharpe_ratio?.toFixed?.(2) ?? "—"}</td>
                <td>{row.max_drawdown?.toFixed?.(2) ?? "—"} R</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export default function PerformancePage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [curve, setCurve] = useState(null);
  const [days, setDays] = useState(90);
  useEffect(() => {
    api("/performance/overview").then(setData).catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    api(`/performance/curve?days=${days}`).then(setCurve).catch(() => setCurve(null));
  }, [days]);
  const s = curve?.summary;
  if (error) return <PageAlerts error={error} />;
  if (!data) return <p className="text-[#8b949e]">Loading…</p>;
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Performance Intelligence</h1>
        <p className="text-sm text-[#8b949e]">Verified outcomes grouped across institutional execution dimensions.</p>
      </div>
      <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-medium">Platform equity curve (all users, R)</h2>
          <div className="flex gap-1">
            {[7, 30, 90, 365].map((d) => (
              <button
                key={d}
                onClick={() => setDays(d)}
                className={`rounded px-2 py-0.5 text-xs ${days === d ? "bg-[#2f81f7] text-white" : "border border-[#30363d] text-[#8b949e]"}`}
              >
                {d === 365 ? "1Y" : `${d}D`}
              </button>
            ))}
          </div>
        </div>
        {s && (
          <div className="mb-3 grid grid-cols-2 gap-2 text-sm sm:grid-cols-5">
            {[
              ["Net", `${s.total_r > 0 ? "+" : ""}${s.total_r} R`],
              ["Win rate", s.win_rate == null ? "—" : `${Math.round(s.win_rate * 100)}%`],
              ["Profit factor", s.profit_factor ?? "—"],
              ["Max DD", `${s.max_drawdown_r} R`],
              ["Verified / open", `${s.verified} / ${s.pending}`],
            ].map(([k, v]) => (
              <div key={k} className="rounded border border-[#30363d] bg-[#0d1117] p-2">
                <div className="text-[10px] uppercase text-[#8b949e]">{k}</div>
                <div className="font-semibold">{v}</div>
              </div>
            ))}
          </div>
        )}
        <EquityChart points={curve?.equity || []} />
      </section>
      {GROUPS.map(([key, title]) => <MetricTable key={key} title={title} rows={data[key]} />)}
    </div>
  );
}
