import React, { useEffect, useState } from 'react';
import { api } from '../api.js';

// live = { [ "device.tag" ]: {value, unit, ts} } shared map from Dashboard

export function ValueTile({ tile, live }) {
  const r = live[tile.tag];
  const stale = r && Date.now() - r.ts > 10000;
  return (
    <div className="tile-body value-tile" style={{ opacity: stale ? 0.4 : 1 }}>
      <b>{r ? Number(r.value).toLocaleString(undefined, { maximumFractionDigits: 2 }) : '—'}</b>
      <span className="micro">{r?.unit || tile.params?.unit || ''}</span>
    </div>
  );
}

export function GaugeTile({ tile, live }) {
  const r = live[tile.tag];
  const lo = tile.params?.lo ?? 0;
  const hi = tile.params?.hi ?? 100;
  const warn = tile.params?.warn ?? hi * 0.8;
  const v = r ? Number(r.value) : null;
  const frac = v == null ? 0 : Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
  // arc from 135° to 405° (270° sweep)
  const angle = 135 + frac * 270;
  const large = angle - 135 > 180 ? 1 : 0;
  const rad = (a) => [50 + 40 * Math.cos((a * Math.PI) / 180), 55 + 40 * Math.sin((a * Math.PI) / 180)];
  const [sx, sy] = rad(135);
  const [ex, ey] = rad(angle);
  const color = v == null ? 'var(--muted)' : v >= warn ? 'var(--accent)' : '#3ecf8e';
  return (
    <div className="tile-body gauge-tile">
      <svg viewBox="0 0 100 100">
        <path d={`M ${sx} ${sy} A 40 40 0 1 1 ${rad(405)[0]} ${rad(405)[1]}`}
          fill="none" strokeLinecap="round"
          style={{ stroke: 'var(--line)', strokeWidth: 8 }} />
        {v != null && frac > 0.01 && (
          <path d={`M ${sx} ${sy} A 40 40 0 ${large} 1 ${ex} ${ey}`}
            fill="none" strokeLinecap="round"
            style={{ stroke: color, strokeWidth: 8 }} />
        )}
        <text x="50" y="58" textAnchor="middle" className="gauge-val">
          {v == null ? '—' : v.toFixed(1)}
        </text>
        <text x="50" y="72" textAnchor="middle" className="gauge-unit">
          {r?.unit || ''}
        </text>
      </svg>
    </div>
  );
}

export function SparklineTile({ tile }) {
  const [points, setPoints] = useState([]);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      const tag = tile.tag.split('.').pop();
      const end = new Date();
      const start = new Date(end - (tile.params?.window_m ?? 60) * 60000);
      try {
        const rows = await api(
          `/api/sensors/${encodeURIComponent(tag)}/history?start=${encodeURIComponent(start.toISOString())}&end=${encodeURIComponent(end.toISOString())}`,
        );
        if (alive) setPoints(rows.map((r) => r.value));
      } catch {
        /* tile stays empty */
      }
    };
    load();
    const t = setInterval(load, 30000);
    return () => { alive = false; clearInterval(t); };
  }, [tile.tag, tile.params?.window_m]);

  if (!points.length) {
    return <div className="tile-body micro">no history</div>;
  }
  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = max - min || 1;
  const step = 100 / Math.max(points.length - 1, 1);
  const path = points
    .map((v, i) => `${(i * step).toFixed(2)},${(38 - ((v - min) / span) * 34).toFixed(2)}`)
    .join(' ');
  return (
    <div className="tile-body spark-tile">
      <svg viewBox="0 0 100 40" preserveAspectRatio="none">
        <polyline points={path} fill="none"
          style={{ stroke: 'var(--accent)', strokeWidth: 1.2 }} />
      </svg>
      <div className="micro spark-range">
        {min.toFixed(1)} – {max.toFixed(1)} · last {points[points.length - 1]?.toFixed(1)}
      </div>
    </div>
  );
}

export function AlarmListTile({ tile }) {
  const [alarms, setAlarms] = useState([]);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const rows = await api('/api/alarms?state=active');
        if (alive) setAlarms(rows.slice(0, tile.params?.limit ?? 6));
      } catch {
        /* keep last */
      }
    };
    load();
    const t = setInterval(load, 5000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  return (
    <div className="tile-body alarm-tile">
      {alarms.length === 0 && <div className="micro ok">no active alarms</div>}
      {alarms.map((a) => (
        <div key={a.id} className={`alarm-row sev-${a.severity}`}>
          <span className="micro sev">{a.severity}</span>
          <span className="micro">{a.tag_id}</span>
          <span className="micro msg">{a.message}</span>
        </div>
      ))}
    </div>
  );
}

export function KpiCardTile({ tile }) {
  const [kpi, setKpi] = useState(null);
  const [absent, setAbsent] = useState(false);
  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const q = new URLSearchParams();
        if (tile.asset_id) q.set('asset_id', tile.asset_id);
        if (tile.kpi) q.set('kpi', tile.kpi);
        const resp = await api(`/api/kpi/latest?${q}`);
        if (alive) {
          setKpi(resp.values?.[0] ?? null);
          setAbsent(false);
        }
      } catch (e) {
        if (alive) setAbsent(true);
      }
    };
    load();
    const t = setInterval(load, 15000);
    return () => { alive = false; clearInterval(t); };
  }, [tile.asset_id, tile.kpi]);
  const pct = tile.kpi?.startsWith('oee');
  return (
    <div className="tile-body value-tile">
      <b>
        {kpi == null
          ? '—'
          : pct
            ? `${(kpi.value * 100).toFixed(1)}%`
            : Number(kpi.value).toLocaleString(undefined, { maximumFractionDigits: 1 })}
      </b>
      <span className="micro">
        {absent ? 'KPI service not running' : `${tile.kpi || 'kpi'} · ${tile.asset_id || 'plant'}`}
      </span>
    </div>
  );
}

export const TILE_COMPONENTS = {
  value: ValueTile,
  gauge: GaugeTile,
  sparkline: SparklineTile,
  alarm_list: AlarmListTile,
  kpi_card: KpiCardTile,
};

export const TILE_TYPES = Object.keys(TILE_COMPONENTS);
