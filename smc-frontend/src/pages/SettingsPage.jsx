import { useEffect, useState } from "react";

const KEY = "smartflow_trade_settings";

function load() {
  try {
    return JSON.parse(localStorage.getItem(KEY) || "{}");
  } catch {
    return {};
  }
}

export default function SettingsPage() {
  const [balance, setBalance] = useState(1000);
  const [risk, setRisk] = useState(0.5);
  const [dailyTarget, setDailyTarget] = useState(2);
  const [maxDailyLoss, setMaxDailyLoss] = useState(3);
  const [minConfidence, setMinConfidence] = useState(50);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    const s = load();
    if (s.balance != null) setBalance(s.balance);
    if (s.risk != null) setRisk(s.risk);
    if (s.dailyTarget != null) setDailyTarget(s.dailyTarget);
    if (s.maxDailyLoss != null) setMaxDailyLoss(s.maxDailyLoss);
    if (s.minConfidence != null) setMinConfidence(s.minConfidence);
  }, []);

  function save() {
    localStorage.setItem(
      KEY,
      JSON.stringify({ balance, risk, dailyTarget, maxDailyLoss, minConfidence }),
    );
    setSaved(true);
    setTimeout(() => setSaved(false), 1500);
  }

  return (
    <div className="mx-auto max-w-xl px-4 py-8 text-slate-200">
      <h1 className="text-2xl font-semibold">Trading settings</h1>
      <p className="mt-1 text-sm text-slate-400">
        Stored locally in your browser. Used for lot display preferences; server risk caps still apply.
      </p>
      <div className="mt-6 space-y-4">
        {[
          ["Account balance", balance, setBalance],
          ["Risk % (medium/high sizing)", risk, setRisk],
          ["Daily profit target %", dailyTarget, setDailyTarget],
          ["Max daily loss %", maxDailyLoss, setMaxDailyLoss],
          ["Min confidence (0-100)", minConfidence, setMinConfidence],
        ].map(([label, value, setter]) => (
          <label key={label} className="block text-sm">
            <span className="text-slate-400">{label}</span>
            <input
              type="number"
              value={value}
              onChange={(e) => setter(Number(e.target.value))}
              className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2"
            />
          </label>
        ))}
        <button
          type="button"
          onClick={save}
          className="rounded bg-sky-600 px-4 py-2 text-sm text-white hover:bg-sky-500"
        >
          Save
        </button>
        {saved && <span className="ml-3 text-sm text-sky-300">Saved</span>}
      </div>
    </div>
  );
}
