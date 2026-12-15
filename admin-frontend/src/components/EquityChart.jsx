/** Dependency-free SVG area chart for an equity curve: points = [{cum_r, time, symbol, r}]. */
import { useState } from "react";

export default function EquityChart({ points, height = 220 }) {
  const [hover, setHover] = useState(null);
  if (!points?.length) return <p className="py-10 text-center text-sm text-[#8b949e]">No verified trades in this period.</p>;
  const W = 800;
  const H = height;
  const pad = { l: 44, r: 10, t: 10, b: 22 };
  const ys = points.map((p) => p.cum_r);
  const lo = Math.min(0, ...ys);
  const hi = Math.max(0, ...ys);
  const span = hi - lo || 1;
  const x = (i) => pad.l + (i / Math.max(1, points.length - 1)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - (v - lo) / span) * (H - pad.t - pad.b);
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.cum_r).toFixed(1)}`).join(" ");
  const area = `${line} L${x(points.length - 1).toFixed(1)},${y(0).toFixed(1)} L${x(0).toFixed(1)},${y(0).toFixed(1)} Z`;
  const up = ys[ys.length - 1] >= 0;
  const color = up ? "#3fb950" : "#f85149";
  const ticks = [lo, lo + span / 2, hi];
  const h = hover != null ? points[hover] : null;
  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          const px = ((e.clientX - r.left) / r.width) * W;
          const i = Math.round(((px - pad.l) / (W - pad.l - pad.r)) * (points.length - 1));
          setHover(Math.max(0, Math.min(points.length - 1, i)));
        }}
      >
        <defs>
          <linearGradient id="eqfill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.35" />
            <stop offset="100%" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} stroke="#21262d" />
            <text x={pad.l - 6} y={y(t) + 4} textAnchor="end" fontSize="11" fill="#8b949e">{t.toFixed(1)}R</text>
          </g>
        ))}
        <line x1={pad.l} x2={W - pad.r} y1={y(0)} y2={y(0)} stroke="#484f58" />
        <path d={area} fill="url(#eqfill)" />
        <path d={line} fill="none" stroke={color} strokeWidth="2" />
        {h && (
          <>
            <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={H - pad.b} stroke="#484f58" strokeDasharray="3 3" />
            <circle cx={x(hover)} cy={y(h.cum_r)} r="4" fill={color} />
          </>
        )}
        <text x={pad.l} y={H - 4} fontSize="11" fill="#8b949e">{new Date(points[0].time).toLocaleDateString()}</text>
        <text x={W - pad.r} y={H - 4} textAnchor="end" fontSize="11" fill="#8b949e">
          {new Date(points[points.length - 1].time).toLocaleDateString()}
        </text>
      </svg>
      {h && (
        <div className="pointer-events-none absolute right-2 top-2 rounded border border-[#30363d] bg-[#0d1117] px-2 py-1 text-xs">
          #{hover + 1} {h.symbol} {h.r > 0 ? "+" : ""}{h.r}R · total {h.cum_r}R
        </div>
      )}
    </div>
  );
}
