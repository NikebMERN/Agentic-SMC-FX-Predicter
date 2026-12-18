import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";

/*
 * One "Are you sure?" step before anything that uses predictions (quota).
 *
 *   if (!(await confirmSpend({ cost: 1, action: "Analyze EURUSD" }))) return;
 *
 * <SpendConfirmHost /> is mounted once in App. It shows how many predictions the
 * action uses and how many the user has left, and blocks the action when they have
 * too few (with a link to request more).
 */
let openDialog = null;

export function confirmSpend({ cost = 1, action, detail, summary, okLabel } = {}) {
  if (!openDialog) return Promise.resolve(window.confirm(`${action}: uses ${cost} prediction(s). Continue?`));
  return new Promise((resolve) => openDialog({ cost, action, detail, summary, okLabel, resolve }));
}

/** Tell the header to reload the predictions-left count. */
export function quotaChanged() {
  window.dispatchEvent(new Event("smartflow:quota"));
}

export function SpendConfirmHost() {
  const [req, setReq] = useState(null);
  const [left, setLeft] = useState(null);
  const okRef = useRef(null);

  useEffect(() => {
    openDialog = (r) => {
      setLeft(null);
      setReq(r);
      api("/me")
        .then((me) => setLeft(me.signals_remaining ?? 0))
        .catch(() => setLeft(undefined));
    };
    return () => {
      openDialog = null;
    };
  }, []);

  useEffect(() => {
    if (!req) return undefined;
    const onKey = (e) => {
      if (e.key === "Escape") close(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  useEffect(() => {
    if (req && left != null) okRef.current?.focus();
  }, [req, left]);

  function close(ok) {
    req?.resolve(ok);
    setReq(null);
  }

  if (!req) return null;
  const short = typeof left === "number" && left < req.cost;
  const plural = req.cost === 1 ? "prediction" : "predictions";

  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 px-4" role="presentation"
      onMouseDown={(e) => e.target === e.currentTarget && close(false)}>
      <div role="dialog" aria-modal="true" aria-labelledby="spend-title"
        className="w-full max-w-sm rounded-xl border border-slate-700 bg-slate-900 p-5 shadow-2xl">
        <h2 id="spend-title" className="text-base font-semibold text-slate-100">Are you sure?</h2>
        <p className="mt-2 text-sm text-slate-300">
          <span className="font-medium text-slate-100">{req.action}</span>{" "}
          {req.summary || (<>uses <span className="font-semibold text-amber-300">{req.cost} {plural}</span>.</>)}
        </p>
        {req.detail && <p className="mt-1 text-xs text-slate-400">{req.detail}</p>}
        <p className="mt-3 text-sm text-slate-400">
          {left === null && "Checking your balance…"}
          {left === undefined && "Couldn't load your balance."}
          {typeof left === "number" && !short && req.cost > 0 && (
            <>You have <span className="text-slate-100">{left}</span> left; after this,{" "}
              <span className="text-slate-100">{left - req.cost}</span>.</>
          )}
          {typeof left === "number" && req.cost === 0 && (
            <>You have <span className="text-slate-100">{left}</span> left.</>
          )}
          {short && (
            <span className="text-rose-300">
              You have {left} left, not enough. Request more from the bell menu.
            </span>
          )}
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button type="button" onClick={() => close(false)}
            className="rounded-lg border border-slate-600 px-4 py-2 text-sm text-slate-200 hover:bg-slate-800">
            Cancel
          </button>
          <button type="button" ref={okRef} disabled={short || left === null} onClick={() => close(true)}
            className="rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-40">
            {req.okLabel || `Yes, use ${req.cost}`}
          </button>
        </div>
      </div>
    </div>
  );
}
