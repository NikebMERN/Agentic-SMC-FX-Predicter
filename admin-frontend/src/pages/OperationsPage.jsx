import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client.js";
import PageAlerts from "../components/PageAlerts.jsx";

export default function OperationsPage() {
  const [jobs, setJobs] = useState({ training: [], exports: [], deliveries: [] });
  const [service, setService] = useState("ai-worker");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [capability, setCapability] = useState(null);
  const [restarting, setRestarting] = useState(false);
  useEffect(() => {
    api("/system/restart").then(setCapability).catch(() => setCapability(null));
  }, []);
  const load = useCallback(() => api("/jobs").then(setJobs).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 10000);
    return () => window.clearInterval(timer);
  }, [load]);

  // local runner, gunicorn worker and Render API all restart the whole platform at once
  const local = ["local", "worker", "render"].includes(capability?.mode);
  const target = local ? "all" : service;

  async function restart() {
    const what = local ? "the whole platform (API, Telegram bot, monitors)" : service;
    if (!window.confirm(`Restart ${what}? Users may see errors for up to 30 seconds.`)) return;
    setRestarting(true);
    setError("");
    try {
      const res = await api("/system/restart", {
        method: "POST",
        body: JSON.stringify({ service: target, confirmation: `RESTART ${target}` }),
      });
      setNotice(res.message || `Restart requested for ${target}`);
      if (["local", "worker", "render"].includes(res.mode)) {
        // Wait for the server to go away and come back.
        const started = Date.now();
        await new Promise((r) => setTimeout(r, res.mode === "render" ? 20000 : 4000));
        let back = false;
        while (Date.now() - started < (res.mode === "render" ? 240000 : 90000)) {
          try {
            await api("/system/restart");
            setNotice("Platform restarted and back online.");
            back = true;
            break;
          } catch {
            await new Promise((r) => setTimeout(r, 2000));
          }
        }
        if (!back) setError("The platform has not come back yet. Check the Render logs.");
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setRestarting(false);
    }
  }

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold">Operations</h1>
        <p className="text-sm text-[#8b949e]">Production jobs, queues, failure recovery, and guarded service controls.</p>
      </div>
      <PageAlerts error={error} notice={notice} onClearNotice={() => setNotice("")} />
      <section className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
        <h2 className="mb-2 font-medium">Service restart</h2>
        <div className="flex flex-wrap items-center gap-2">
          {!local && (
            <select value={service} onChange={(e) => setService(e.target.value)} disabled={!capability?.available} className="rounded border border-[#30363d] bg-[#0d1117] px-3 py-2 text-sm">
              {["api", "ai-worker", "scheduler", "all"].map((item) => <option key={item}>{item}</option>)}
            </select>
          )}
          <button
            type="button"
            onClick={restart}
            disabled={!capability?.available || restarting}
            className="rounded bg-[#da3633] px-3 py-2 text-sm text-white disabled:cursor-not-allowed disabled:opacity-40"
          >
            {restarting ? "Restarting…" : local ? "Restart platform" : "Request restart"}
          </button>
          {capability && (
            <span className={`rounded px-2 py-0.5 text-xs ${capability.available ? "bg-[#238636]/20 text-[#3fb950]" : "bg-[#9e6a03]/20 text-[#d29922]"}`}>
              {capability.available ? ({ local: "Local runner", worker: "Ready", render: "Render API" }[capability.mode] || "Webhook ready") : "Not available"}
            </span>
          )}
        </div>
        <p className="mt-2 text-xs text-[#8b949e]">{capability?.detail || "Checking restart support…"}</p>
      </section>
      {[
        ["Training jobs", jobs.training],
        ["Export jobs", jobs.exports],
        ["Notification delivery exceptions", jobs.deliveries],
      ].map(([title, rows]) => (
        <section key={title} className="rounded-lg border border-[#30363d] bg-[#161b22] p-4">
          <h2 className="mb-2 font-medium">{title}</h2>
          <div className="max-h-72 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-[#8b949e]"><tr><th className="pb-2">ID</th><th>Status</th><th>Created</th><th>Error</th></tr></thead>
              <tbody>
                {(rows || []).map((row) => (
                  <tr key={row.id} className="border-t border-[#30363d]">
                    <td className="py-2">{row.id}</td><td>{row.status}</td>
                    <td>{row.created_at?.slice?.(0, 19) ?? "—"}</td>
                    <td className="max-w-md truncate text-[#f85149]">{row.error_message || row.last_error || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </div>
  );
}
