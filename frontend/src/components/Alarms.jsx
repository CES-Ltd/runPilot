import React, { useEffect, useState } from 'react';
import { api } from '../api.js';
import Markdown from './Markdown.jsx';

const STATES = ['active', 'acknowledged', 'cleared', ''];
const SEVERITIES = ['', 'critical', 'high', 'medium', 'low', 'info'];
const CATEGORIES = ['', 'process', 'anomaly', 'energy', 'health',
  'equipment', 'safety', 'quality'];

export default function Alarms({ readOnly }) {
  const [alarms, setAlarms] = useState([]);
  const [filter, setFilter] = useState({
    state: 'active', severity: '', category: '', include_shelved: false,
  });
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    const q = new URLSearchParams();
    if (filter.state) q.set('state', filter.state);
    if (filter.severity) q.set('severity', filter.severity);
    if (filter.category) q.set('category', filter.category);
    if (filter.include_shelved) q.set('include_shelved', 'true');
    try {
      setAlarms(await api(`/api/alarms?${q}`));
    } catch { /* keep last */ }
  };
  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [filter]);

  const ack = async (id) => {
    await api(`/api/alarms/${id}/acknowledge`, { method: 'POST' });
    load();
  };
  const shelve = async (id, minutes) => {
    await api(`/api/alarms/${id}/shelve`, { method: 'POST', body: { minutes } });
    load();
  };
  const handover = async () => {
    setBusy(true);
    try {
      setReport(await api('/api/reports/shift-handover'));
    } catch (e) {
      setReport({ markdown: `error: ${e.detail || e.message}` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page page-wide">
      <div className="row">
        <h2>Alarms</h2>
        <span className="spacer" />
        <button className="ghost" onClick={handover} disabled={busy}>
          {busy ? '…' : '📋 Shift handover'}
        </button>
      </div>

      <div className="row" style={{ marginTop: 8 }}>
        {[['state', STATES], ['severity', SEVERITIES],
          ['category', CATEGORIES]].map(([key, opts]) => (
          <select key={key} value={filter[key]} style={{ maxWidth: 160 }}
            onChange={(e) => setFilter({ ...filter, [key]: e.target.value })}>
            {opts.map((o) => (
              <option key={o} value={o}>{o || `any ${key}`}</option>
            ))}
          </select>
        ))}
        <label className="micro">
          <input type="checkbox" checked={filter.include_shelved}
            onChange={(e) =>
              setFilter({ ...filter, include_shelved: e.target.checked })} />
          {' '}show shelved
        </label>
      </div>

      <table className="grid" style={{ marginTop: 10 }}>
        <thead><tr>
          <th>Sev</th><th>Tag</th><th>Category</th><th>Message</th>
          <th>Raised</th><th>State</th><th />
        </tr></thead>
        <tbody>
          {alarms.map((a) => (
            <tr key={a.id} style={{ opacity: a.shelved ? 0.45 : 1 }}>
              <td className={`sev-${a.severity}`}>
                <span className="micro sev">{a.severity}</span>
                {a.escalated && <span className="esc-badge">ESC</span>}
              </td>
              <td className="micro">{a.tag_id}</td>
              <td className="micro">{a.category}</td>
              <td className="micro msg">{a.message}</td>
              <td className="micro">{a.created_at?.slice(5, 19)}</td>
              <td className="micro">{a.state}{a.shelved ? ' (shelved)' : ''}</td>
              <td>
                {!readOnly && a.state === 'active' && (
                  <span className="row" style={{ gap: 4 }}>
                    <button className="ghost" onClick={() => ack(a.id)}>Ack</button>
                    <button className="ghost" onClick={() => shelve(a.id, 60)}>
                      Shelve 1h
                    </button>
                  </span>
                )}
              </td>
            </tr>
          ))}
          {alarms.length === 0 && (
            <tr><td colSpan={7} className="micro ok">no alarms match</td></tr>
          )}
        </tbody>
      </table>

      {report && (
        <div className="modal-backdrop" onClick={() => setReport(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div className="row">
              <h3>Shift handover</h3>
              <span className="spacer" />
              <button className="ghost" onClick={() =>
                navigator.clipboard.writeText(report.markdown)}>Copy</button>
              <button className="ghost" onClick={() => setReport(null)}>×</button>
            </div>
            <Markdown className="report">{report.markdown}</Markdown>
          </div>
        </div>
      )}
    </div>
  );
}
