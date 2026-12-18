import { useState } from "react";
import { api } from "../api/client.js";
import { tradeEntryLabel } from "../utils/feedbackLabels.js";
import EntryDetailsForm from "./EntryDetailsForm.jsx";

const TIMING = {
  ok: { box: "border-green-700/60 bg-green-950/30 text-green-200", title: "Good time to enter" },
  warn: { box: "border-amber-600/70 bg-amber-950/30 text-amber-100", title: "Careful: check before entering" },
  late: { box: "border-red-600/70 bg-red-950/40 text-red-100", title: "Not a good time to enter" },
};

/** The best place to get in, with the order type to use from where price is now. */
function IdealEntry({ ideal, note, livePrice }) {
  if (!ideal) {
    return note ? <p className="mt-2 rounded border border-slate-600 bg-slate-900/60 p-2 text-slate-300">{note}</p> : null;
  }
  const buy = ideal.order.startsWith("BUY");
  return (
    <div className="mt-2 rounded-md border border-sky-600/70 bg-slate-950/70 p-2 text-slate-200">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-sky-300">🎯 Ideal entry point</p>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className={`text-base font-bold ${buy ? "text-green-300" : "text-red-300"}`}>{ideal.price}</span>
        <span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${buy ? "bg-green-900/60 text-green-200" : "bg-red-900/60 text-red-200"}`}>
          {ideal.order}
        </span>
        <span className="text-slate-400">
          good zone {ideal.zone[0]} – {ideal.zone[1]}
        </span>
      </div>
      <p className="mt-1 text-slate-400">
        Stop {ideal.stop_loss} · Target {ideal.take_profit}
        {ideal.rr_ideal != null && <> · R:R at ideal <strong className="text-slate-200">1:{ideal.rr_ideal}</strong></>}
        {livePrice != null && (
          <> · at current price {ideal.rr_now != null ? <strong className="text-slate-200">1:{ideal.rr_now}</strong> : "n/a"}</>
        )}
      </p>
      <p className="mt-1">{ideal.how}</p>
    </div>
  );
}

/** Accept / Reject for a signal. Accept first asks the server whether it is still a good
 * time to enter (price vs entry/stop/target, signal age, market open). Anything other
 * than "ok" shows the reasons and needs a second click ("Enter anyway"). */
export default function TradeEntryFeedback({ review, busy, onSubmit, compact = false, bar = false }) {
  const [check, setCheck] = useState(null);
  const [checking, setChecking] = useState(false);
  const [details, setDetails] = useState(false);

  if (!review?.can_record_trade_entry) {
    if (review?.user_trade_entry) {
      return (
        <p className={`text-slate-400 ${compact || bar ? "text-xs" : "text-sm"}`}>
          Trade entry: {tradeEntryLabel(review.user_trade_entry)}
        </p>
      );
    }
    return null;
  }

  async function accept() {
    setChecking(true);
    try {
      const res = await api(`/my/reviews/${review.id}/entry-check`);
      if (res.level === "ok") {
        setCheck(res);
        setDetails(true);
      } else {
        setCheck(res);
      }
    } catch {
      // The check is advice only: if it fails, ask the user to confirm themselves.
      setCheck({ level: "warn", reasons: ["Could not check the live price. Look at the chart before entering."] });
    } finally {
      setChecking(false);
    }
  }

  const t = check && TIMING[check.level];
  const small = compact || bar;
  return (
    <div
      className={`rounded-lg border border-sky-800/50 bg-sky-950/20 ${bar ? "p-2" : compact ? "mt-2 p-2" : "mt-3 p-3"}`}
      onClick={(e) => e.stopPropagation()}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className={`font-medium text-sky-200 ${small ? "text-xs" : "text-sm"}`}>Did you take this trade?</span>
        <button
          type="button"
          disabled={busy || checking || details || check?.level === "warn" || check?.level === "late"}
          onClick={accept}
          className="rounded border border-green-600/70 bg-green-950/30 px-3 py-1.5 text-xs font-medium text-green-300 hover:bg-green-950/50 disabled:opacity-50"
        >
          {checking ? "Checking timing…" : "Accept — I entered"}
        </button>
        <button
          type="button"
          disabled={busy || checking}
          onClick={() => onSubmit(review.id, "DID_NOT_TAKE")}
          className="rounded border border-slate-600 px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800 disabled:opacity-50"
        >
          Reject — I did not take it
        </button>
      </div>
      {details && (
        <EntryDetailsForm
          reviewId={review.id}
          busy={busy}
          onConfirm={(entry) => { onSubmit(review.id, "ENTERED", entry); setDetails(false); setCheck(null); }}
          onCancel={() => { setDetails(false); setCheck(null); }}
        />
      )}
      {t && !(details && check?.level === "ok") && (
        <div className={`mt-2 rounded border p-2 text-xs ${t.box}`} role="alert">
          <p className="font-semibold">
            {check.level === "late" ? "⛔ " : check.level === "warn" ? "⚠ " : "✓ "}
            {t.title}
            {check.price != null && <span className="font-normal opacity-80"> · live price {check.price}</span>}
          </p>
          <ul className="mt-1 list-inside list-disc space-y-0.5">
            {check.reasons.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
          <IdealEntry ideal={check.ideal_entry} note={check.ideal_note} livePrice={check.price} />
          {check.level !== "ok" && (
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => { setDetails(true); setCheck(null); }}
                className={`rounded px-3 py-1 font-medium text-white disabled:opacity-50 ${
                  check.level === "late" ? "bg-red-700 hover:bg-red-600" : "bg-amber-700 hover:bg-amber-600"
                }`}
              >
                I already entered — record it anyway
              </button>
              <button
                type="button"
                onClick={() => setCheck(null)}
                className="rounded border border-slate-500 px-3 py-1 text-slate-200 hover:bg-slate-800"
              >
                Cancel
              </button>
            </div>
          )}
        </div>
      )}
      {!compact && !bar && !t && (
        <p className="mt-2 text-xs text-slate-400">
          Accept checks the live price and the signal&apos;s age first, and warns you if it is too late to enter.
        </p>
      )}
    </div>
  );
}
