import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { confirmSpend, quotaChanged } from "../components/SpendConfirm.jsx";
import { api } from "../api/client.js";

const TF_LABELS = { "5min": "5m", "15min": "15m", "30min": "30m", "60min": "1h", "4h": "4h", daily: "1D" };
const DIR_LABELS = { BUY_BIAS: "BUY", SELL_BIAS: "SELL" };
const STYLE_LABELS = { scalping: "Scalping", intraday: "Intraday", swing: "Swing (daily)" };
const EMPTY = {
  pairs: "EURUSD, XAUUSD",
  allowed_directions: ["BUY_BIAS", "SELL_BIAS"],
  min_confidence: 60,
  max_alerts_per_day: 10,
  quiet: false,
  quiet_start: 22,
  quiet_end: 6,
};

const when = (iso) =>
  iso ? new Date(iso.endsWith("Z") ? iso : `${iso}Z`).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

function toForm(rule) {
  return {
    pairs: rule.pairs.join(", "),
    allowed_directions: rule.allowed_directions,
    min_confidence: Math.round(rule.min_confidence * 100),
    max_alerts_per_day: rule.max_alerts_per_day,
    quiet: !!rule.quiet_hours,
    quiet_start: rule.quiet_hours?.start_hour ?? 22,
    quiet_end: rule.quiet_hours?.end_hour ?? 6,
  };
}

function toPayload(f) {
  return {
    pairs: f.pairs.split(/[,\s]+/).map((p) => p.trim().toUpperCase()).filter(Boolean),
    allowed_directions: f.allowed_directions,
    min_confidence: Number(f.min_confidence) / 100,
    max_alerts_per_day: Number(f.max_alerts_per_day),
    quiet_hours: f.quiet ? { start_hour: Number(f.quiet_start), end_hour: Number(f.quiet_end) } : null,
  };
}

function Toggle({ on, children, onClick }) {
  return (
    <button type="button" onClick={onClick}
      className={`rounded-md border px-2.5 py-1 text-xs ${on ? "border-sky-500 bg-sky-600/20 text-sky-200" : "border-slate-700 text-slate-400 hover:text-slate-200"}`}>
      {children}
    </button>
  );
}

function RuleForm({ initial, style, onSave, onCancel, saving }) {
  const [f, setF] = useState(initial);
  const set = (patch) => setF((x) => ({ ...x, ...patch }));
  const flip = (key, value) =>
    set({ [key]: f[key].includes(value) ? f[key].filter((v) => v !== value) : [...f[key], value] });
  const input = "w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm";

  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); onSave(toPayload(f)); }}>
      <div>
        <label className="mb-1 block text-xs uppercase text-slate-500">Pairs (comma-separated, up to 10)</label>
        <input className={input} value={f.pairs} onChange={(e) => set({ pairs: e.target.value })} placeholder="EURUSD, XAUUSD" />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <label className="mb-1 block text-xs uppercase text-slate-500">Analyzed as</label>
          <p className="text-sm text-slate-300">
            {STYLE_LABELS[style] || style} <span className="text-xs text-slate-500">(your trading style, with its own timeframes)</span>
          </p>
          <Link to="/settings" className="text-xs text-sky-400 hover:underline">Change in Settings</Link>
        </div>
        <div>
          <label className="mb-1 block text-xs uppercase text-slate-500">Directions</label>
          <div className="flex gap-1.5">
            {Object.entries(DIR_LABELS).map(([v, l]) => (
              <Toggle key={v} on={f.allowed_directions.includes(v)} onClick={() => flip("allowed_directions", v)}>{l}</Toggle>
            ))}
          </div>
        </div>
        <div>
          <label className="mb-1 block text-xs uppercase text-slate-500">Minimum confidence: {f.min_confidence}%</label>
          <input type="range" min={30} max={95} step={5} value={f.min_confidence}
            onChange={(e) => set({ min_confidence: Number(e.target.value) })} className="w-full accent-sky-500" />
        </div>
        <div>
          <label className="mb-1 block text-xs uppercase text-slate-500">Max alerts per day</label>
          <input type="number" min={1} max={50} className={input} value={f.max_alerts_per_day}
            onChange={(e) => set({ max_alerts_per_day: e.target.value })} />
          <span className="text-[11px] text-slate-500">Each alert sent uses 1 prediction.</span>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={f.quiet} onChange={(e) => set({ quiet: e.target.checked })} className="accent-sky-500" />
          Quiet hours (UTC)
        </label>
        {f.quiet && (
          <>
            <input type="number" min={0} max={23} className="w-16 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1"
              value={f.quiet_start} onChange={(e) => set({ quiet_start: e.target.value })} />
            <span className="text-slate-500">to</span>
            <input type="number" min={0} max={23} className="w-16 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1"
              value={f.quiet_end} onChange={(e) => set({ quiet_end: e.target.value })} />
          </>
        )}
      </div>
      <div className="flex gap-2">
        <button type="submit" disabled={saving}
          className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-50">
          {saving ? "Saving…" : "Save rule"}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} className="rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-300">Cancel</button>
        )}
      </div>
    </form>
  );
}

const WATCH_TONE = {
  watching: "bg-amber-500/15 text-amber-300",
  confirmed: "bg-emerald-500/15 text-emerald-300",
  expired: "bg-slate-700/40 text-slate-400",
  cancelled: "bg-slate-700/40 text-slate-400",
};

export default function AlertsPage() {
  const [data, setData] = useState(null);
  const [events, setEvents] = useState([]);
  const [watches, setWatches] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState(null); // "new" | rule id
  const [saving, setSaving] = useState(false);
  const [checks, setChecks] = useState({});
  const [entry, setEntry] = useState({ watches: [], candidates: [] });
  const [picked, setPicked] = useState("");

  const load = useCallback(async () => {
    try {
      const [rules, ev, w, ew] = await Promise.all([
        api("/api/alerts/rules"), api("/api/alerts/events"), api("/my/confirmations"), api("/api/entry-watches"),
      ]);
      setData(rules);
      setEntry(ew);
      setEvents(ev.events || []);
      setWatches(w.watches || []);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function run(fn, ok) {
    setError("");
    setNotice("");
    try {
      await fn();
      if (ok) setNotice(ok);
      await load();
      return true;
    } catch (e) {
      setError(e.message);
      return false;
    }
  }

  async function save(payload) {
    const isNew = editing === "new";
    if (isNew && !(await confirmSpend({
      cost: 0,
      action: "Add this alert rule?",
      summary: "Nothing is used now.",
      detail: `Each alert it sends uses 1 prediction, up to ${payload.max_alerts_per_day} a day. Pairs without a signal cost nothing, and alerts stop when you run out.`,
      okLabel: "Yes, add rule",
    }))) return;
    setSaving(true);
    const done = await run(
      () => api(isNew ? "/api/alerts/rules" : `/api/alerts/rules/${editing}`, {
        method: isNew ? "POST" : "PATCH",
        body: JSON.stringify(payload),
      }),
      isNew ? "Rule added. Pairs are checked every 15 minutes." : "Rule updated.",
    );
    setSaving(false);
    if (done) setEditing(null);
  }

  async function check(rule) {
    const n = rule.pairs.length;
    if (!(await confirmSpend({
      cost: n,
      action: `Check ${n} pair(s) now`,
      detail: `One prediction per pair (${rule.pairs.join(", ")}). A pair whose analysis fails is refunded.`,
    }))) return;
    setChecks((c) => ({ ...c, [rule.id]: { loading: true } }));
    try {
      const res = await api(`/api/alerts/rules/${rule.id}/check`, { method: "POST" });
      setChecks((c) => ({ ...c, [rule.id]: { results: res.results, used: res.predictions_used } }));
      setData((d) => (d ? { ...d, signals_remaining: res.signals_remaining } : d));
      quotaChanged();
    } catch (e) {
      setChecks((c) => ({ ...c, [rule.id]: { error: e.message } }));
    }
  }

  async function watchEntry() {
    const c = entry.candidates.find((x) => String(x.review_id) === picked);
    if (!c) return;
    if (!(await confirmSpend({
      cost: 1,
      action: `Watch ${c.symbol} ${c.side} for an entry`,
      detail: `You'll get a Telegram message when price reaches the entry zone around ${c.entry}. Refunded if the stop or target is hit first, the signal expires, or you cancel before it fires.`,
    }))) return;
    const ok = await run(
      () => api("/api/entry-watches", { method: "POST", body: JSON.stringify({ review_id: c.review_id }) }),
      `Watching ${c.symbol} ${c.side}. Checked every minute.`,
    );
    if (ok) setPicked("");
    quotaChanged();
  }

  async function cancelEntry(w) {
    if (!window.confirm(`Stop watching ${w.symbol} ${w.side}? Your prediction is refunded.`)) return;
    await run(() => api(`/api/entry-watches/${w.id}`, { method: "DELETE" }), "Stopped. Prediction refunded.");
    quotaChanged();
  }

  const rules = data?.rules || [];
  const style = data?.trading_style || "intraday";
  const activeWatches = watches.filter((w) => w.status === "watching");

  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-8 text-slate-200">
      <div>
        <h1 className="text-2xl font-semibold">Alerts</h1>
        <p className="text-sm text-slate-400">
          Get a Telegram message (and a website notification) when a pair you follow shows a BUY or SELL signal,
          and when a setup you were told to wait on confirms.
        </p>
      </div>

      {data && !data.telegram_linked && (
        <div className="rounded-xl border border-amber-800/60 bg-amber-950/30 px-4 py-3 text-sm text-amber-200">
          Telegram is not linked, so alerts only appear in your website notifications.{" "}
          <Link to="/telegram" className="font-medium text-amber-100 underline">Link Telegram</Link>
        </div>
      )}
      {data?.telegram_linked && (
        <div className="rounded-xl border border-emerald-900/60 bg-emerald-950/20 px-4 py-2 text-sm text-emerald-300">
          Telegram linked: alerts are sent to your bot chat.
        </div>
      )}
      {error && <p className="rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">{error}</p>}
      {notice && <p className="rounded-lg border border-sky-900/60 bg-sky-950/30 px-3 py-2 text-sm text-sky-200">{notice}</p>}

      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="font-semibold">Signal alert rules</h2>
            <p className="text-xs text-slate-500">
              Checked every 15 minutes as {STYLE_LABELS[style] || style}. Each alert sent uses 1 prediction; no signal, no cost.
              The same signal is not repeated for 4 hours.{data && ` You have ${data.signals_remaining} prediction(s) left.`}
            </p>
          </div>
          {editing !== "new" && (
            <button onClick={() => setEditing("new")} className="rounded-lg bg-sky-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-sky-500">
              New rule
            </button>
          )}
        </div>

        {editing === "new" && (
          <div className="mb-4 rounded-xl border border-slate-700 p-4">
            <RuleForm initial={EMPTY} style={style} onSave={save} onCancel={() => setEditing(null)} saving={saving} />
          </div>
        )}

        {!data && !error && <p className="text-sm text-slate-400">Loading…</p>}
        {data && rules.length === 0 && editing !== "new" && (
          <p className="rounded-xl border border-dashed border-slate-700 p-6 text-center text-sm text-slate-400">
            No alert rules yet. Add one to be told when your pairs line up.
          </p>
        )}

        <ul className="space-y-3">
          {rules.map((r) => (
            <li key={r.id} className={`rounded-xl border p-4 ${r.is_active ? "border-slate-700" : "border-slate-800 opacity-70"}`}>
              {editing === r.id ? (
                <RuleForm initial={toForm(r)} style={style} onSave={save} onCancel={() => setEditing(null)} saving={saving} />
              ) : (
                <>
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <div className="font-medium">{r.pairs.join(", ")}</div>
                      <div className="mt-1 text-xs text-slate-400">
                        {STYLE_LABELS[r.trading_style] || r.trading_style} ·{" "}
                        {r.allowed_directions.map((d) => DIR_LABELS[d] || d).join("/")} · min {Math.round(r.min_confidence * 100)}% ·{" "}
                        {r.sent_today}/{r.max_alerts_per_day} today
                        {r.quiet_hours && ` · quiet ${r.quiet_hours.start_hour}:00–${r.quiet_hours.end_hour}:00 UTC`}
                      </div>
                      <div className="mt-1 text-xs text-slate-500">
                        {r.is_active ? (r.in_quiet_hours ? "Paused (quiet hours)" : "Active") : "Paused"} · last alert {when(r.last_sent_at)}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5 text-xs">
                      <button onClick={() => check(r)} className="rounded-md border border-slate-700 px-2.5 py-1 hover:border-sky-600">Check now</button>
                      <button onClick={() => run(() => api(`/api/alerts/rules/${r.id}`, { method: "PATCH", body: JSON.stringify({ is_active: !r.is_active }) }))}
                        className="rounded-md border border-slate-700 px-2.5 py-1 hover:border-sky-600">{r.is_active ? "Pause" : "Resume"}</button>
                      <button onClick={() => setEditing(r.id)} className="rounded-md border border-slate-700 px-2.5 py-1 hover:border-sky-600">Edit</button>
                      <button onClick={() => window.confirm("Delete this alert rule?") && run(() => api(`/api/alerts/rules/${r.id}`, { method: "DELETE" }), "Rule deleted.")}
                        className="rounded-md border border-red-900/70 px-2.5 py-1 text-red-300 hover:bg-red-950/40">Delete</button>
                    </div>
                  </div>
                  {checks[r.id] && (
                    <div className="mt-3 rounded-lg bg-slate-950/60 p-3 text-xs">
                      {checks[r.id].loading && <p className="text-slate-400">Analyzing {r.pairs.length} chart(s)…</p>}
                      {checks[r.id].used != null && <p className="mb-1 text-slate-500">Used {checks[r.id].used} prediction(s).</p>}
                      {checks[r.id].error && <p className="text-red-300">{checks[r.id].error}</p>}
                      {checks[r.id].results && (
                        <table className="w-full text-left">
                          <tbody>
                            {checks[r.id].results.map((x) => (
                              <tr key={x.symbol} className="border-t border-slate-800 first:border-0">
                                <td className="py-1 font-medium">{x.symbol}</td>
                                <td>{x.error ? "—" : `${x.action.replace("_BIAS", "")} ${Math.round(x.confidence * 100)}%`}</td>
                                <td className="text-slate-400">{x.would_alert && x.entry ? `Entry ${x.entry} · SL ${x.stop_loss} · TP ${x.take_profit}` : ""}</td>
                                <td className={x.would_alert ? "text-emerald-300" : "text-slate-400"}>{x.error || x.reason}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="font-semibold">Tell me when I can enter</h2>
        <p className="mb-3 text-xs text-slate-500">
          Pick one of your BUY or SELL signals. Price is checked every minute and you get an ENTER NOW message on
          Telegram when it reaches the entry zone. Uses 1 prediction, refunded if the setup ends without an entry or you cancel.
        </p>
        {entry.candidates.filter((c) => !c.watching).length === 0 ? (
          <p className="text-sm text-slate-500">
            No live BUY/SELL signals to watch. <Link to="/predict" className="text-sky-400 hover:underline">Run an analysis</Link> first.
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <select aria-label="Signal to watch" value={picked} onChange={(e) => setPicked(e.target.value)}
              className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm">
              <option value="">Choose a signal…</option>
              {entry.candidates.filter((c) => !c.watching).map((c) => (
                <option key={c.review_id} value={c.review_id}>
                  {c.symbol} {c.side} · entry {c.entry} · SL {c.stop_loss} · TP {c.take_profit} ·{" "}
                  {Math.round(c.confidence * 100)}%{c.entered ? " · entered" : ""} · {new Date(c.predicted_at).toLocaleString()}
                </option>
              ))}
            </select>
            <button type="button" onClick={watchEntry} disabled={!picked}
              className="rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-40">
              Watch (1 prediction)
            </button>
          </div>
        )}
        {entry.watches.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs uppercase text-slate-500">
                <tr><th className="py-1">Pair</th><th>Entry zone</th><th>Price</th><th>Status</th><th /></tr>
              </thead>
              <tbody>
                {entry.watches.map((w) => (
                  <tr key={w.id} className="border-t border-slate-800">
                    <td className="py-2 font-medium">
                      {w.symbol} <span className={w.side === "BUY" ? "text-emerald-400" : "text-rose-400"}>{w.side}</span>
                    </td>
                    <td className="text-slate-300">{w.zone[0]} – {w.zone[1]}</td>
                    <td className="text-slate-400">{w.last_price ?? "—"}</td>
                    <td>
                      <span className={{
                        watching: "text-sky-300", notified: "text-emerald-300", invalidated: "text-rose-300",
                        expired: "text-slate-400", cancelled: "text-slate-500",
                      }[w.status]}>
                        {{ watching: "Watching", notified: "Entry alert sent", invalidated: "Setup ended",
                          expired: "Expired", cancelled: "Cancelled" }[w.status] || w.status}
                      </span>
                      {w.refunded && <span className="ml-1 text-xs text-slate-500">(refunded)</span>}
                      {w.reason && w.status !== "watching" && <div className="text-xs text-slate-500">{w.reason}</div>}
                    </td>
                    <td className="text-right">
                      {w.status === "watching" && (
                        <button type="button" onClick={() => cancelEntry(w)} className="text-xs text-slate-400 hover:text-rose-300">
                          Cancel
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="font-semibold">Waiting for confirmation</h2>
        <p className="mb-3 text-xs text-slate-500">
          When an analysis says WAIT, the setup is re-checked every 5 minutes for free. When it turns BUY or SELL you get a
          READY TO ENTER message on Telegram, which uses 1 prediction. With no predictions left, re-checks pause. You can switch that message off in{" "}
          <Link to="/settings" className="text-sky-400 hover:underline">Settings</Link>.
        </p>
        {watches.length === 0 ? (
          <p className="text-sm text-slate-400">No waiting setups. They appear here after an analysis returns WAIT FOR CONFIRMATION.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-[11px] uppercase text-slate-500">
                <tr><th className="py-1">Pair</th><th>Status</th><th>Waiting for</th><th>Last check</th><th>Until</th><th></th></tr>
              </thead>
              <tbody>
                {watches.map((w) => (
                  <tr key={w.id} className="border-t border-slate-800 align-top">
                    <td className="py-2 font-medium">{w.symbol} <span className="text-xs text-slate-500">{TF_LABELS[w.interval] || w.interval}</span></td>
                    <td>
                      <span className={`rounded px-1.5 py-0.5 text-xs ${WATCH_TONE[w.status] || WATCH_TONE.expired}`}>
                        {w.status === "confirmed" ? `${(w.confirmed_action || "").replace("_BIAS", "")} ready` : w.status}
                      </span>
                      {w.status === "confirmed" && (
                        <div className="mt-1 text-[11px] text-slate-500">{w.notified_at ? `Notified ${when(w.notified_at)}` : "Notification pending"}</div>
                      )}
                    </td>
                    <td className="max-w-xs text-xs text-slate-400">{w.status === "confirmed" ? w.confirmation_reason : w.wait_reason}</td>
                    <td className="text-xs text-slate-400">{when(w.last_checked_at)}</td>
                    <td className="text-xs text-slate-400">{when(w.expires_at)}</td>
                    <td className="text-right text-xs">
                      {w.status === "confirmed" && <Link to={`/confirm/${w.id}`} className="text-sky-400 hover:underline">Open</Link>}
                      {w.status === "watching" && (
                        <button onClick={() => run(() => api(`/my/confirmations/${w.id}/cancel`, { method: "POST" }), "Stopped watching.")}
                          className="text-slate-400 hover:text-red-300">Stop</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {activeWatches.length > 0 && (
          <p className="mt-2 text-xs text-slate-500">{activeWatches.length} setup(s) being watched.</p>
        )}
      </section>

      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="mb-3 font-semibold">Recent alerts</h2>
        {events.length === 0 ? (
          <p className="text-sm text-slate-400">No alerts sent yet.</p>
        ) : (
          <ul className="divide-y divide-slate-800 text-sm">
            {events.map((e) => (
              <li key={e.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span>
                  <span className="font-medium">{e.symbol || "—"}</span>{" "}
                  <span className={e.action === "BUY_BIAS" ? "text-green-300" : "text-red-300"}>{DIR_LABELS[e.action] || e.action}</span>{" "}
                  <span className="text-xs text-slate-500">{STYLE_LABELS[e.style] || TF_LABELS[e.style] || e.style}</span>
                </span>
                <span className="text-xs text-slate-400">
                  <span className={e.status === "SENT" ? "text-emerald-300" : "text-red-300"}>{e.status === "SENT" ? "Sent" : "Failed"}</span>
                  {e.error && ` · ${e.error}`} · {when(e.sent_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
