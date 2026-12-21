const SETTING_LABELS = {
  supported_pairs: "Supported currency pairs",
  min_final_confidence: "Minimum blended confidence",
  broadcast_signals: "Broadcast signals to Telegram",
  predictions_enabled: "Predictions enabled",
  disabled_pairs: "Disabled pairs",
  sl_max_pct: "Max stop-loss distance",
  tp_max_pct: "Max take-profit distance",
  sl_min_pips: "Minimum stop-loss distance (pips)",
  ml_mode: "Model used for predictions",
  ml_blend_rule_weight: "Weight of the rules in confidence",
  ml_blend_ml_weight: "Weight of the model in confidence",
  ml_downgrade_no_trade_below: "Model says no trade below",
  ml_downgrade_wait_below: "Model says wait below",
  ml_confidence_cap: "Highest confidence allowed",
  promotion_gate_json: "Quality check for new models",
  walk_forward_train_days: "Training window (days)",
  walk_forward_test_days: "Test window (days)",
  walk_forward_step_days: "Step between windows (days)",
  ml_min_training_records: "Approved records needed to train",
  ml_min_training_markets: "Markets needed to train",
  ml_min_training_styles: "Trading styles needed to train",
  ml_min_group_records: "Records needed per pair",
  training_mode: "Training mode",
  training_retrain_every: "Retrain after new approved records",
  training_max_days: "Retrain after days",
  training_collector_enabled: "Collect training data",
  training_collector_pairs: "Pairs used to collect training data",
  drift_paused_pairs_json: "Pairs paused after poor results",
  disabled_pair_sessions_json: "Disabled pair sessions",
};

// Bookkeeping the server keeps for itself; what matters of it is shown in ML operations.
const INTERNAL_SETTINGS = new Set([
  "training_last_check", "training_scheduler_started", "training_last_trained_records",
  "training_records_rescored", "training_collector_last_run", "training_collector_next_pair", "pairs_catalog_version",
  "drift_retrain_queue_json",
  // Leftover switch: automatic and manual retrains promote through the quality check either way.
  "model_promotion_enabled",
]);

export function visibleSettings(overrides) {
  return Object.entries(overrides || {}).filter(([key]) => !INTERNAL_SETTINGS.has(key));
}

const PAIR_LIST_KEYS = new Set(["supported_pairs", "disabled_pairs", "training_collector_pairs"]);
const PERCENT_KEYS = new Set([
  "min_final_confidence", "ml_blend_rule_weight", "ml_blend_ml_weight",
  "ml_downgrade_no_trade_below", "ml_downgrade_wait_below", "ml_confidence_cap",
]);
const ISO_DATE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

function parseJson(value) {
  if (typeof value !== "string" || !/^\s*[[{]/.test(value)) return value;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

/** Any stored value as plain text: no braces, quotes or raw timestamps. */
export function readableValue(raw) {
  const value = parseJson(raw);
  if (value === null || value === undefined || value === "") return "none";
  if (value === true || value === "true") return "Yes";
  if (value === false || value === "false") return "No";
  if (Array.isArray(value)) {
    if (!value.length) return "none";
    const nested = value.some((v) => v !== null && typeof v === "object");
    return value.map(readableValue).join(nested ? "; " : ", ");
  }
  if (typeof value === "object") {
    const parts = Object.entries(value).map(([k, v]) => {
      const text = readableValue(v);
      return `${formatSettingKey(k)}: ${v !== null && typeof v === "object" && !Array.isArray(v) ? `(${text})` : text}`;
    });
    return parts.length ? parts.join(", ") : "none";
  }
  if (typeof value === "number") return String(Number.isInteger(value) ? value : Number(value.toPrecision(6)));
  if (typeof value === "string" && ISO_DATE.test(value)) {
    // Server times are UTC and mostly stored without a zone.
    const date = new Date(/(Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`);
    if (!Number.isNaN(date.getTime())) return date.toLocaleString();
  }
  return String(value);
}

export function parsePairList(value) {
  if (Array.isArray(value)) return value.map((s) => String(s).trim()).filter(Boolean);
  if (!value) return [];
  return String(value)
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}

export function isPairListKey(key) {
  return PAIR_LIST_KEYS.has(key);
}

export function formatSettingKey(key) {
  if (SETTING_LABELS[key]) return SETTING_LABELS[key];
  const text = String(key).replace(/_json$/, "").replace(/_/g, " ").replace(/\|/g, " · ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function formatSettingValue(key, value) {
  if (isPairListKey(key)) {
    const pairs = parsePairList(value);
    return pairs.length ? `${pairs.length} pairs` : "None";
  }
  if (PERCENT_KEYS.has(key)) {
    const n = Number(value);
    return Number.isFinite(n) ? `${(n * 100).toFixed(0)}%` : String(value);
  }
  if (key === "sl_max_pct" || key === "tp_max_pct") {
    const n = Number(value);
    return Number.isFinite(n) ? `${n}%` : String(value);
  }
  if (key === "ml_mode") return value === "active" ? "Champion model" : readableValue(value);
  if (key === "training_mode") return value === "manual" ? "Manual" : "Automatic";
  return readableValue(value);
}

export function formatServerConfig(cfg) {
  if (!cfg) return [];
  return [
    { label: "Candle interval", value: cfg.interval || "—" },
    { label: "Data provider (configured)", value: cfg.data_provider || "auto" },
    { label: "Active provider", value: cfg.active_provider || "none" },
    { label: "OANDA environment", value: cfg.oanda_env || "—" },
    { label: "OANDA API key", value: cfg.oanda_key_set ? "Set" : "Not set" },
    { label: "Alpha Vantage key", value: cfg.alpha_vantage_key_set ? "Set" : "Not set" },
    { label: "Telegram bot token", value: cfg.telegram_bot_token_set ? "Set" : "Not set" },
    { label: "Fetch cooldown", value: `${cfg.fetch_cooldown_minutes ?? "—"} min` },
    { label: "CORS origins", value: cfg.cors_origins || "—" },
    { label: "Data directory", value: cfg.data_dir || "—" },
    { label: "Model directory", value: cfg.model_dir || "—" },
  ];
}

export function formatOutcomeScore(score) {
  if (score === 10) return "Win +10";
  if (score === -5) return "Loss -5";
  if (score === 0) return "Neutral 0";
  return "—";
}

export function formatReviewStatus(status) {
  const map = {
    pending: "Pending evaluation",
    awaiting_feedback: "Awaiting user feedback",
    evaluated: "Evaluated — needs action",
    retrain_done: "Retrain completed",
    dismissed: "Dismissed",
    verification_failed: "Verification failed",
  };
  return map[status] || status || "—";
}

export function formatFeedbackLabel(feedback) {
  const map = {
    ENTERED: "Entered trade",
    SUCCESSFUL: "Successful",
    FAILED: "Failed",
    DID_NOT_TAKE: "Did not take",
    UNCLEAR: "Unclear",
  };
  return map[feedback] || feedback || "—";
}

export function formatMarketDirection(dir) {
  const map = { UP: "Up", DOWN: "Down", SIDEWAYS: "Sideways" };
  return map[dir] || dir || "—";
}

export function formatAuditDetail(raw) {
  if (!raw) return "";
  let data = raw;
  if (typeof raw === "string") {
    try {
      data = JSON.parse(raw);
    } catch {
      return raw;
    }
  }
  if (typeof data !== "object") return String(data);

  const parts = [];
  if (data.role) parts.push(`role set to ${data.role}`);
  if (data.signals_remaining != null) parts.push(`quota → ${data.signals_remaining}`);
  if (data.banned != null) parts.push(data.banned ? "banned" : "unbanned");
  if (data.admin_status) parts.push(`status → ${data.admin_status}`);
  if (data.symbol) parts.push(`symbol ${data.symbol}`);
  if (data.promote != null) parts.push(data.promote ? "promoted" : "not promoted");
  if (data.pnl != null) parts.push(`PnL ${data.pnl}`);
  if (data.count != null) parts.push(`${data.count} records`);
  if (parts.length) return parts.join(" · ");
  if (Array.isArray(data)) return readableValue(data);
  return Object.entries(data)
    .filter(([, v]) => v !== null)
    .map(([k, v]) => `${formatSettingKey(k)}: ${k in SETTING_LABELS ? formatSettingValue(k, v) : readableValue(v)}`)
    .join(" · ");
}

export function formatTimestamp(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return String(iso).slice(0, 19);
  }
}

/** Human-readable email for admin user tables (Telegram accounts use placeholders). */
export function formatUserEmail(user) {
  if (!user) return "—";
  if (user.email_display) return user.email_display;
  const email = user.email || "";
  if (!email) return "—";
  if (email.endsWith("@telegram.local")) {
    const chat = email.startsWith("tg_") ? email.slice(3).split("@")[0] : null;
    return chat ? `Telegram · chat ${chat}` : `Telegram · ${user.username || "linked"}`;
  }
  return email;
}

export function isTelegramEmail(user) {
  const email = user?.email || "";
  return email.endsWith("@telegram.local") || user?.email_kind === "telegram";
}
