import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client.js";
import PageAlerts from "../components/PageAlerts.jsx";

const STATUSES = ["pending", "approved", "rejected", "cancelled", "all"];

export default function QuotaRequestsPage() {
  const [status, setStatus] = useState("pending");
  const [rows, setRows] = useState([]);
  const [grant, setGrant] = useState({});
  const [notes, setNotes] = useState({});
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const d = await api(`/quota-requests?status=${status}`);
      setRows(d.requests || []);
    } catch (err) {
      setError(err.message);
    }
  }, [status]);

  useEffect(() => {
    load();
  }, [load]);

  async function decide(row, decision) {
    setBusy(row.id);
    setError("");
    try {
      const body = { note: notes[row.id] || "" };
      if (decision === "approve") body.amount = Number(grant[row.id] ?? row.requested_amount);
      const d = await api(`/quota-requests/${row.id}/${decision}`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      setNotice(
        decision === "approve"
          ? `Granted ${d.request.granted_amount} predictions to ${row.username}.`
          : `Declined request #${row.id}.`,
      );
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div>
      <div className="mb-4 flex items-center justify-between">
        <h1 className="text-xl font-semibold text-white">Quota requests</h1>
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          className="rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-sm text-[#c9d1d9]"
        >
          {STATUSES.map((s) => (
            <option key={s} value={s}>{s}</option>
          ))}
        </select>
      </div>
      <PageAlerts error={error} notice={notice} onClearNotice={() => setNotice("")} />
      {rows.length === 0 ? (
        <p className="text-sm text-[#8b949e]">No {status === "all" ? "" : status} requests.</p>
      ) : (
        <table className="w-full text-left text-sm text-[#c9d1d9]">
          <thead className="text-xs text-[#8b949e]">
            <tr>
              <th className="py-2">#</th>
              <th>User</th>
              <th>Asked</th>
              <th>Quota then</th>
              <th>Reason</th>
              <th>Source</th>
              <th>Created</th>
              <th>{status === "pending" ? "Decision" : "Result"}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-[#21262d] align-top">
                <td className="py-2">{r.id}</td>
                <td>
                  <Link to={`/users/${r.user_id}`} className="text-[#58a6ff] hover:underline">{r.username}</Link>
                </td>
                <td>{r.requested_amount}</td>
                <td>{r.quota_before ?? "—"}</td>
                <td className="max-w-xs whitespace-pre-wrap text-xs">{r.reason || "—"}</td>
                <td>{r.source}</td>
                <td className="text-xs">{r.created_at?.slice(0, 16).replace("T", " ")}</td>
                <td>
                  {r.status === "pending" ? (
                    <div className="flex flex-col gap-1">
                      <div className="flex items-center gap-1">
                        <input
                          type="number"
                          min="1"
                          value={grant[r.id] ?? r.requested_amount}
                          onChange={(e) => setGrant({ ...grant, [r.id]: e.target.value })}
                          className="w-20 rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-xs"
                        />
                        <button
                          type="button"
                          disabled={busy === r.id}
                          onClick={() => decide(r, "approve")}
                          className="rounded bg-[#238636] px-2 py-1 text-xs text-white disabled:opacity-50"
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          disabled={busy === r.id}
                          onClick={() => decide(r, "reject")}
                          className="rounded bg-[#da3633] px-2 py-1 text-xs text-white disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </div>
                      <input
                        placeholder="Note to user (optional)"
                        value={notes[r.id] || ""}
                        onChange={(e) => setNotes({ ...notes, [r.id]: e.target.value })}
                        className="rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-xs"
                      />
                    </div>
                  ) : (
                    <span className="text-xs">
                      {r.status}
                      {r.granted_amount ? ` +${r.granted_amount}` : ""}
                      {r.admin_note ? ` — ${r.admin_note}` : ""}
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
