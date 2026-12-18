import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "../api/client.js";

const RANGES = [
  { days: 7, label: "7D" },
  { days: 30, label: "30D" },
  { days: 90, label: "90D" },
  { days: 365, label: "1Y" },
];
const AXIS = { stroke: "#64748b", fontSize: 11, tickLine: false, axisLine: false };
const TIP = { contentStyle: { background: "#0f172a", border: "1px solid #334155", borderRadius: 8, fontSize: 12 } };

function Stat({ label, value, sub, tone = "text-slate-100" }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
      <div className="text-[11px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`mt-1 text-2xl font-semibold ${tone}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

function Panel({ title, subtitle, children }) {
  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/40 p-4">
      <h2 className="text-sm font-semibold text-slate-200">{title}</h2>
      {subtitle && <p className="text-xs text-slate-500">{subtitle}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

const fmtDate = (iso) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
const signed = (n, digits = 2) => (n == null ? "—" : `${n > 0 ? "+" : ""}${Number(n).toFixed(digits)}`);

function SignalPerformance({ days }) {
  const [enteredOnly, setEnteredOnly] = useState(false);
  const [unit, setUnit] = useState("r");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api(`/my/performance?days=${days}&entered_only=${enteredOnly}`)
      .then((d) => {
        if (!cancelled) {
          setData(d);
          setError("");
        }
      })
      .catch((err) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [days, enteredOnly]);

  const s = data?.summary;
  const equity = (data?.equity || []).map((p, i) => ({ ...p, n: i + 1, label: fmtDate(p.time) }));
  const useUsd = unit === "usd" && data?.risk_per_trade_usd;
  const key = useUsd ? "cum_usd" : "cum_r";
  const last = equity.length ? equity[equity.length - 1][key] : 0;
  const up = (last || 0) >= 0;

  return (
    <div>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <p className="text-sm text-slate-400">
          Every BUY/SELL signal you received, scored against the market whether you took it or not.
        </p>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5">
            {[
              ["r", "R"],
              ["usd", "$"],
            ].map(([v, l]) => (
              <button
                key={v}
                onClick={() => setUnit(v)}
                disabled={v === "usd" && !data?.risk_per_trade_usd}
                title={v === "usd" && !data?.risk_per_trade_usd ? "Set your balance in Settings to see dollars" : ""}
                className={`rounded-md px-3 py-1 disabled:opacity-40 ${unit === v ? "bg-sky-600 text-white" : "text-slate-300 hover:text-white"}`}
              >
                {l}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-1.5 text-slate-400">
            <input type="checkbox" checked={enteredOnly} onChange={(e) => setEnteredOnly(e.target.checked)} />
            Only trades I entered
          </label>
        </div>
      </div>

      {error && <p className="mt-4 rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">{error}</p>}
      {loading && !data && <p className="mt-6 text-slate-400">Loading performance…</p>}

      {s && (
        <>
          <div className="mt-6 grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
            <Stat
              label="Net result"
              value={useUsd ? `$${signed(s.total_usd)}` : `${signed(s.total_r)} R`}
              tone={s.total_r >= 0 ? "text-green-300" : "text-red-300"}
              sub={data.risk_per_trade_usd ? `1R = $${data.risk_per_trade_usd}` : "R = risk per trade"}
            />
            <Stat
              label="Win rate"
              value={s.win_rate == null ? "—" : `${(s.win_rate * 100).toFixed(0)}%`}
              sub={`${s.wins} W · ${s.losses} L${s.flat ? ` · ${s.flat} flat` : ""}`}
            />
            <Stat label="Profit factor" value={s.profit_factor ?? "—"} sub="gross win ÷ gross loss" />
            <Stat label="Avg per trade" value={s.avg_r == null ? "—" : `${signed(s.avg_r)} R`} />
            <Stat label="Max drawdown" value={`${s.max_drawdown_r} R`} tone="text-amber-300" sub="peak to trough" />
            <Stat label="Signals" value={s.signals} sub={`${s.verified} verified · ${s.pending} open · ${s.entered} entered`} />
          </div>

          {!s.enough_data && (
            <p className="mt-3 rounded-lg border border-slate-800 bg-slate-900/50 px-3 py-2 text-xs text-slate-400">
              Fewer than 20 decided trades: these numbers can swing a lot. They become meaningful as outcomes accumulate.
            </p>
          )}

          {equity.length === 0 ? (
            <div className="mt-6 rounded-2xl border border-dashed border-slate-700 p-10 text-center text-slate-400">
              No verified trades in this period yet.{" "}
              <Link to="/predict" className="text-sky-400 hover:underline">Run an analysis</Link> — outcomes are checked
              against the market automatically.
            </div>
          ) : (
            <div className="mt-6 grid gap-4 lg:grid-cols-3">
              <div className="lg:col-span-2">
                <Panel title={`Equity curve (${useUsd ? "USD" : "R"})`} subtitle="Cumulative result after each verified trade">
                  <ResponsiveContainer width="100%" height={280}>
                    <AreaChart data={equity} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
                      <defs>
                        <linearGradient id="eq" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor={up ? "#22c55e" : "#ef4444"} stopOpacity={0.35} />
                          <stop offset="100%" stopColor={up ? "#22c55e" : "#ef4444"} stopOpacity={0} />
                        </linearGradient>
                      </defs>
                      <CartesianGrid stroke="#1e293b" vertical={false} />
                      <XAxis dataKey="label" {...AXIS} minTickGap={24} />
                      <YAxis {...AXIS} width={48} />
                      <ReferenceLine y={0} stroke="#475569" />
                      <Tooltip
                        {...TIP}
                        formatter={(v) => [useUsd ? `$${v}` : `${v} R`, "Cumulative"]}
                        labelFormatter={(_, p) => (p?.[0] ? `#${p[0].payload.n} ${p[0].payload.symbol} · ${signed(p[0].payload.r)} R` : "")}
                      />
                      <Area type="monotone" dataKey={key} stroke={up ? "#22c55e" : "#ef4444"} strokeWidth={2} fill="url(#eq)" />
                    </AreaChart>
                  </ResponsiveContainer>
                </Panel>
              </div>
              <Panel title="Win rate (last 10)" subtitle="Rolling over your last 10 decided trades">
                <ResponsiveContainer width="100%" height={280}>
                  <LineChart data={equity} margin={{ top: 8, right: 8, left: -16, bottom: 0 }}>
                    <CartesianGrid stroke="#1e293b" vertical={false} />
                    <XAxis dataKey="n" {...AXIS} />
                    <YAxis {...AXIS} domain={[0, 1]} tickFormatter={(v) => `${Math.round(v * 100)}%`} />
                    <ReferenceLine y={0.5} stroke="#475569" strokeDasharray="4 4" />
                    <Tooltip {...TIP} formatter={(v) => [`${Math.round(v * 100)}%`, "Win rate"]} labelFormatter={(n) => `Trade #${n}`} />
                    <Line type="monotone" dataKey="rolling_win_rate" stroke="#38bdf8" strokeWidth={2} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </Panel>
              <div className="lg:col-span-2">
                <Panel title="Daily result (R)">
                  <ResponsiveContainer width="100%" height={200}>
                    <BarChart data={data.daily} margin={{ top: 8, right: 8, left: -16, bottom: 0 }}>
                      <CartesianGrid stroke="#1e293b" vertical={false} />
                      <XAxis dataKey="date" {...AXIS} tickFormatter={fmtDate} minTickGap={20} />
                      <YAxis {...AXIS} />
                      <ReferenceLine y={0} stroke="#475569" />
                      <Tooltip {...TIP} labelFormatter={fmtDate} formatter={(v) => [`${signed(v)} R`, "Day"]} />
                      <Bar dataKey="r" radius={[3, 3, 0, 0]}>
                        {data.daily.map((d) => (
                          <Cell key={d.date} fill={d.r >= 0 ? "#22c55e" : "#ef4444"} />
                        ))}
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </Panel>
              </div>
              <Panel title="Streaks">
                <div className="space-y-3 text-sm">
                  <div className="flex justify-between"><span className="text-slate-400">Best win streak</span><span className="font-semibold text-green-300">{s.best_streak}</span></div>
                  <div className="flex justify-between"><span className="text-slate-400">Worst losing streak</span><span className="font-semibold text-red-300">{s.worst_streak}</span></div>
                  <p className="text-xs text-slate-500">
                    Losing streaks of 4–6 are normal even for a profitable system at 1% risk. The daily loss limit stops you
                    before a streak becomes damaging.
                  </p>
                </div>
              </Panel>
              {[
                ["By pair", data.by_pair],
                ["By trading style", data.by_style],
              ].map(([title, rows]) => (
                <Panel key={title} title={title}>
                  <table className="w-full text-left text-sm">
                    <thead className="text-[11px] uppercase text-slate-500">
                      <tr><th className="py-1">Name</th><th>W/L</th><th>Win %</th><th className="text-right">R</th></tr>
                    </thead>
                    <tbody>
                      {rows.map((r) => (
                        <tr key={r.key} className="border-t border-slate-800">
                          <td className="py-1.5 font-medium">{r.key}</td>
                          <td className="text-slate-400">{r.wins}/{r.losses}</td>
                          <td className="text-slate-400">{r.win_rate == null ? "—" : `${Math.round(r.win_rate * 100)}%`}</td>
                          <td className={`text-right font-semibold ${r.r >= 0 ? "text-green-300" : "text-red-300"}`}>{signed(r.r)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </Panel>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}


function TradePerformance({ days }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [unit, setUnit] = useState("usd");

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api(`/my/performance/trades?days=${days}`)
      .then((d) => { if (!cancelled) { setData(d); setError(""); } })
      .catch((err) => !cancelled && setError(err.message))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [days]);

  const s = data?.summary;
  const equity = (data?.equity || []).map((p, i) => ({ ...p, n: i + 1, label: fmtDate(p.time) }));
  const key = unit === "usd" ? "cum_pnl" : "cum_r";
  const last = equity.length ? equity[equity.length - 1][key] : 0;
  const up = (last || 0) >= 0;
  const money = (n) => (n == null ? "—" : `${n < 0 ? "-" : n > 0 ? "+" : ""}$${Math.abs(Number(n)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);

  if (error) return <p className="mt-4 rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">{error}</p>;
  if (loading && !data) return <p className="mt-6 text-slate-400">Loading your trades…</p>;
  if (!s) return null;

  return (
    <div>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <p className="text-sm text-slate-400">
          The trades you entered in your paper wallet, settled at their stop or target. Paper results, not financial advice.
        </p>
        <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5 text-sm">
          {[["usd", "$"], ["r", "R"]].map(([v, l]) => (
            <button key={v} onClick={() => setUnit(v)}
              className={`rounded-md px-3 py-1 ${unit === v ? "bg-sky-600 text-white" : "text-slate-300 hover:text-white"}`}>{l}</button>
          ))}
        </div>
      </div>

      <div className="mt-6 grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        <Stat label="Net P&L" value={unit === "usd" ? money(s.net_pnl) : `${signed(s.net_r)} R`}
          tone={s.net_pnl >= 0 ? "text-green-300" : "text-red-300"}
          sub={s.balance != null ? `Balance $${Number(s.balance).toLocaleString(undefined, { maximumFractionDigits: 2 })}` : "Set a balance in Settings"} />
        <Stat label="Win rate" value={s.win_rate == null ? "—" : `${(s.win_rate * 100).toFixed(0)}%`} sub={`${s.wins} W · ${s.losses} L`} />
        <Stat label="Profit factor" value={s.profit_factor ?? "—"} sub="gross win ÷ gross loss" />
        <Stat label="Avg win / loss" value={s.avg_win == null ? "—" : money(s.avg_win)} sub={s.avg_loss == null ? "no losses" : `loss ${money(s.avg_loss)}`} />
        <Stat label="Max drawdown" value={money(-s.max_drawdown)} tone="text-amber-300" sub={`${s.max_drawdown_pct}% of balance`} />
        <Stat label="Trades" value={s.trades} sub={`${s.closed} closed · ${s.open} open${s.open ? ` ($${s.open_risk} at risk)` : ""}`} />
      </div>

      {!s.enough_data && s.closed > 0 && (
        <p className="mt-3 rounded-lg border border-slate-800 bg-slate-900/50 px-3 py-2 text-xs text-slate-400">
          {s.closed} closed trade(s): fewer than 20, so these numbers can swing a lot.
        </p>
      )}

      {data.open_trades.length > 0 && (
        <div className="mt-6">
          <Panel title="Open trades" subtitle="Settled automatically when price reaches the stop or target">
            <TradeTable rows={data.open_trades} open />
          </Panel>
        </div>
      )}

      {equity.length === 0 ? (
        <div className="mt-6 rounded-2xl border border-dashed border-slate-700 p-10 text-center text-slate-400">
          No closed trades in this period yet. When a signal says BUY or SELL, press <strong>I entered</strong> on it
          {" "}(website or Telegram) and the trade is tracked here until it hits the stop or target.{" "}
          <Link to="/predict" className="text-sky-400 hover:underline">Run an analysis</Link>
        </div>
      ) : (
        <div className="mt-6 grid gap-4 lg:grid-cols-3">
          <div className="lg:col-span-2">
            <Panel title={`Equity (${unit === "usd" ? "$" : "R"})`} subtitle="Cumulative result after each closed trade">
              <ResponsiveContainer width="100%" height={280}>
                <AreaChart data={equity} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
                  <defs>
                    <linearGradient id="teq" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor={up ? "#22c55e" : "#ef4444"} stopOpacity={0.35} />
                      <stop offset="100%" stopColor={up ? "#22c55e" : "#ef4444"} stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="#1e293b" vertical={false} />
                  <XAxis dataKey="label" {...AXIS} minTickGap={24} />
                  <YAxis {...AXIS} width={56} />
                  <ReferenceLine y={0} stroke="#475569" />
                  <Tooltip {...TIP}
                    formatter={(v) => [unit === "usd" ? money(v) : `${v} R`, "Cumulative"]}
                    labelFormatter={(_, p) => (p?.[0] ? `#${p[0].payload.n} ${p[0].payload.symbol} ${p[0].payload.side} · ${money(p[0].payload.pnl)}` : "")} />
                  <Area type="monotone" dataKey={key} stroke={up ? "#22c55e" : "#ef4444"} strokeWidth={2} fill="url(#teq)" />
                </AreaChart>
              </ResponsiveContainer>
            </Panel>
          </div>
          <Panel title="Balance" subtitle="Account balance after each closed trade">
            <ResponsiveContainer width="100%" height={280}>
              <LineChart data={equity.filter((p) => p.balance != null)} margin={{ top: 8, right: 8, left: -4, bottom: 0 }}>
                <CartesianGrid stroke="#1e293b" vertical={false} />
                <XAxis dataKey="n" {...AXIS} />
                <YAxis {...AXIS} width={56} domain={["auto", "auto"]} />
                <Tooltip {...TIP} formatter={(v) => [`$${v}`, "Balance"]} labelFormatter={(n) => `Trade #${n}`} />
                <Line type="monotone" dataKey="balance" stroke="#38bdf8" strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </Panel>
          <div className="lg:col-span-2">
            <Panel title="Daily P&L">
              <ResponsiveContainer width="100%" height={200}>
                <BarChart data={data.daily} margin={{ top: 8, right: 8, left: -8, bottom: 0 }}>
                  <CartesianGrid stroke="#1e293b" vertical={false} />
                  <XAxis dataKey="date" {...AXIS} tickFormatter={fmtDate} minTickGap={20} />
                  <YAxis {...AXIS} width={56} />
                  <ReferenceLine y={0} stroke="#475569" />
                  <Tooltip {...TIP} labelFormatter={fmtDate} formatter={(v) => [money(v), "Day"]} />
                  <Bar dataKey="pnl" radius={[3, 3, 0, 0]}>
                    {data.daily.map((d) => <Cell key={d.date} fill={d.pnl >= 0 ? "#22c55e" : "#ef4444"} />)}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </Panel>
          </div>
          <Panel title="Streaks">
            <div className="space-y-3 text-sm">
              <div className="flex justify-between"><span className="text-slate-400">Best win streak</span><span className="font-semibold text-green-300">{s.best_streak}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Worst losing streak</span><span className="font-semibold text-red-300">{s.worst_streak}</span></div>
              <div className="flex justify-between"><span className="text-slate-400">Expectancy per trade</span><span className={`font-semibold ${s.expectancy >= 0 ? "text-green-300" : "text-red-300"}`}>{money(s.expectancy)}</span></div>
            </div>
          </Panel>
          {[["By pair", data.by_pair], ["By direction", data.by_side]].map(([title, rows]) => (
            <Panel key={title} title={title}>
              <table className="w-full text-left text-sm">
                <thead className="text-[11px] uppercase text-slate-500">
                  <tr><th className="py-1">Name</th><th>W/L</th><th>Win %</th><th className="text-right">P&amp;L</th></tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.key} className="border-t border-slate-800">
                      <td className="py-1.5 font-medium">{r.key}</td>
                      <td className="text-slate-400">{r.wins}/{r.losses}</td>
                      <td className="text-slate-400">{r.win_rate == null ? "—" : `${Math.round(r.win_rate * 100)}%`}</td>
                      <td className={`text-right font-semibold ${r.pnl >= 0 ? "text-green-300" : "text-red-300"}`}>{money(r.pnl)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Panel>
          ))}
          <div className="lg:col-span-3">
            <Panel title="Trade history" subtitle="Most recent first">
              <TradeTable rows={data.recent_trades} />
            </Panel>
          </div>
        </div>
      )}
    </div>
  );
}

function TradeTable({ rows, open = false }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-[11px] uppercase text-slate-500">
          <tr>
            <th className="py-1">{open ? "Opened" : "Closed"}</th><th>Pair</th><th>Side</th><th>Entry</th><th>Stop</th><th>Target</th>
            <th>Lots</th><th>Risk</th>{!open && <th>Result</th>}{!open && <th className="text-right">P&amp;L</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={t.id} className="border-t border-slate-800">
              <td className="py-1.5 text-slate-400">{new Date(`${(open ? t.opened_at : t.closed_at || t.opened_at)}Z`).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</td>
              <td className="font-medium">{t.symbol}{t.levels_source === "own" && <span className="ml-1 rounded bg-slate-800 px-1 text-[10px] font-normal text-slate-400" title="Entered with your own lot, stop and target">own</span>}</td>
              <td className={t.side === "BUY" ? "text-green-300" : "text-red-300"}>{t.side}</td>
              <td>{t.entry}</td><td>{t.stop_loss}</td><td>{t.take_profit}</td>
              <td>{t.lot_size}</td><td>${t.risk_amount}</td>
              {!open && <td className="text-slate-400">{t.status === "won" ? "Target" : "Stop"}{t.close_reason && !/^(target|stop)/i.test(t.close_reason) ? ` · ${t.close_reason}` : ""}</td>}
              {!open && <td className={`text-right font-semibold ${t.pnl >= 0 ? "text-green-300" : "text-red-300"}`}>{t.pnl >= 0 ? "+" : "-"}${Math.abs(t.pnl).toFixed(2)}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function PerformancePage() {
  const [days, setDays] = useState(90);
  const [tab, setTab] = useState("trades");
  return (
    <div className="mx-auto max-w-6xl px-4 py-8 text-slate-200">
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <h1 className="text-2xl font-semibold">Performance</h1>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5">
            {[["trades", "My trades"], ["signals", "All signals"]].map(([v, l]) => (
              <button key={v} onClick={() => setTab(v)}
                className={`rounded-md px-3 py-1 ${tab === v ? "bg-sky-600 text-white" : "text-slate-300 hover:text-white"}`}>{l}</button>
            ))}
          </div>
          <div className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5">
            {RANGES.map((r) => (
              <button key={r.days} onClick={() => setDays(r.days)}
                className={`rounded-md px-3 py-1 ${days === r.days ? "bg-sky-600 text-white" : "text-slate-300 hover:text-white"}`}>{r.label}</button>
            ))}
          </div>
        </div>
      </div>
      {tab === "trades" ? <TradePerformance days={days} /> : <SignalPerformance days={days} />}
    </div>
  );
}
