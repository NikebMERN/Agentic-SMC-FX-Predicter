import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";

const STATUS_STYLE = {
  pending: "text-amber-300",
  approved: "text-green-400",
  rejected: "text-red-400",
  cancelled: "text-slate-500",
};

export default function QuotaRequests({ embedded = false }) {
  const [data, setData] = useState(null);
  const [amount, setAmount] = useState(20);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setData(await api("/my/quota-requests"));
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const pending = data?.requests?.find((r) => r.status === "pending");
  const max = data?.max_amount || 100;

  async function submit(e) {
    e?.preventDefault?.();
    setBusy(true);
    setMsg("");
    setError("");
    try {
      const r = await api("/my/quota-requests", {
        method: "POST",
        body: JSON.stringify({ amount: Number(amount), reason }),
      });
      setMsg(r.message);
      setReason("");
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function cancel(id) {
    setBusy(true);
    try {
      await api(`/my/quota-requests/${id}/cancel`, { method: "POST" });
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={embedded ? "" : "mt-10"}>
      {!embedded && <h2 className="text-lg font-semibold">Prediction quota</h2>}
      <p className="text-sm text-slate-400">
        You have <span className="font-semibold text-slate-100">{data?.signals_remaining ?? "…"}</span> predictions
        left. Ask for more here or with <code>/request 20 reason</code> in Telegram; you'll be notified on both when an
        admin decides.
      </p>

      {pending ? (
        <div className="mt-4 flex items-center justify-between rounded border border-amber-500/40 bg-amber-950/20 px-3 py-2 text-sm">
          <span>
            Request #{pending.id} for {pending.requested_amount} predictions is waiting for review.
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => cancel(pending.id)}
            className="text-xs text-slate-400 hover:text-white disabled:opacity-50"
          >
            Cancel
          </button>
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          <label className="block text-sm">
            <span className="text-slate-400">How many predictions? ({amount})</span>
            <input
              type="range"
              min="1"
              max={max}
              value={amount}
              onChange={(e) => setAmount(Number(e.target.value))}
              className="mt-1 w-full accent-sky-500"
            />
          </label>
          <label className="block text-sm">
            <span className="text-slate-400">Reason (optional)</span>
            <textarea
              value={reason}
              maxLength={500}
              onChange={(e) => setReason(e.target.value)}
              rows={2}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2"
            />
          </label>
          <button
            type="button"
            onClick={submit}
            disabled={busy}
            className="rounded bg-sky-600 px-4 py-2 text-sm text-white hover:bg-sky-500 disabled:opacity-50"
          >
            {busy ? "Sending…" : "Request predictions"}
          </button>
        </div>
      )}
      {msg && <p className="mt-2 text-sm text-sky-300">{msg}</p>}
      {error && <p className="mt-2 text-sm text-red-400">{error}</p>}

      {data?.requests?.length > 0 && (
        <table className="mt-5 w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr>
              <th className="py-1">#</th>
              <th>Asked</th>
              <th>Granted</th>
              <th>Status</th>
              <th>Note</th>
            </tr>
          </thead>
          <tbody>
            {data.requests.map((r) => (
              <tr key={r.id} className="border-t border-slate-800">
                <td className="py-1">{r.id}</td>
                <td>{r.requested_amount}</td>
                <td>{r.granted_amount ?? "—"}</td>
                <td className={STATUS_STYLE[r.status] || ""}>{r.status}</td>
                <td className="text-slate-400">{r.admin_note || ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
