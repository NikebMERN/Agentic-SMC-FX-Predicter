import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client.js";
import { useAuth } from "../context/auth.js";
import ApprovedRoute from "../components/ApprovedRoute.jsx";
import AnalysisChart from "../components/AnalysisChart.jsx";
import AnalysisOptions from "../components/AnalysisOptions.jsx";
import TradeEntryFeedback from "../components/TradeEntryFeedback.jsx";
import ReadyMark from "../components/ReadyMark.jsx";
import RiskPlanner from "../components/RiskPlanner.jsx";
import { pipSizeFor } from "../utils/riskMath.js";
import { confirmSpend, quotaChanged } from "../components/SpendConfirm.jsx";
import { isTradeAction } from "../utils/tradeActions.js";

const ACTION_LABEL = {
  BUY_BIAS: "BUY",
  SELL_BIAS: "SELL",
  WAIT_FOR_CONFIRMATION: "WAIT FOR CONFIRMATION",
  NO_TRADE: "NO TRADE",
};
const ACTION_BG = {
  BUY_BIAS: "border-green-700/60 bg-green-950/30",
  SELL_BIAS: "border-red-700/60 bg-red-950/30",
  WAIT_FOR_CONFIRMATION: "border-yellow-700/50 bg-yellow-950/20",
  NO_TRADE: "border-slate-700 bg-slate-900",
};
const DEFAULT_OPTS = { strategy: "both", trading_style: "intraday", timeframe_mode: "auto", timeframes: null, min_confidence: 55 };

function Section({ title, children, defaultOpen = false }) {
  return (
    <details open={defaultOpen} className="group mt-3 rounded-lg border border-slate-800 bg-slate-950/40">
      <summary className="cursor-pointer select-none px-3 py-2 text-xs font-medium uppercase tracking-wide text-slate-400 hover:text-slate-200">
        {title}
      </summary>
      <div className="px-3 pb-3">{children}</div>
    </details>
  );
}

const ACTION_COLOR = {
  BUY_BIAS: "text-green-400",
  SELL_BIAS: "text-red-400",
  WAIT_FOR_CONFIRMATION: "text-yellow-400",
  NO_TRADE: "text-amber-400",
};

export default function PredictPage() {
  const { symbol: routeSymbol } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { setProfile } = useAuth();
  const autoAnalyzePending = useRef(null);
  const autoAnalyzeConsumed = useRef(false);
  const [pairs, setPairs] = useState(["EURUSD"]);
  const [symbol, setSymbol] = useState(routeSymbol?.toUpperCase() || "EURUSD");
  const [opts, setOpts] = useState(DEFAULT_OPTS);
  const [singleTf, setSingleTf] = useState("");
  const [showOptions, setShowOptions] = useState(false);
  const [floor, setFloor] = useState(35);
  const [balance, setBalance] = useState(() => localStorage.getItem("walletBalance") || "1000");
  const [riskPct, setRiskPct] = useState(1);
  const [walletSave, setWalletSave] = useState("idle");
  const [calc, setCalc] = useState(null);
  const [pullLatest, setPullLatest] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [tradeError, setTradeError] = useState("");
  const [result, setResult] = useState(null);
  const [disclosureAccepted, setDisclosureAccepted] = useState(true);
  const [showDisclosure, setShowDisclosure] = useState(false);
  const [disclaimer, setDisclaimer] = useState("Probabilistic signal — not financial advice.");
  const [tradeEntryReview, setTradeEntryReview] = useState(null);
  const [tradeEntryBusy, setTradeEntryBusy] = useState(false);
  const [profileLoaded, setProfileLoaded] = useState(false);
  const [autoRunNotice, setAutoRunNotice] = useState("");

  useEffect(() => {
    if (routeSymbol) setSymbol(routeSymbol.toUpperCase());
  }, [routeSymbol]);

  useEffect(() => {
    api("/pairs")
      .then((d) => {
        const list = [...(d.pairs || ["EURUSD"])].sort();
        setPairs(list);
      })
      .catch(() => {});
    api("/my/trading-profile")
      .then((p) => {
        if (Number(p.balance) > 0) setBalance(String(p.balance));
        if (Number(p.risk_pct) > 0) setRiskPct(Number(p.risk_pct));
      })
      .catch(() => {});
    api("/my/preferences")
      .then((p) => setOpts({ ...DEFAULT_OPTS, ...p.preferences }))
      .catch(() => {});
    api("/my/strictness?confidence=55")
      .then((s) => s.floor && setFloor(s.floor))
      .catch(() => {});
    api("/me")
      .then((me) => {
        setDisclosureAccepted(Boolean(me.risk_disclosure_accepted));
        if (me.disclaimer) setDisclaimer(me.disclaimer);
        if (!me.risk_disclosure_accepted) setShowDisclosure(true);
        setProfileLoaded(true);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    const cfg = location.state?.autoAnalyze;
    if (!cfg) return;
    autoAnalyzePending.current = cfg;
    autoAnalyzeConsumed.current = false;
    navigate(location.pathname, { replace: true, state: null });
  }, [location.state, location.pathname, navigate]);

  const executeAnalyze = useCallback(async (overrides = {}) => {
    const sym = (overrides.symbol ?? symbol).toUpperCase();
    const o = { ...opts, ...(overrides.opts || {}) };
    const tf = overrides.interval ?? singleTf;
    const fetchLatest = overrides.fetch ?? pullLatest;

    if (!disclosureAccepted) {
      setShowDisclosure(true);
      return;
    }
    const styleName = { scalping: "Scalping", intraday: "Intraday", swing: "Swing" }[o.trading_style] || "Your";
    if (!(await confirmSpend({
      cost: 1,
      action: `Analyze ${sym}`,
      detail: `${styleName} analysis${tf ? ` on ${tf}` : ""}. If it says WAIT, the READY TO ENTER alert later uses 1 more, only if it fires.`,
    }))) {
      setAutoRunNotice("");
      return;
    }
    setLoading(true);
    setError("");
    setTradeError("");
    setResult(null);
    setCalc(null);
    setTradeEntryReview(null);
    try {
      const body = {
        symbol: sym, horizon: o.trading_style, fetch: fetchLatest, strategy: o.strategy,
        min_confidence: o.min_confidence, timeframe_mode: o.timeframe_mode,
      };
      if (Number(balance) > 0) body.balance = Number(balance);
      if (Number(riskPct) > 0) body.risk_pct = Math.min(5, Number(riskPct));
      if (tf) {
        body.interval = tf;
        body.mtf = false;
      } else {
        body.mtf = true;
        if (o.timeframe_mode === "custom" && o.timeframes) body.timeframes = o.timeframes;
      }
      const r = await api("/analyze", {
        method: "POST",
        body: JSON.stringify(body),
      });
      setResult(r);
      if (r.calculator) setCalc(r.calculator);
      if (r.review_id) {
        const action = r.decision?.action || "";
        setTradeEntryReview(
          isTradeAction(action)
            ? { id: r.review_id, can_record_trade_entry: true, user_trade_entry: null }
            : null,
        );
      } else {
        setTradeEntryReview(null);
      }
      if (r.quota) {
        const me = await api("/me");
        setProfile(me);
      }
      quotaChanged();
    } catch (err) {
      if (err.status === 401) {
        setError("Session expired — please sign in again.");
        navigate("/login", { state: { from: `/predict/${sym}` } });
      } else if (err.code === "disclosure_required") {
        setShowDisclosure(true);
        setError(err.message);
      } else {
        setError(err.message);
      }
    } finally {
      setLoading(false);
      setAutoRunNotice("");
    }
  }, [symbol, opts, singleTf, pullLatest, disclosureAccepted, navigate, setProfile, balance, riskPct]);

  const runPendingAutoAnalyze = useCallback(async () => {
    const cfg = autoAnalyzePending.current;
    if (!cfg || autoAnalyzeConsumed.current || !profileLoaded) return;
    if (!disclosureAccepted) return;

    autoAnalyzeConsumed.current = true;
    autoAnalyzePending.current = null;

    const sym = cfg.symbol?.toUpperCase() || symbol;
    const patch = {};
    if (cfg.horizon) patch.trading_style = cfg.horizon;
    if (cfg.strategy) patch.strategy = cfg.strategy;
    const tf = cfg.mode && cfg.mode !== "mtf" ? cfg.mode : "";

    setSymbol(sym);
    setOpts((prev) => ({ ...prev, ...patch }));
    setSingleTf(tf);
    setAutoRunNotice(`Running fresh analysis for ${sym}…`);

    await executeAnalyze({ symbol: sym, opts: patch, interval: tf });
  }, [profileLoaded, disclosureAccepted, symbol, executeAnalyze]);

  useEffect(() => {
    runPendingAutoAnalyze();
  }, [runPendingAutoAnalyze]);

  async function acceptDisclosure() {
    await api("/me/accept-disclosure", { method: "POST" });
    setDisclosureAccepted(true);
    setShowDisclosure(false);
    await runPendingAutoAnalyze();
  }

  async function run() {
    await executeAnalyze({});
  }

  async function savePreferences() {
    try {
      await api("/my/preferences", { method: "PUT", body: JSON.stringify(opts) });
      setAutoRunNotice("Saved as your default (web and Telegram).");
    } catch (err) {
      setError(err.message);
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

  function changeBalance(value) {
    setBalance(value);
    setWalletSave("idle");
    if (Number(value) > 0) localStorage.setItem("walletBalance", value);
  }

  async function saveWallet() {
    const value = Number(balance);
    if (!(value > 0)) return;
    setWalletSave("saving");
    try {
      await api("/my/trading-profile", { method: "PUT", body: JSON.stringify({ balance: value }) });
      setWalletSave("saved");
    } catch {
      setWalletSave("idle");
    }
  }


  const d = result?.decision;
  const pred = result?.prediction;
  const scores = d?.component_scores || {};
  const mtfCtx = result?.mtf;

  return (
    <ApprovedRoute>
      {showDisclosure && !disclosureAccepted && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="max-w-md rounded-lg border border-slate-600 bg-slate-900 p-6">
            <h2 className="mb-2 text-lg font-semibold">Risk disclosure</h2>
            <p className="mb-4 text-sm text-slate-300">{disclaimer}</p>
            <button onClick={acceptDisclosure} className="rounded bg-sky-600 px-4 py-2 text-sm text-white">
              I understand — continue
            </button>
          </div>
        </div>
      )}
      <div className="mx-auto max-w-5xl px-4 py-6">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-semibold">Analyze</h1>
            <select
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
                navigate(`/predict/${e.target.value}`);
              }}
              className="rounded-md border border-slate-600 bg-slate-900 px-2 py-1 text-sm font-semibold"
            >
              {pairs.map((p) => (
                <option key={p} value={p}>{p}</option>
              ))}
            </select>
          </div>
          <Link to="/" className="text-sm text-sky-400 hover:underline">← All pairs</Link>
        </div>

        <div className="mb-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="rounded-md bg-slate-800 px-2 py-1 text-slate-200">
              {{ both: "SMC + ICT", smc: "SMC only", ict: "ICT only" }[opts.strategy]}
            </span>
            <span className="rounded-md bg-slate-800 px-2 py-1 text-slate-200">
              {{ scalping: "Scalp", intraday: "Intraday", swing: "Daily / swing" }[opts.trading_style] || opts.trading_style}
            </span>
            <span className="rounded-md bg-slate-800 px-2 py-1 text-slate-200">
              {singleTf ? `Single ${singleTf}` : opts.timeframe_mode === "custom" && opts.timeframes
                ? Object.values(opts.timeframes).join(" → ")
                : "Auto top-down"}
            </span>
            <span className="rounded-md bg-slate-800 px-2 py-1 text-slate-200">Min confidence {opts.min_confidence}%</span>
            <button type="button" onClick={() => setShowOptions((v) => !v)} className="text-sky-400 hover:underline">
              {showOptions ? "Hide options" : "Change"}
            </button>
            <div className="ml-auto flex items-center gap-3">
              <label className="flex items-center gap-1 text-slate-400" title="Download the newest candles before analyzing">
                <input type="checkbox" checked={pullLatest} onChange={(e) => setPullLatest(e.target.checked)} />
                Latest data
              </label>
              <button
                onClick={run}
                disabled={loading}
                className="rounded-lg bg-sky-600 px-5 py-2 font-semibold text-white shadow hover:bg-sky-500 disabled:opacity-50"
              >
                {loading ? "Analyzing…" : "Analyze"}
              </button>
            </div>
          </div>
          {showOptions && (
            <div className="mt-4 border-t border-slate-800 pt-4">
              <AnalysisOptions value={opts} onChange={setOpts} floor={floor} />
              <div className="mt-4 flex flex-wrap items-center gap-3">
                <label className="text-xs text-slate-400">
                  Or one timeframe only:{" "}
                  <select
                    value={singleTf}
                    onChange={(e) => setSingleTf(e.target.value)}
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-sm"
                  >
                    <option value="">Off (top-down)</option>
                    {["5min", "15min", "30min", "60min"].map((t) => (
                      <option key={t} value={t}>{t}</option>
                    ))}
                  </select>
                </label>
                <button type="button" onClick={savePreferences} className="ml-auto rounded-md border border-sky-700 px-3 py-1.5 text-sm text-sky-300 hover:bg-sky-900/30">
                  Save as my default
                </button>
              </div>
            </div>
          )}
        </div>

        {error && <p className="mb-3 rounded-md border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">{error}</p>}
        {autoRunNotice && <p className="mb-3 text-sm text-sky-300">{autoRunNotice}</p>}
        {loading && (
          <div className="mb-4 animate-pulse rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-sm text-slate-400">
            Reading {symbol} across timeframes, checking spread, news and risk…
          </div>
        )}
        {!result && (
          <div className="mb-4">
            <AnalysisChart
              key={symbol}
              chart={{ symbol, interval: "15min", candles: [], levels: [], zones: [], markers: [] }}
              height={420}
              title={`${symbol} · live market`}
            />
            <p className="mt-1 text-[11px] text-slate-500">
              Live price chart. Press Analyze to draw the order blocks, FVGs, liquidity, entry, stop and target on it.
            </p>
          </div>
        )}
        {d && (
          <div className={`mb-4 rounded-xl border p-4 ${ACTION_BG[d.action] || "border-slate-700 bg-slate-900"}`}>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="text-xl">
                {result.symbol}{" "}
                <strong className={ACTION_COLOR[d.action] || "text-slate-200"}>
                  {ACTION_LABEL[d.action] || d.action}
                </strong>
              </p>
              <div className="text-right">
                <div className="text-2xl font-bold text-slate-100">{(d.confidence * 100).toFixed(0)}%</div>
                <div className="text-[11px] uppercase text-slate-500">confidence</div>
              </div>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              {{ scalping: "Scalp", intraday: "Intraday", swing: "Daily / swing" }[result.trading_style || opts.trading_style] || opts.trading_style}
              {pred?.score != null && ` · Score ${pred.score}/100`}
              {pred?.higherTimeframeBias && ` · HTF ${pred.higherTimeframeBias}`}
              {mtfCtx?.timeframes_used?.length > 0 && ` · ${mtfCtx.timeframes_used.join(" → ")}`}
              {d.strictness?.level && ` · ${d.strictness.level.replace("_", " ")} rules`}
            </p>
            {d.action === "WAIT_FOR_CONFIRMATION" && (
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-yellow-200/90">
                <ReadyMark action={d.action} size="lg" />
                <span>We keep watching it. When it confirms you get a green READY TO ENTER alert here and on Telegram.</span>
              </div>
            )}
            {tradeError && <p className="mt-2 text-sm text-red-400">{tradeError}</p>}
            {tradeEntryReview && (
              <TradeEntryFeedback review={tradeEntryReview} busy={tradeEntryBusy} onSubmit={submitTradeEntry} bar />
            )}
            {d.relaxed_rules?.length > 0 && (
              <div className="mt-2 rounded-md border border-orange-800/60 bg-orange-950/30 p-2 text-xs text-orange-200">
                <strong>Higher-risk signal.</strong> Your confidence setting allowed these rules to be relaxed:
                <ul className="mt-1 list-inside list-disc">
                  {d.relaxed_rules.map((r, i) => <li key={i}>{r}</li>)}
                </ul>
              </div>
            )}
            {result?.quota && <p className="mt-1 text-xs text-slate-500">{result.quota}</p>}

            {d.entry != null && isTradeAction(d.action) && (
              <div className="mt-3 grid grid-cols-3 gap-2">
                <div className="rounded-lg border border-slate-700 bg-slate-950 p-3 text-center">
                  <div className="text-xs uppercase tracking-wide text-slate-500">Entry</div>
                  <div className="mt-1 text-base font-semibold text-slate-100">{d.entry}</div>
                </div>
                <div className="rounded-lg border border-red-900/60 bg-red-950/30 p-3 text-center">
                  <div className="text-xs uppercase tracking-wide text-red-400">Stop loss</div>
                  <div className="mt-1 text-base font-semibold text-red-300">{d.invalidation_price ?? d.stop_loss}</div>
                  {d.sl_pips != null && <div className="text-xs text-red-400/80">{d.sl_pips} pips</div>}
                </div>
                <div className="rounded-lg border border-green-900/60 bg-green-950/30 p-3 text-center">
                  <div className="text-xs uppercase tracking-wide text-green-400">Take profit</div>
                  <div className="mt-1 text-base font-semibold text-green-300">{d.target_liquidity ?? d.take_profit}</div>
                  {d.tp_pips != null && <div className="text-xs text-green-400/80">{d.tp_pips} pips</div>}
                </div>
              </div>
            )}
            {d.risk_reward != null && isTradeAction(d.action) && (
              <p className="mt-2 text-center text-sm text-slate-400">
                Risk/Reward <span className="font-semibold text-slate-200">1 : {d.risk_reward}</span>
              </p>
            )}
            {!isTradeAction(d.action) && !result.waiting_for && pred?.invalidReasons?.length > 0 && (
              <div className="mt-3 text-sm">
                <div className="text-xs uppercase tracking-wide text-slate-500">Why no trade</div>
                <ul className="mt-1 list-inside list-disc text-amber-300/90">
                  {pred.invalidReasons.slice(0, 5).map((r, i) => <li key={i}>{r}</li>)}
                </ul>
              </div>
            )}
          </div>
        )}

        {d && (
          <div className="mb-4">
            {/* No drawn analysis (e.g. the pair is paused): still show the price chart. */}
            <AnalysisChart
              chart={result.chart || { symbol: result.symbol, interval: result.interval || "15min" }}
              height={460}
              title={result.chart
                ? `${result.symbol} · ${result.chart.interval} · analysis`
                : `${result.symbol} · live market`}
            />
          </div>
        )}

        {d && (
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-4">
            {(() => {
              const plan = result.waiting_for?.limit_plan;
              const usePlan = !isTradeAction(d.action) && plan?.acceptable;
              const entry = usePlan ? plan.entry : d.entry;
              if (entry == null) return null;
              const sl = usePlan ? plan.stop_loss : d.stop_loss ?? d.invalidation_price;
              const tp = usePlan ? plan.take_profit : d.take_profit ?? d.target_liquidity;
              const pip = pipSizeFor(result.symbol || symbol);
              const action = String(d.action || "");
              const dir = String(usePlan ? result.waiting_for.direction : d.direction || "").toLowerCase();
              const side = action.includes("SELL") || dir === "sell" || dir === "bearish" ? "SELL" : "BUY";
              return (
                <>
                  {usePlan && (
                    <p className="mb-2 text-xs text-yellow-300">
                      Sizing below uses the pending {plan.order} plan from the chart.
                    </p>
                  )}
                  <RiskPlanner
                    symbol={result.symbol || symbol}
                    entry={Number(entry)}
                    side={side}
                    aiSlPips={sl != null ? Math.abs(Number(entry) - Number(sl)) / pip : 0}
                    aiTpPips={tp != null ? Math.abs(Number(tp) - Number(entry)) / pip : 0}
                    pipValuePerLot={calc?.pip_value_per_lot_usd}
                    approximatePipValue={Boolean(calc?.approximate)}
                    spreadPips={result.live_spread_pips ?? result.validation?.spread_pips ?? null}
                    balance={balance}
                    onBalanceChange={changeBalance}
                    initialRiskPct={Number(riskPct) || 1}
                    onSaveBalance={saveWallet}
                    saveState={walletSave}
                  />
                </>
              );
            })()}

            <Section title="Why — the analysis" defaultOpen>
              <ul className="space-y-1 text-sm text-slate-300">
                {d.reasoning?.map((r, i) => <li key={i}>• {r}</li>)}
              </ul>
              {pred?.invalidReasons?.length > 0 && (
                <ul className="mt-2 list-inside list-disc text-xs text-amber-300/90">
                  {pred.invalidReasons.slice(0, 6).map((r, i) => <li key={i}>{r}</li>)}
                </ul>
              )}
            </Section>

            {Object.keys(scores).length > 0 && (
              <Section title="Score breakdown">
                <div className="grid gap-2 sm:grid-cols-2">
                  {Object.entries(scores).map(([k, v]) => (
                    <div key={k} className="text-xs">
                      <div className="mb-1 flex justify-between text-slate-400">
                        <span>{k.replace(/_/g, " ")}</span>
                        <span>{Math.round(v)}</span>
                      </div>
                      <div className="h-1.5 rounded bg-slate-800">
                        <div className="h-1.5 rounded bg-sky-600" style={{ width: `${Math.min(100, v)}%` }} />
                      </div>
                    </div>
                  ))}
                </div>
                {(pred?.confidenceBreakdown || result?.signal_v2?.confidence) && (
                  <p className="mt-2 text-xs text-slate-500">
                    Calibrated confidence {(pred?.confidenceBreakdown || result?.signal_v2?.confidence)?.score}/100
                    {" · "}history n={(pred?.confidenceBreakdown || result?.signal_v2?.confidence)?.sample_size ?? 0}
                  </p>
                )}
              </Section>
            )}

            {mtfCtx && (
              <Section title="Top-down timeframes">
                {mtfCtx.h4_bias && <p className="text-sm text-slate-300">{mtfCtx.h4_bias.reason}</p>}
                {mtfCtx.h1_liquidity && (
                  <p className="text-sm text-slate-400">
                    External liquidity: {mtfCtx.h1_liquidity.above?.length ?? 0} unswept pool(s) above ·{" "}
                    {mtfCtx.h1_liquidity.below?.length ?? 0} below
                  </p>
                )}
                {mtfCtx.liquidity_draw && (
                  <p className="text-sm text-sky-300">
                    Draw on liquidity: {mtfCtx.liquidity_draw.level} ({mtfCtx.liquidity_draw.pips_away} pips away)
                  </p>
                )}
                {mtfCtx.notes?.map((n, i) => <p key={i} className="text-xs text-amber-300/70">{n}</p>)}
              </Section>
            )}

            {(pred?.setup || result?.signal_v2?.setup)?.found && (
              <Section title="Named setup">
                <p className="text-sm text-slate-200">
                  {(pred?.setup || result?.signal_v2?.setup)?.name}{" "}
                  <span className="text-slate-400">({(pred?.setup || result?.signal_v2?.setup)?.direction})</span>
                </p>
              </Section>
            )}

            {((pred?.news || result?.signal_v2?.news)?.items?.length > 0 || result?.signal_v2?.fundamentals_status) && (
              <Section title={`News & fundamentals${(pred?.news || result?.signal_v2?.news)?.risk ? ` (${(pred?.news || result?.signal_v2?.news)?.risk})` : ""}`}>
                {result?.signal_v2?.fundamentals_status && (
                  <p className="text-xs text-slate-400">Fundamentals: {String(result.signal_v2.fundamentals_status)}</p>
                )}
                <ul className="mt-1 list-inside list-disc text-xs text-amber-200/80">
                  {((pred?.news || result?.signal_v2?.news)?.items || []).slice(0, 6).map((n, i) => (
                    <li key={i}>{n?.title || n?.event || "Event"}</li>
                  ))}
                </ul>
              </Section>
            )}
            <p className="mt-3 text-xs text-amber-200/70">{d.disclaimer || disclaimer}</p>
          </div>
        )}
        <p className="mt-4 text-sm text-slate-500">
          Results are tracked in{" "}
          <Link to="/history" className="text-sky-400 hover:underline">History</Link>
          {" · "}
          <Link to="/performance" className="text-sky-400 hover:underline">Performance</Link>
        </p>
      </div>
    </ApprovedRoute>
  );
}
