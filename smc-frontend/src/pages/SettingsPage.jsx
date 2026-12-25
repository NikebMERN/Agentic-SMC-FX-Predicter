import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client.js";
import AnalysisOptions from "../components/AnalysisOptions.jsx";
import QuotaRequests from "../components/QuotaRequests.jsx";
import { breakdownError } from "../utils/analysisOptions.js";

const DEFAULT_PREFS = {
  strategy: "both",
  trading_style: "intraday",
  timeframe_mode: "auto",
  timeframes: null,
  min_confidence: 55,
  daily_target_pct: 2,
  max_daily_loss_pct: 3,
  web_signals_to_telegram: true,
  ready_alerts: true,
  model_mode: "latest",
  model_pins: {},
};

const MODEL_MODES = [
  ["latest", "Latest model", "The newest approved AI model for each pair, updated automatically after retraining."],
  ["pinned", "Choose a model", "Pick any model the app has ever trained, per pair and timeframe. Pairs you don't choose use the latest."],
  ["rules", "Rules only", "No AI model: the SMC/ICT rule engine alone decides (confidence is capped at 70%)."],
];

function pct(v) {
  return v == null ? "—" : `${Math.round(v * 100)}%`;
}

function ModelPicker({ prefs, set }) {
  const [groups, setGroups] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api("/my/models").then((r) => setGroups(r.groups || [])).catch((e) => setError(e.message));
  }, []);
  const pins = prefs.model_pins || {};

  return (
    <div className="space-y-4">
      <div className="grid gap-2 sm:grid-cols-3">
        {MODEL_MODES.map(([v, label, help]) => (
          <button key={v} type="button" onClick={() => set({ model_mode: v })}
            className={`rounded-xl border p-3 text-left ${prefs.model_mode === v ? "border-sky-500 bg-sky-600/15" : "border-slate-700 hover:border-slate-500"}`}>
            <span className="block text-sm font-medium text-slate-100">{label}</span>
            <span className="mt-1 block text-xs text-slate-400">{help}</span>
          </button>
        ))}
      </div>
      {prefs.model_mode === "pinned" && (
        <div>
          {error && <p className="text-sm text-red-300">{error}</p>}
          {!groups && !error && <p className="text-sm text-slate-400">Loading models…</p>}
          {groups && groups.length === 0 && (
            <p className="rounded-lg border border-dashed border-slate-700 p-4 text-sm text-slate-400">
              No AI models have been trained yet, so every analysis uses the rule engine. Models appear here after
              the first successful retraining.
            </p>
          )}
          {groups && groups.length > 0 && (
            <div className="space-y-3">
              {groups.map((g) => {
                const chosen = pins[g.key] ? String(pins[g.key]) : "latest";
                const v = g.versions.find((x) => String(x.id) === chosen);
                return (
                  <label key={g.key} className="block rounded-lg border border-slate-800 p-3 text-sm">
                    <span className="font-medium text-slate-100">{g.label || g.symbol}</span>
                    <span className="ml-2 text-xs text-slate-400">{g.interval} · {g.trading_style}</span>
                    <select
                      value={chosen}
                      onChange={(e) => {
                        const next = { ...pins };
                        if (e.target.value === "latest") delete next[g.key];
                        else next[g.key] = Number(e.target.value);
                        set({ model_pins: next });
                      }}
                      className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
                    >
                      <option value="latest">Latest (follow the current champion)</option>
                      {g.versions.map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.name} · {x.model_type} · {x.trained_at ? new Date(`${x.trained_at}Z`).toLocaleDateString() : "?"}
                          {x.is_champion ? " · current champion" : ` · ${x.status}`}
                        </option>
                      ))}
                    </select>
                    {v && (
                      <span className="mt-1 block text-xs text-slate-500">
                        Trained on {v.training_records ?? "?"} records · win rate {pct(v.win_rate)} · walk-forward {pct(v.walk_forward_score)}
                        {!v.is_champion && " · not the current champion: it may score worse than the latest"}
                      </span>
                    )}
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
const DEFAULT_LIMITS = { max_risk_pct: 1, daily_loss_limit_pct: 3, max_trades_per_day: 4, confidence_floor: 35 };

function Card({ title, subtitle, children }) {
  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
      <h2 className="text-base font-semibold text-white">{title}</h2>
      {subtitle && <p className="mt-0.5 text-xs text-slate-400">{subtitle}</p>}
      <div className="mt-4">{children}</div>
    </section>
  );
}

function NumberField({ label, help, value, onChange, min, max, step = 1, suffix, error }) {
  return (
    <label className="block text-sm">
      <span className="text-slate-300">{label}</span>
      <div className="mt-1 flex items-center gap-2">
        <input
          type="number"
          inputMode="decimal"
          value={value}
          min={min}
          max={max}
          step={step}
          onChange={(e) => onChange(e.target.value)}
          className={`w-full rounded-lg border bg-slate-950 px-3 py-2 text-slate-100 ${error ? "border-red-600" : "border-slate-700"}`}
        />
        {suffix && <span className="text-slate-400">{suffix}</span>}
      </div>
      {error ? <span className="text-xs text-red-400">{error}</span> : help && <span className="text-xs text-slate-500">{help}</span>}
    </label>
  );
}

function Toggle({ label, help, checked, onChange }) {
  return (
    <label className="flex cursor-pointer items-start gap-3 py-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="mt-1 h-4 w-4 accent-sky-500" />
      <span>
        <span className="block text-sm text-slate-200">{label}</span>
        {help && <span className="block text-xs text-slate-500">{help}</span>}
      </span>
    </label>
  );
}

export default function SettingsPage() {
  const [balance, setBalance] = useState("");
  const [risk, setRisk] = useState("1");
  const [prefs, setPrefs] = useState(DEFAULT_PREFS);
  const [limits, setLimits] = useState(DEFAULT_LIMITS);
  const [initial, setInitial] = useState(null);
  const [status, setStatus] = useState({ kind: "", text: "" });
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState("");

  useEffect(() => {
    Promise.all([api("/my/trading-profile"), api("/my/preferences")])
      .then(([profile, p]) => {
        const b = profile.balance ? String(profile.balance) : "";
        const r = profile.risk_pct ? String(profile.risk_pct) : "1";
        const merged = { ...DEFAULT_PREFS, ...p.preferences };
        setBalance(b);
        setRisk(r);
        setPrefs(merged);
        if (p.limits) setLimits({ ...DEFAULT_LIMITS, ...p.limits });
        setInitial(JSON.stringify({ b, r, merged }));
      })
      .catch((err) => setLoadError(err.message));
  }, []);

  const errors = useMemo(() => {
    const e = {};
    const b = Number(balance);
    if (balance === "" || !(b > 0)) e.balance = "Enter your account balance in USD";
    else if (b > 10_000_000) e.balance = "That balance looks wrong";
    const r = Number(risk);
    if (!(r > 0) || r > limits.max_risk_pct) e.risk = `Between 0.1% and ${limits.max_risk_pct}% (platform limit)`;
    const dl = Number(prefs.max_daily_loss_pct);
    if (!(dl >= 0.5) || dl > limits.daily_loss_limit_pct) e.loss = `Between 0.5% and ${limits.daily_loss_limit_pct}%`;
    const dt = Number(prefs.daily_target_pct);
    if (!(dt >= 0.1) || dt > 20) e.target = "Between 0.1% and 20%";
    if (prefs.timeframe_mode === "custom") {
      const tfErr = breakdownError(prefs.timeframes);
      if (tfErr) e.timeframes = tfErr;
    }
    return e;
  }, [balance, risk, prefs, limits]);

  const dirty = initial !== null && initial !== JSON.stringify({ b: balance, r: risk, merged: prefs });
  const riskUsd = Number(balance) > 0 && Number(risk) > 0 ? (Number(balance) * Number(risk)) / 100 : null;
  const lossUsd = Number(balance) > 0 ? (Number(balance) * Number(prefs.max_daily_loss_pct)) / 100 : null;

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (ev) => {
      ev.preventDefault();
      ev.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  async function save() {
    if (Object.keys(errors).length) {
      setStatus({ kind: "error", text: "Fix the highlighted fields first." });
      return;
    }
    setSaving(true);
    setStatus({ kind: "", text: "" });
    try {
      await api("/my/trading-profile", {
        method: "PUT",
        body: JSON.stringify({ balance: Number(balance), risk_pct: Number(risk) }),
      });
      const payload = {
        ...prefs,
        daily_target_pct: Number(prefs.daily_target_pct),
        max_daily_loss_pct: Number(prefs.max_daily_loss_pct),
        timeframes: prefs.timeframe_mode === "custom" ? prefs.timeframes : null,
      };
      const p = await api("/my/preferences", { method: "PUT", body: JSON.stringify(payload) });
      const merged = { ...DEFAULT_PREFS, ...p.preferences };
      setPrefs(merged);
      localStorage.setItem("walletBalance", String(balance));
      setInitial(JSON.stringify({ b: balance, r: risk, merged }));
      setStatus({ kind: "ok", text: "Saved. The website and the Telegram bot now use these settings." });
    } catch (err) {
      setStatus({ kind: "error", text: err.message });
    } finally {
      setSaving(false);
    }
  }

  const set = (patch) => setPrefs((p) => ({ ...p, ...patch }));

  return (
    <div className="mx-auto max-w-3xl px-4 py-8 pb-28 text-slate-200">
      <h1 className="text-2xl font-semibold">Settings</h1>
      <p className="mt-1 text-sm text-slate-400">
        One set of settings for the website and the Telegram bot. Paper / practice trading only.
      </p>
      {loadError && (
        <p className="mt-4 rounded-lg border border-red-900/60 bg-red-950/30 px-3 py-2 text-sm text-red-300">
          Could not load your settings: {loadError}
        </p>
      )}

      <div className="mt-6 space-y-5">
        <Card title="Account & risk" subtitle="Used to size every lot. Lots are cut to the platform limits automatically.">
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField
              label="Account balance"
              value={balance}
              onChange={setBalance}
              min={1}
              step={100}
              suffix="USD"
              error={errors.balance}
              help="Your practice account balance"
            />
            <NumberField
              label="Risk per trade"
              value={risk}
              onChange={setRisk}
              min={0.1}
              max={limits.max_risk_pct}
              step={0.1}
              suffix="%"
              error={errors.risk}
              help={riskUsd != null ? `= $${riskUsd.toFixed(2)} lost if the stop is hit (max ${limits.max_risk_pct}%)` : `Max ${limits.max_risk_pct}%`}
            />
          </div>
        </Card>

        <Card title="Daily limits" subtitle={`The platform also stops you after ${limits.daily_loss_limit_pct}% daily loss or ${limits.max_trades_per_day} trades a day.`}>
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField
              label="Daily profit target"
              value={prefs.daily_target_pct}
              onChange={(v) => set({ daily_target_pct: v })}
              min={0.1}
              max={20}
              step={0.5}
              suffix="%"
              error={errors.target}
              help="You'll be told when you reach it"
            />
            <NumberField
              label="Max daily loss"
              value={prefs.max_daily_loss_pct}
              onChange={(v) => set({ max_daily_loss_pct: v })}
              min={0.5}
              max={limits.daily_loss_limit_pct}
              step={0.5}
              suffix="%"
              error={errors.loss}
              help={lossUsd != null ? `New trades are blocked after a $${lossUsd.toFixed(2)} loss in a day` : undefined}
            />
          </div>
        </Card>

        <Card
          title="Strategy & signals"
          subtitle="Defaults for Analyze, the best-trade scanner and Telegram. You can still change them per analysis."
        >
          <AnalysisOptions value={prefs} onChange={setPrefs} floor={limits.confidence_floor} />
          {errors.timeframes && <p className="mt-2 text-xs text-red-400">{errors.timeframes}</p>}
        </Card>

        <Card title="AI model" subtitle="Which AI model scores your analyses on the website and in Telegram.">
          <ModelPicker prefs={prefs} set={set} />
        </Card>

        <Card title="Notifications">
          <Toggle
            label="Send my website signals to Telegram"
            help="BUY, SELL and WAIT results from the website are also posted to your linked Telegram chat."
            checked={prefs.web_signals_to_telegram}
            onChange={(v) => set({ web_signals_to_telegram: v })}
          />
          <Toggle
            label="READY TO ENTER alerts"
            help="Alert me when a WAIT setup confirms and becomes enterable."
            checked={prefs.ready_alerts}
            onChange={(v) => set({ ready_alerts: v })}
          />
        </Card>

        <Card title="More predictions" subtitle="Ask the admin for extra predictions when you run out.">
          <QuotaRequests embedded />
        </Card>
      </div>

      <div className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-800 bg-slate-950/95 backdrop-blur">
        <div className="mx-auto flex max-w-3xl items-center gap-3 px-4 py-3">
          <p
            className={`flex-1 text-sm ${
              status.kind === "error" ? "text-red-300" : status.kind === "ok" ? "text-green-300" : "text-slate-400"
            }`}
          >
            {status.text || (dirty ? "You have unsaved changes." : "All changes saved.")}
          </p>
          <button
            type="button"
            onClick={save}
            disabled={saving || !dirty}
            className="rounded-lg bg-sky-600 px-5 py-2 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-40"
          >
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}
