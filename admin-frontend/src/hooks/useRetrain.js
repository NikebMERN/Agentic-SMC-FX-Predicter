import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";

const POLL_MS = 2000;

/** Plain-language summary of a finished training run. */
export function describeRun(run) {
  if (!run) return { level: "error", text: "Retrain result unknown" };
  const notes = (run.notes || []).join(" · ");
  if (run.status === "SKIPPED") {
    return { level: "warning", text: `Retrain #${run.id} skipped. ${run.error_message || "Not enough training data."}` };
  }
  if (run.status === "FAILED") {
    return { level: "error", text: `Retrain #${run.id} failed: ${run.error_message || "unknown error"}` };
  }
  const created = run.models_created || 0;
  const promoted = run.models_promoted || 0;
  let text = `Retrain #${run.id} finished: ${run.pairs_processed || 0} model group(s) trained, `
    + `${created} candidate(s), ${promoted} promoted to champion.`;
  if (notes) text += ` ${notes}`;
  if (run.status === "COMPLETED_WITH_ERRORS") text += ` Errors: ${run.error_message || "see Training tab"}`;
  if (run.status === "COMPLETED_WITH_ERRORS" || (created > 0 && promoted === 0) || created === 0) {
    return { level: "warning", text };
  }
  return { level: "success", text };
}

/**
 * Start a background retrain (POST returns 202 + run_id) and follow it until it ends.
 * onFinish(run, summary) runs once with the final training run.
 */
export function useRetrain({ onFinish } = {}) {
  const [runId, setRunId] = useState(null);
  const [running, setRunning] = useState(false);
  const finishRef = useRef(onFinish);
  finishRef.current = onFinish;

  useEffect(() => {
    if (!runId) return undefined;
    let alive = true;
    const tick = async () => {
      try {
        const { run } = await api(`/ml/training-runs/${runId}`);
        if (!alive) return;
        if (run && run.status !== "RUNNING") {
          setRunning(false);
          setRunId(null);
          finishRef.current?.(run, describeRun(run));
        }
      } catch {
        /* keep polling: a transient error should not lose the run */
      }
    };
    const id = window.setInterval(tick, POLL_MS);
    tick();
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [runId]);

  const start = useCallback(async (path, body = {}) => {
    const res = await api(path, { method: "POST", body: JSON.stringify(body) });
    if (res.run_id) {
      setRunning(true);
      setRunId(res.run_id);
    }
    return res;
  }, []);

  return { start, running, runId };
}
