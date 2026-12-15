import { breakdownError, strictnessLabel, useAnalysisOptions } from "../utils/analysisOptions.js";

function Segmented({ options, value, onChange }) {
  return (
    <div className="inline-flex flex-wrap rounded-lg border border-slate-700 bg-slate-900 p-0.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          onClick={() => onChange(o.value)}
          title={o.description}
          className={`rounded-md px-3 py-1.5 text-sm transition ${
            value === o.value ? "bg-sky-600 text-white shadow" : "text-slate-300 hover:text-white"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/**
 * value = { strategy, trading_style, timeframe_mode, timeframes, min_confidence }
 * compact: single-row layout for the Predict page.
 */
export default function AnalysisOptions({ value, onChange, compact = false, floor = 35 }) {
  const opts = useAnalysisOptions();
  const style = opts.styles.find((s) => s.value === value.trading_style) || opts.styles[1];
  const tfs = value.timeframes || style.ladder;
  const tfError = value.timeframe_mode === "custom" ? breakdownError(tfs) : "";
  const strict = strictnessLabel(value.min_confidence);
  const set = (patch) => onChange({ ...value, ...patch });

  return (
    <div className={compact ? "space-y-3" : "space-y-6"}>
      <div>
        <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Strategy</div>
        <Segmented options={opts.strategies} value={value.strategy} onChange={(v) => set({ strategy: v })} />
        {!compact && (
          <p className="mt-1 text-xs text-slate-500">
            {opts.strategies.find((s) => s.value === value.strategy)?.description}
          </p>
        )}
      </div>

      <div>
        <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Trading style</div>
        <div className="grid gap-2 sm:grid-cols-3">
          {opts.styles.map((s) => (
            <button
              key={s.value}
              type="button"
              onClick={() => set({ trading_style: s.value, ...(value.timeframe_mode === "custom" ? {} : { timeframes: null }) })}
              className={`rounded-lg border px-3 py-2 text-left transition ${
                value.trading_style === s.value
                  ? "border-sky-500 bg-sky-500/10"
                  : "border-slate-700 bg-slate-900 hover:border-slate-500"
              }`}
            >
              <div className="text-sm font-semibold text-slate-100">{s.label}</div>
              <div className="text-[11px] text-slate-400">Holds {s.hold}</div>
              <div className="mt-0.5 text-[11px] text-slate-500">
                {["bias", "structure", "entry", "execution"].map((k) => opts.timeframes.find((t) => t.value === s.ladder?.[k])?.label).join(" → ")}
              </div>
            </button>
          ))}
        </div>
      </div>

      <div>
        <div className="mb-1.5 flex items-center justify-between">
          <span className="text-xs font-medium uppercase tracking-wide text-slate-500">Timeframe breakdown</span>
          <Segmented
            options={[{ value: "auto", label: "Auto (style)" }, { value: "custom", label: "Custom" }]}
            value={value.timeframe_mode}
            onChange={(v) => set({ timeframe_mode: v, timeframes: v === "custom" ? { ...style.ladder, ...(value.timeframes || {}) } : null })}
          />
        </div>
        {value.timeframe_mode === "custom" ? (
          <div>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {opts.layers.map((layer, i) => (
                <label key={layer.key} className="text-xs text-slate-400" title={layer.help}>
                  <span className="mb-0.5 block">{i + 1}. {layer.label}</span>
                  <select
                    value={tfs[layer.key]}
                    onChange={(e) => set({ timeframes: { ...tfs, [layer.key]: e.target.value } })}
                    className="w-full rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5 text-sm text-slate-100"
                  >
                    {opts.timeframes.map((t) => (
                      <option key={t.value} value={t.value}>{t.label}</option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            {tfError ? (
              <p className="mt-1 text-xs text-red-400">{tfError}</p>
            ) : (
              <p className="mt-1 text-xs text-slate-500">
                Top-down: bias on {opts.timeframes.find((t) => t.value === tfs.bias)?.label}, setups on{" "}
                {opts.timeframes.find((t) => t.value === tfs.entry)?.label}, confirmation on{" "}
                {opts.timeframes.find((t) => t.value === tfs.execution)?.label}.
              </p>
            )}
          </div>
        ) : (
          <p className="text-xs text-slate-500">
            {["bias", "structure", "entry", "execution"].map((k, i) => (
              <span key={k}>
                {i > 0 && " → "}
                <span className="text-slate-300">{opts.timeframes.find((t) => t.value === style.ladder?.[k])?.label}</span>{" "}
                {k}
              </span>
            ))}
          </p>
        )}
      </div>

      <div>
        <div className="mb-1 flex items-baseline justify-between">
          <span className="text-xs font-medium uppercase tracking-wide text-slate-500">Minimum confidence</span>
          <span className={`text-sm font-semibold ${strict.color}`}>
            {Math.round(value.min_confidence)}% · {strict.level}
          </span>
        </div>
        <input
          type="range"
          aria-label="Minimum confidence percent"
          aria-valuetext={`${Math.round(value.min_confidence)}% ${strict.level}`}
          min={floor}
          max={90}
          step={1}
          value={value.min_confidence}
          onChange={(e) => set({ min_confidence: Number(e.target.value) })}
          className="w-full accent-sky-500"
        />
        <div className="flex justify-between text-[10px] text-slate-500">
          <span>More trades, riskier</span>
          <span>Fewer trades, stricter</span>
        </div>
        <p className="mt-1 text-xs text-slate-400">{strict.text} Safety rules (spread, stale data, news, daily loss, stop limits) always apply.</p>
      </div>
    </div>
  );
}
