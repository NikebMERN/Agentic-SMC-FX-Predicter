import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client.js";
import ApprovedRoute from "../components/ApprovedRoute.jsx";
import AnalysisChart from "../components/AnalysisChart.jsx";
import TradeEntryFeedback from "../components/TradeEntryFeedback.jsx";
import ReadyMark from "../components/ReadyMark.jsx";
import { isTradeAction } from "../utils/tradeActions.js";

const ACTION_COLOR = {
  BUY_BIAS: "text-green-400",
  SELL_BIAS: "text-red-400",
  WAIT_FOR_CONFIRMATION: "text-yellow-400",
  NO_TRADE: "text-amber-400",
};

function DecisionSummary({ result, waitReason, confirmationReason }) {
  const d = result?.decision;
  const pred = result?.prediction;
  const mtfCtx = result?.mtf_context;
  if (!d) return null;

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900 p-4">
      {waitReason && (
        <div className="mb-3 rounded border border-yellow-900/50 bg-yellow-950/20 p-3">
          <p className="text-xs uppercase tracking-wide text-yellow-400">You were waiting for</p>
          <p className="mt-1 text-sm text-yellow-100">{waitReason}</p>
        </div>
      )}
      {confirmationReason && (
        <div className="mb-3 rounded border border-green-900/50 bg-green-950/20 p-3">
          <p className="text-xs uppercase tracking-wide text-green-400">Confirmation</p>
          <p className="mt-1 text-sm text-green-100">{confirmationReason}</p>
        </div>
      )}
      <p className="text-lg">
        {result.symbol} →{" "}
        <strong className={ACTION_COLOR[d.action] || "text-slate-200"}>{d.action}</strong>{" "}
        ({(d.confidence * 100).toFixed(0)}%)
      </p>
      {pred?.entryPlan && (
        <p className="mt-1 text-xs text-slate-400">
          Invalidation: {pred.entryPlan.invalidationPrice ?? "—"} · Target: {pred.entryPlan.targetLiquidityPrice ?? "—"}
        </p>
      )}
      {d.entry != null && (
        <div className="mt-3 grid grid-cols-3 gap-2">
          <div className="rounded border border-slate-700 bg-slate-950 p-3 text-center">
            <div className="text-xs uppercase tracking-wide text-slate-500">Entry</div>
            <div className="mt-1 text-base font-semibold text-slate-100">{d.entry}</div>
          </div>
          <div className="rounded border border-red-900/60 bg-red-950/30 p-3 text-center">
            <div className="text-xs uppercase tracking-wide text-red-400">Stop Loss</div>
            <div className="mt-1 text-base font-semibold text-red-300">
              {d.invalidation_price ?? d.stop_loss}
            </div>
          </div>
          <div className="rounded border border-green-900/60 bg-green-950/30 p-3 text-center">
            <div className="text-xs uppercase tracking-wide text-green-400">Take Profit</div>
            <div className="mt-1 text-base font-semibold text-green-300">
              {d.target_liquidity ?? d.take_profit}
            </div>
          </div>
        </div>
      )}
      {result?.chart ? (
        <div className="mt-3">
          <AnalysisChart chart={result.chart} height={380} />
        </div>
      ) : result?.symbol && (
        <div className="mt-3">
          {/* No saved analysis chart: live candles on the same chart, with the trade levels. */}
          <AnalysisChart
            height={340}
            title={`${result.symbol} · live market`}
            chart={{
              symbol: result.symbol,
              interval: result.interval || "15min",
              action: d?.action,
              candles: [],
              zones: [],
              markers: [],
              levels: [
                d?.entry > 0 && { kind: "entry", price: d.entry, label: "Entry" },
                (d?.invalidation_price ?? d?.stop_loss) > 0 && { kind: "sl", price: d.invalidation_price ?? d.stop_loss, label: "SL" },
                (d?.target_liquidity ?? d?.take_profit) > 0 && { kind: "tp", price: d.target_liquidity ?? d.take_profit, label: "TP" },
              ].filter(Boolean),
            }}
          />
        </div>
      )}
      {mtfCtx?.notes?.length > 0 && (
        <ul className="mt-2 list-inside list-disc text-xs text-slate-400">
          {mtfCtx.notes.slice(0, 3).map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

const RESULT_STYLE = {
  won: { box: "border-green-600/70 bg-green-950/30", title: "text-green-300", label: "Trade successful" },
  lost: { box: "border-red-700/70 bg-red-950/30", title: "text-red-300", label: "Trade not successful" },
  no_hit: { box: "border-slate-600 bg-slate-900", title: "text-slate-200", label: "No result: neither level hit" },
  running: { box: "border-sky-800/70 bg-sky-950/20", title: "text-sky-300", label: "Trade running" },
  not_tracked: { box: "border-slate-700 bg-slate-900", title: "text-slate-300", label: "Not tracked" },
};

const TRAINING_TEXT = {
  used: "This result is used to train the AI.",
  waiting: "This result is saved and waiting to be approved for training.",
  rejected: "This result was left out of training (it did not pass the quality checks).",
  saving: "This result is being saved as training data for the AI.",
  after_result: "Once the result is known it is saved as training data for the AI.",
};

function when(iso) {
  return iso ? new Date(iso).toLocaleString() : null;
}

function TradeResult({ result }) {
  if (!result) return null;
  const style = RESULT_STYLE[result.status] || RESULT_STYLE.not_tracked;
  return (
    <div className={`mb-3 rounded-lg border-2 p-4 ${style.box}`}>
      <p className="text-xs uppercase tracking-wide text-slate-400">Trade result</p>
      <p className={`mt-1 text-lg font-semibold ${style.title}`}>{style.label}</p>
      <p className="mt-1 text-sm text-slate-300">{result.text}</p>
      {(result.status === "won" || result.status === "lost" || result.status === "no_hit") && (
        <p className="mt-2 text-xs text-slate-400">
          {result.r_multiple != null && <>Result: {result.r_multiple > 0 ? "+" : ""}{result.r_multiple}R · </>}
          {result.hold_hours != null && <>held {result.hold_hours} h · </>}
          checked {when(result.checked_at)}
        </p>
      )}
      {result.status === "running" && result.result_due_at && (
        <p className="mt-2 text-xs text-slate-400">Result expected by {when(result.result_due_at)}.</p>
      )}
      {result.status !== "not_tracked" && (
        <p className="mt-2 text-xs text-slate-400">{TRAINING_TEXT[result.training] || ""}</p>
      )}
    </div>
  );
}

export default function ConfirmPage() {
  const { id } = useParams();
  const [watch, setWatch] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [tradeError, setTradeError] = useState("");
  const [tradeEntryBusy, setTradeEntryBusy] = useState(false);
  const [tradeEntryReview, setTradeEntryReview] = useState(null);

  const loadWatch = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      let data = await api(`/my/confirmations/${id}`);
      // Older confirmed setups may not have their trade record yet: create it (free).
      if (data.status === "confirmed" && !data.confirmed_review_id) {
        try {
          data = await api(`/my/confirmations/${id}/materialize`, { method: "POST" });
        } catch {
          /* show the setup anyway */
        }
      }
      setWatch(data);
      if (data.review && isTradeAction(data.review.predicted_action)) {
        setTradeEntryReview({
          id: data.review.id,
          can_record_trade_entry: data.review.can_record_trade_entry,
          user_trade_entry: data.review.user_trade_entry,
        });
      }
    } catch (err) {
      setError(err.message || "Could not load confirmation.");
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    loadWatch();
  }, [loadWatch]);

  async function submitTradeEntry(reviewId, feedback, entry = null) {
    setTradeEntryBusy(true);
    setTradeError("");
    try {
      await api(`/my/reviews/${reviewId}/feedback`, {
        method: "POST",
        body: JSON.stringify({ feedback, kind: "trade_entry", ...(entry ? { entry } : {}) }),
      });
      setTradeEntryReview((prev) =>
        prev ? { ...prev, can_record_trade_entry: false, user_trade_entry: feedback } : prev,
      );
    } catch (err) {
      setTradeError(err.message || "Could not save your response.");
    } finally {
      setTradeEntryBusy(false);
    }
  }

  const confirmed = watch?.status === "confirmed";

  return (
    <ApprovedRoute>
      <div className="mx-auto max-w-3xl px-4 py-8">
        <div className="mb-4 flex items-center justify-between">
          <h1 className="text-xl font-semibold text-slate-100">Setup confirmation</h1>
          <Link to="/predict" className="text-sm text-sky-400 hover:underline">
            Back to Predict
          </Link>
        </div>

        {loading && <p className="text-slate-400">Loading…</p>}
        {error && <p className="mb-3 text-sm text-red-400">{error}</p>}

        {!loading && watch?.status === "expired" && (
          <div className="rounded-lg border border-slate-700 bg-slate-900 p-4">
            <ReadyMark confirmation={{ status: "expired" }} size="lg" />
            <p className="mt-2 text-sm text-slate-300">
              {watch.symbol} never confirmed before the watch ran out. Do not enter it.
            </p>
          </div>
        )}

        {!loading && (watch?.status === "watching" || watch?.status === "waiting") && (
          <div className="rounded-lg border border-yellow-800/50 bg-yellow-950/20 p-4">
            <ReadyMark action="WAIT_FOR_CONFIRMATION" size="lg" />
            <p className="mt-2 font-medium text-yellow-200">
              {watch.symbol} is still waiting for confirmation. Do not enter yet.
            </p>
            <p className="mt-2 text-sm text-slate-300">{watch.wait_reason}</p>
            <p className="mt-3 text-xs text-slate-500">
              We will notify you on web and Telegram when the setup confirms.
            </p>
          </div>
        )}

        {!loading && confirmed && (
          <>
            <div className="mb-3">
              <ReadyMark
                confirmation={{ status: "confirmed", confirmed_action: watch.confirmed_action }}
                size="lg"
                showLink={false}
              />
            </div>
            <TradeResult result={watch.trade_result} />
            {tradeError && <p className="mb-2 text-sm text-red-400">{tradeError}</p>}
            {tradeEntryReview && watch.trade_result?.status === "running" && (
              <div className="mb-3">
                <TradeEntryFeedback review={tradeEntryReview} busy={tradeEntryBusy} onSubmit={submitTradeEntry} bar />
              </div>
            )}
            {watch.snapshot && (
              <DecisionSummary
                result={watch.snapshot}
                waitReason={watch.wait_reason}
                confirmationReason={watch.confirmation_reason}
              />
            )}
          </>
        )}
      </div>
    </ApprovedRoute>
  );
}
