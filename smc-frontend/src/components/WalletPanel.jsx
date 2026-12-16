import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client.js";

const money = (v) =>
  v == null
    ? "—"
    : `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

const STATUS = {
  open: "border-sky-800 text-sky-300",
  won: "border-green-800 text-green-300",
  lost: "border-red-800 text-red-300",
  cancelled: "border-slate-700 text-slate-400",
};

/** Paper wallet: each ENTERED signal is sized from the balance and risk %, then the
 * balance moves by the risk or reward amount when price hits the stop or the target. */
export default function WalletPanel({ refreshKey }) {
  const [w, setW] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const load = () =>
      api("/my/wallet")
        .then((d) => live && setW(d))
        .catch((e) => live && setError(e.message));
    load();
    const t = setInterval(load, 30000);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, [refreshKey]);

  if (error) return <p className="mb-4 text-sm text-red-400">Wallet: {error}</p>;
  if (!w) return null;
  const done = w.wins + w.losses;
  const pnlTone = w.realized_pnl > 0 ? "text-green-300" : w.realized_pnl < 0 ? "text-red-300" : "";
  return (
    <section className="mb-6 rounded-lg border border-slate-700 bg-slate-900 p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-medium">Paper wallet</h2>
        <Link to="/settings" className="text-xs text-sky-400 hover:underline">
          Balance & risk settings
        </Link>
      </div>
      <div className="mt-3 grid gap-3 sm:grid-cols-4">
        <Stat label="Balance" value={w.balance == null ? "Not set" : money(w.balance)} />
        <Stat label="Risk per trade" value={w.risk_pct == null ? "—" : `${w.risk_pct}%`} />
        <Stat label="Realized P&L" value={money(w.realized_pnl)} tone={pnlTone} />
        <Stat label="Won / lost" value={done ? `${w.wins} / ${w.losses}` : "—"} />
      </div>
      <p className="mt-3 text-xs text-slate-500">
        When you mark a signal as entered, its lot size is set from your balance and risk %. When price reaches the
        stop or the target, the balance moves by that trade&apos;s risk or reward. If price hits neither, your own
        result report settles it. Practice only: no broker orders are sent.
      </p>
      {w.balance == null && (
        <p className="mt-2 text-xs text-amber-300">
          Set your balance in Settings so entered trades can be sized and tracked.
        </p>
      )}
      {w.positions.length > 0 && (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-slate-500">
              <tr>
                <th className="py-1 pr-3">Trade</th>
                <th className="pr-3">Lots</th>
                <th className="pr-3">Risk → reward</th>
                <th className="pr-3">Status</th>
                <th className="pr-3">P&L</th>
                <th>Balance</th>
              </tr>
            </thead>
            <tbody>
              {w.positions.map((p) => (
                <tr key={p.id} className="border-t border-slate-800">
                  <td className="py-1.5 pr-3 font-medium">
                    {p.symbol} {p.side}
                  </td>
                  <td className="pr-3">{p.lot_size}</td>
                  <td className="pr-3">
                    {money(p.risk_amount)} → {money(p.reward_amount)}
                  </td>
                  <td className="pr-3">
                    <span className={`rounded border px-1.5 py-0.5 ${STATUS[p.status] || ""}`} title={p.close_reason || ""}>
                      {p.status === "won" ? "target hit" : p.status === "lost" ? "stop hit" : p.status}
                    </span>
                  </td>
                  <td className={`pr-3 ${p.pnl > 0 ? "text-green-300" : p.pnl < 0 ? "text-red-300" : ""}`}>
                    {p.pnl == null ? "—" : `${p.pnl > 0 ? "+" : ""}${money(p.pnl)}`}
                  </td>
                  <td>{p.balance_after != null ? `${money(p.balance_before)} → ${money(p.balance_after)}` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Stat({ label, value, tone = "" }) {
  return (
    <div className="rounded border border-slate-800 bg-slate-950/50 p-3">
      <p className="text-xs text-slate-400">{label}</p>
      <p className={`font-medium ${tone}`}>{value}</p>
    </div>
  );
}
