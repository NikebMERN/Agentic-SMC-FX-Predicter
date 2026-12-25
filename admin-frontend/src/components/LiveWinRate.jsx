import { useEffect, useState } from "react";
import { api } from "../api/client.js";

const POLL_MS = 30000;
const pct = (value) => (value == null ? "—" : `${(value * 100).toFixed(1)}%`);

/** Win rate of each model on trades made after its training; refreshes by itself. */
export default function LiveWinRate({ refreshKey = 0 }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [updated, setUpdated] = useState(null);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      if (document.hidden) return;
      try {
        const d = await api("/ml/live-win-rate");
        if (!alive) return;
        setData(d);
        setUpdated(new Date());
        setError("");
      } catch (e) {
        if (alive) setError(e.message);
      }
    };
    load();
    const id = window.setInterval(load, POLL_MS);
    document.addEventListener("visibilitychange", load);
    return () => {
      alive = false;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", load);
    };
  }, [refreshKey]);

  const models = data?.models || [];
  return (
    <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">Live win rate</h2>
        {updated && <span className="text-xs text-[#8b949e]">Updated {updated.toLocaleTimeString()}, every 30 seconds</span>}
      </div>
      <p className="mt-1 text-xs text-[#8b949e]">
        Finished setups made after each model was trained. A good model&apos;s win rate is clearly above
        {" "}&ldquo;all setups&rdquo;, the result without a model.
      </p>
      {error && <p className="mt-2 text-xs text-[#f85149]">Live win rate: {error}</p>}
      {!data && !error && <p className="mt-2 text-[#8b949e]">Loading…</p>}
      {data && !models.length && <p className="mt-2 text-[#8b949e]">No models yet. The win rate appears after the first training.</p>}
      {models.length > 0 && (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-[#8b949e]">
              <tr>
                <th className="py-1 pr-3">Model</th><th className="pr-3">Trained on</th><th className="pr-3">Win rate</th>
                <th className="pr-3">Won / lost</th><th className="pr-3">Last {data.recent}</th><th className="pr-3">All setups</th>
                <th className="pr-3">Average R</th><th>Test win rate</th>
              </tr>
            </thead>
            <tbody>
              {models.map((m) => (
                <tr key={m.id} className="border-t border-[#30363d] align-top">
                  <td className="py-2 pr-3">
                    {m.name}
                    <div className={`text-xs ${m.is_champion ? "text-[#3fb950]" : "text-[#8b949e]"}`}>{m.is_champion ? "in use" : "not in use"}</div>
                  </td>
                  <td className="pr-3">{m.scope_label}<div className="text-xs text-[#8b949e]">{m.interval} · {m.trading_style}</div></td>
                  {m.available ? (
                    <>
                      <td className="pr-3">
                        <span className="text-base font-semibold">{pct(m.win_rate)}</span>
                        {!m.reliable && <div className="text-xs text-[#e3b341]">{m.accepted} of {data.min_reliable} trades needed to judge</div>}
                      </td>
                      <td className="pr-3">{m.wins} / {m.losses}</td>
                      <td className="pr-3">{pct(m.recent_win_rate)}</td>
                      <td className="pr-3">{pct(m.baseline_win_rate)}<div className="text-xs text-[#8b949e]">{m.finished_setups} setups</div></td>
                      <td className="pr-3">{m.average_r == null ? "—" : m.average_r.toFixed(2)}</td>
                    </>
                  ) : <td colSpan={5} className="pr-3 text-xs text-[#f85149]">The model file is not on this server.</td>}
                  <td>{pct(m.test_win_rate)}<div className="text-xs text-[#8b949e]">{m.test_accepted ?? 0} accepted</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
