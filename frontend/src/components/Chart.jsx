import React from 'react';

/* Lightweight themed SVG chart for the AI copilot to render inline in chat.
   spec = { type:'line'|'bar', title, unit, x:[labels], series:[{name,data}] }.
   No chart dependency — the whole app must run air-gapped on an edge box. */

const COLORS = ['#ffb000', '#58a6ff', '#37d67a', '#ff5d45', '#b07cff'];
const W = 560;
const H = 240;
const PAD = { l: 44, r: 14, t: 10, b: 34 };

function niceBounds(values) {
  const nums = values.filter((v) => typeof v === 'number' && isFinite(v));
  if (!nums.length) return [0, 1];
  let lo = Math.min(...nums);
  let hi = Math.max(...nums);
  if (lo === hi) { lo -= 1; hi += 1; }
  const pad = (hi - lo) * 0.08;
  return [lo - pad, hi + pad];
}

export default function Chart({ spec }) {
  if (!spec || !Array.isArray(spec.series) || !spec.series.length) return null;
  const x = spec.x || spec.series[0].data.map((_, i) => i + 1);
  const n = Math.max(...spec.series.map((s) => (s.data || []).length), 1);
  const all = spec.series.flatMap((s) => s.data || []);
  const [lo, hi] = niceBounds(spec.type === 'bar' ? [0, ...all] : all);
  const iw = W - PAD.l - PAD.r;
  const ih = H - PAD.t - PAD.b;
  const yFor = (v) => PAD.t + ih - ((v - lo) / (hi - lo)) * ih;
  const xFor = (i) => PAD.l + (n <= 1 ? iw / 2 : (i / (n - 1)) * iw);
  const ticks = [lo, lo + (hi - lo) / 2, hi];
  const fmt = (v) => (Math.abs(v) >= 100 ? v.toFixed(0)
    : Math.abs(v) >= 1 ? v.toFixed(1) : v.toFixed(2));
  // thin x labels so they don't collide
  const step = Math.ceil(n / 8);

  return (
    <div className="chart">
      {spec.title && <div className="chart-title">{spec.title}</div>}
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMidYMid meet"
        role="img" aria-label={spec.title || 'chart'}>
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={PAD.l} y1={yFor(t)} x2={W - PAD.r} y2={yFor(t)}
              stroke="#2a2f2b" strokeWidth="1" />
            <text x={PAD.l - 6} y={yFor(t) + 3} textAnchor="end"
              fill="#7c857d" fontSize="10" fontFamily="monospace">{fmt(t)}</text>
          </g>
        ))}
        {x.map((lab, i) => (i % step === 0 ? (
          <text key={i} x={xFor(i)} y={H - PAD.b + 16} textAnchor="middle"
            fill="#7c857d" fontSize="9" fontFamily="monospace">{String(lab)}</text>
        ) : null))}

        {spec.type === 'bar'
          ? spec.series.map((s, si) => (s.data || []).map((v, i) => {
            const bw = Math.max(3, (iw / n) * 0.7 / spec.series.length);
            const bx = xFor(i) - (iw / n) * 0.35
              + si * bw + (n <= 1 ? -bw / 2 : 0);
            return (
              <rect key={`${si}-${i}`} x={bx} y={yFor(v)} width={bw}
                height={Math.max(0, yFor(lo) - yFor(v))}
                fill={COLORS[si % COLORS.length]} opacity="0.85" />
            );
          }))
          : spec.series.map((s, si) => (
            <polyline key={si} fill="none" stroke={COLORS[si % COLORS.length]}
              strokeWidth="2" strokeLinejoin="round"
              points={(s.data || []).map((v, i) => `${xFor(i)},${yFor(v)}`).join(' ')} />
          ))}
      </svg>
      <div className="chart-legend">
        {spec.series.map((s, si) => (
          <span key={si} className="chart-key">
            <i style={{ background: COLORS[si % COLORS.length] }} />
            {s.name || `series ${si + 1}`}
          </span>
        ))}
        {spec.unit && <span className="micro">{spec.unit}</span>}
      </div>
    </div>
  );
}
