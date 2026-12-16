import { Link } from "react-router-dom";

/** One clear status mark for a WAIT setup:
 *  green  "READY TO ENTER · BUY"  - the setup confirmed, you can enter now
 *  yellow "WAITING FOR CONFIRMATION" - do not enter yet, we alert you
 *  grey   "EXPIRED"               - it never confirmed, skip it */
export default function ReadyMark({ confirmation, action, size = "md", showLink = true }) {
  const status = confirmation?.status || (action === "WAIT_FOR_CONFIRMATION" ? "watching" : null);
  if (!status) return null;
  const big = size === "lg";
  const base = `inline-flex items-center gap-1.5 rounded-full border font-semibold uppercase tracking-wide ${
    big ? "px-3 py-1 text-sm" : "px-2 py-0.5 text-[11px]"
  }`;

  if (status === "confirmed") {
    const dir = String(confirmation.confirmed_action || "").replace("_BIAS", "");
    const sell = dir.startsWith("SELL");
    return (
      <span className="inline-flex flex-wrap items-center gap-2">
        <span
          className={`${base} border-green-500 bg-green-500/15 text-green-300 shadow-[0_0_12px_rgba(34,197,94,0.35)]`}
          title="The setup you were waiting for has confirmed. You can enter now."
        >
          <span className="relative flex h-2 w-2">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-green-400 opacity-75" />
            <span className="relative inline-flex h-2 w-2 rounded-full bg-green-400" />
          </span>
          ✓ Ready to enter
          {dir && <span className={sell ? "text-red-300" : "text-green-200"}>· {dir}</span>}
        </span>
        {showLink && confirmation.link && (
          <Link
            to={confirmation.link}
            onClick={(e) => e.stopPropagation()}
            className={`rounded bg-green-600 font-medium text-white hover:bg-green-500 ${big ? "px-3 py-1 text-sm" : "px-2 py-0.5 text-xs"}`}
          >
            Open trade →
          </Link>
        )}
      </span>
    );
  }
  if (status === "expired") {
    return (
      <span className={`${base} border-slate-600 bg-slate-800 text-slate-400`} title="It never confirmed. Skip it.">
        Expired · did not confirm
      </span>
    );
  }
  return (
    <span
      className={`${base} border-yellow-600 bg-yellow-500/10 text-yellow-300`}
      title="Do not enter yet. You will get a READY TO ENTER alert on the website and Telegram."
    >
      ⏳ Waiting · don&apos;t enter yet
    </span>
  );
}
