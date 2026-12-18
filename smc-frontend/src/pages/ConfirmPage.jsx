import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client.js";
import { useAuth } from "../context/auth.js";
import ApprovedRoute from "../components/ApprovedRoute.jsx";
import AnalysisChart from "../components/AnalysisChart.jsx";
import TradeEntryFeedback from "../components/TradeEntryFeedback.jsx";
import ReadyMark from "../components/ReadyMark.jsx";
import { confirmSpend, quotaChanged } from "../components/SpendConfirm.jsx";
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

export default function ConfirmPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { setProfile } = useAuth();
  const [watch, setWatch] = useState(null);
  const [step, setStep] = useState("prompt");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [tradeError, setTradeError] = useState("");
  const [result, setResult] = useState(null);
  const [tradeEntryReview, setTradeEntryReview] = useState(null);
  const [tradeEntryBusy, setTradeEntryBusy] = useState(false);

  const loadWatch = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api(`/my/confirmations/${id}`);
      setWatch(data);
      if (data.status !== "confirmed") {
        setStep("waiting");
      } else if (data.review?.id) {
        setStep("ready");
        setResult(data.snapshot || data.analyze_result || null);
        if (isTradeAction(data.review.predicted_action)) {
          setTradeEntryReview({
            id: data.review.id,
            can_record_trade_entry: data.review.can_record_trade_entry,
            user_trade_entry: data.review.user_trade_entry,
          });
        }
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

  async function skipAnalyze() {
    setBusy(true);
    setError("");
    try {
      const data = await api(`/my/confirmations/${id}/materialize`, { method: "POST" });
      setWatch(data);
      setResult(data.snapshot);
      setStep("ready");
      if (data.review && isTradeAction(data.review.predicted_action)) {
        setTradeEntryReview({
          id: data.review.id,
          can_record_trade_entry: data.review.can_record_trade_entry,
          user_trade_entry: data.review.user_trade_entry,
        });
      }
    } catch (err) {
      setError(err.message || "Could not load setup.");
    } finally {
      setBusy(false);
    }
  }

  async function runFreshAnalyze() {
    if (!(await confirmSpend({
      cost: 1,
      action: `Fresh analysis of ${watch?.symbol || "this setup"}`,
      detail: "Re-runs the full analysis now instead of waiting for the next automatic check (those are free).",
    }))) return;
    setBusy(true);
    setError("");
    try {
      const data = await api(`/my/confirmations/${id}/analyze`, { method: "POST" });
      quotaChanged();
      setWatch(data);
      setResult(data.analyze_result || data.snapshot);
      setStep("ready");
      if (data.review && isTradeAction(data.review.predicted_action)) {
        setTradeEntryReview({
          id: data.review.id,
          can_record_trade_entry: data.review.can_record_trade_entry,
          user_trade_entry: data.review.user_trade_entry,
        });
      }
      if (data.quota) {
        const me = await api("/me");
        setProfile(me);
      }
    } catch (err) {
      if (err.body?.code === "disclosure_required") {
        navigate("/predict", { state: { fromConfirm: id } });
      } else {
        setError(err.message || "Analysis failed.");
      }
    } finally {
      setBusy(false);
    }
  }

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
              {watch.symbol} never confirmed before the watch ran out. Do not enter it; run a fresh analysis instead.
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

        {!loading && watch?.status === "confirmed" && step === "prompt" && (
          <div className="rounded-lg border-2 border-green-600/70 bg-green-950/20 p-4">
            <ReadyMark
              confirmation={{ status: "confirmed", confirmed_action: watch.confirmed_action }}
              size="lg"
              showLink={false}
            />
            <p className="mt-2 font-medium text-green-200">
              {watch.symbol} {watch.confirmed_action}: the setup you were waiting for has confirmed.
            </p>
            <p className="mt-2 text-sm text-slate-300">
              You were waiting for: {watch.wait_reason}
            </p>
            <p className="mt-1 text-sm text-green-300">{watch.confirmation_reason}</p>
            <p className="mt-4 text-sm text-slate-400">
              Would you like a fresh analysis before you decide whether to enter?
            </p>
            <div className="mt-4 flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={runFreshAnalyze}
                className="rounded bg-sky-600 px-4 py-2 text-sm text-white hover:bg-sky-500 disabled:opacity-50"
              >
                {busy ? "Analyzing…" : "Yes — run fresh analysis"}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={skipAnalyze}
                className="rounded border border-slate-600 px-4 py-2 text-sm text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                No — show confirmed setup
              </button>
            </div>
          </div>
        )}

        {!loading && step === "ready" && result && (
          <>
            {watch?.status === "confirmed" && (
              <div className="mb-3">
                <ReadyMark
                  confirmation={{ status: "confirmed", confirmed_action: watch.confirmed_action }}
                  size="lg"
                  showLink={false}
                />
              </div>
            )}
            {tradeError && <p className="mb-2 text-sm text-red-400">{tradeError}</p>}
            {tradeEntryReview && (
              <div className="mb-3">
                <TradeEntryFeedback review={tradeEntryReview} busy={tradeEntryBusy} onSubmit={submitTradeEntry} bar />
              </div>
            )}
            <DecisionSummary
              result={result}
              waitReason={watch?.wait_reason}
              confirmationReason={watch?.confirmation_reason}
            />
          </>
        )}
      </div>
    </ApprovedRoute>
  );
}
