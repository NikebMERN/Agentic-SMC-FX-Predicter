import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import CurrencyCard from "../components/CurrencyCard.jsx";
import BestNow from "../components/BestNow.jsx";
import { groupPairs, TONES } from "../utils/pairGroups.js";
import { useAuth } from "../context/auth.js";

const SORT_STORAGE_KEY = "pairSort";
const FALLBACK_SORTS = {
  tradeable: "Best to trade now",
  alphabetic: "Alphabetic (A-Z)",
  majors: "Majors first",
  spread: "Tightest spread",
  volatility: "Most volatile (ATR)",
  popular: "Most analyzed (7 days)",
};

async function fetchPairs(sort) {
  const res = await fetch(`/pairs?sort=${encodeURIComponent(sort)}`);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || "Failed to load pairs");
  return body;
}

export default function HomePage() {
  const [data, setData] = useState({ pairs: [], details: [] });
  const [sort, setSort] = useState(() => localStorage.getItem(SORT_STORAGE_KEY) || "tradeable");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const navigate = useNavigate();
  const { isAuthenticated } = useAuth();

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const load = () =>
      fetchPairs(sort)
        .then((body) => {
          if (!cancelled) {
            setData(body);
            setError("");
          }
        })
        .catch((err) => !cancelled && setError(err.message))
        .finally(() => !cancelled && setLoading(false));
    load();
    // Tradeability changes with sessions and spreads: refresh every minute.
    const timer = sort === "tradeable" || sort === "spread" ? setInterval(load, 60_000) : null;
    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
    };
  }, [sort]);

  function changeSort(value) {
    setSort(value);
    localStorage.setItem(SORT_STORAGE_KEY, value);
  }

  const detailBySymbol = useMemo(
    () => Object.fromEntries((data.details || []).map((d) => [d.symbol, d])),
    [data.details],
  );
  const pairs = data.pairs || [];
  const filtered = pairs.filter((p) => p.toLowerCase().includes(search.toLowerCase()));
  const sortMethods = data.sort_methods || FALLBACK_SORTS;

  const groups = groupPairs(filtered, sort, detailBySymbol);

  function handlePairClick(symbol) {
    if (!isAuthenticated) {
      navigate("/login", { state: { from: `/predict/${symbol}` } });
      return;
    }
    navigate(`/predict/${symbol}`);
  }

  const card = (pair) => (
    <CurrencyCard
      key={pair}
      symbol={pair}
      detail={detailBySymbol[pair]}
      metric={sort}
      onClick={() => handlePairClick(pair)}
    />
  );

  return (
    <div className="relative min-h-[calc(100vh-57px)] bg-gradient-to-b from-slate-950 via-slate-900 to-slate-950 px-4 py-8">
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_top,_rgba(14,165,233,0.12),_transparent_55%)]" />
      <div className="relative mx-auto max-w-6xl">
        <div className="mb-8 text-center">
          <h1 className="mb-2 text-3xl font-bold text-white md:text-4xl">Currency predictions</h1>
          <p className="text-slate-400">
            SMC + ICT confluence engine · interval {data.interval || "—"} · {pairs.length} pairs
            {!isAuthenticated && " · register or sign in to analyze"}
          </p>
          {data.market_closed && (
            <p className="mt-2 text-sm text-amber-300">Market is closed (weekend). Scores resume Sunday 17:00 New York.</p>
          )}
          {!data.market_closed && data.open_sessions?.length > 0 && (
            <p className="mt-1 text-xs text-slate-500">
              Open sessions: {data.open_sessions.map((s) => s.replace("_", " ")).join(", ")}
              {(sort === "tradeable" || sort === "spread") && !data.spreads_live && " · live spreads unavailable"}
            </p>
          )}
        </div>

        {isAuthenticated && !data.market_closed && <BestNow />}

        <div className="mx-auto mb-8 flex max-w-2xl flex-col gap-3 sm:flex-row">
          <input
            type="search"
            placeholder="Search currency pairs…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full flex-1 rounded-full border border-slate-700 bg-slate-900/80 px-4 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
          <select
            value={sort}
            onChange={(e) => changeSort(e.target.value)}
            aria-label="Sort pairs"
            className="rounded-full border border-slate-700 bg-slate-900/80 px-4 py-2.5 text-sm text-white focus:border-sky-500 focus:outline-none"
          >
            {Object.entries(sortMethods).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
        </div>

        {loading && pairs.length === 0 && <p className="text-center text-slate-400">Loading pairs…</p>}
        {error && <p className="text-center text-red-400">{error}</p>}

        {!error && pairs.length > 0 && filtered.length === 0 && (
          <p className="text-center text-slate-400">No pair matches “{search}”.</p>
        )}

        {!error && groups.length > 0 && (
          <div className="space-y-5">
            {groups.map((g) => {
              const tone = TONES[g.tone] || TONES.slate;
              return (
                <section key={g.key} className={`rounded-2xl border ${tone.ring} ${tone.bg} p-4`}>
                  <header className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-slate-800/80 pb-2">
                    {g.letter ? (
                      <h2 className={`text-2xl font-bold ${tone.head}`}>{g.title}</h2>
                    ) : (
                      <h2 className={`flex items-center gap-2 text-base font-semibold ${tone.head}`}>
                        <span className={`inline-block h-2.5 w-2.5 rounded-full ${tone.dot}`} />
                        {g.title}
                      </h2>
                    )}
                    <span className="text-xs text-slate-500">{g.hint}</span>
                    <span className="ml-auto rounded-full bg-slate-800 px-2 py-0.5 text-xs text-slate-300">
                      {g.pairs.length} {g.pairs.length === 1 ? "pair" : "pairs"}
                    </span>
                  </header>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
                    {g.pairs.map(card)}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
