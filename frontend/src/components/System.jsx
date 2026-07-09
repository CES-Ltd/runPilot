import React, { useEffect, useState } from 'react';
import { api, getSession } from '../api.js';

function fmtBytes(n) {
  if (!n) return '0';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(1)} ${u[i]}`;
}

export default function System() {
  const [sys, setSys] = useState(null);
  const [providers, setProviders] = useState([]);
  const [chain, setChain] = useState([]);
  const [ollama, setOllama] = useState(null); // {provider_id, models}
  const [pick, setPick] = useState({});
  const [note, setNote] = useState('');
  const role = getSession()?.role;
  const isAdmin = role === 'admin';
  const canConfig = role === 'admin' || role === 'engineer';

  const load = async () => {
    setSys(await api('/api/system'));
    try {
      const p = await api('/api/ai/providers');
      setProviders(p.providers);
      setChain(p.chain || []);
    } catch {
      setProviders([]);
    }
  };
  useEffect(() => {
    load();
    api('/api/ai/ollama/models').then(setOllama).catch(() => setOllama(null));
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  const testProvider = async (id) => {
    setNote(`testing ${id}…`);
    try {
      const r = await api(`/api/ai/providers/${id}/test`, { method: 'POST' });
      setNote(r.ok ? `${id}: ✓ ${r.latency_ms}ms` : `${id}: ✗ ${r.error}`);
    } catch (e) {
      setNote(`${id}: ✗ ${e.detail || e.message}`);
    }
  };
  const applyModel = async (id) => {
    const model = pick[id];
    if (!model) return;
    try {
      const r = await api(`/api/ai/providers/${id}/model`, {
        method: 'POST', body: { model, make_primary: true },
      });
      setNote(`${id} → ${model} (primary; until restart)`);
      setChain(r.chain);
      load();
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };
  const backup = async () => {
    setNote('backing up…');
    const r = await api('/api/system/backup', { method: 'POST' });
    setNote(`backed up ${r.backups.length} databases`);
  };
  const exportConfig = async () => {
    const resp = await fetch('/api/system/config/export', {
      headers: { Authorization: `Bearer ${getSession().token}` },
    });
    const text = await resp.text();
    const blob = new Blob([text], { type: 'application/x-yaml' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'runpilot-config.yaml';
    a.click();
  };

  if (!sys) return <div className="page"><div className="micro">loading…</div></div>;

  return (
    <div className="page">
      <div className="row">
        <h2>System</h2>
        <span className="spacer" />
        <span className="micro">v{sys.version} · up {sys.uptime_s}s</span>
      </div>
      {note && <div className="note">{note}</div>}

      <div className="kpis">
        <div className="kpi"><span className="micro">Readings recorded</span>
          <b>{sys.readings_recorded_total ?? '—'}</b></div>
        <div className="kpi"><span className="micro">Active alarms</span>
          <b>{sys.alarms_active}</b></div>
        <div className="kpi"><span className="micro">Devices</span>
          <b>{sys.devices.filter((d) => d.state === 'connected').length}/{sys.devices.length}</b></div>
        <div className="kpi"><span className="micro">Disk free</span>
          <b>{fmtBytes(sys.disk.free)}</b></div>
      </div>

      <h4 className="micro" style={{ marginTop: 16 }}>Drivers</h4>
      <table className="grid"><tbody>
        {sys.devices.map((d) => (
          <tr key={d.id}>
            <td>{d.id}</td><td className="micro">{d.driver}</td>
            <td><span className={`dot ${d.state === 'connected' ? 'ok' : 'muted'}`} />{d.state}</td>
          </tr>
        ))}
      </tbody></table>

      <h4 className="micro" style={{ marginTop: 16 }}>Connectors</h4>
      <table className="grid"><tbody>
        {sys.connectors.length === 0 && <tr><td className="micro">none running</td></tr>}
        {sys.connectors.map((c) => (
          <tr key={c.connector_id}>
            <td>{c.connector_id}</td><td>{c.state}</td>
            <td className="micro">ring {c.ring_size ?? 0} · fails {c.failures ?? 0}</td>
          </tr>
        ))}
      </tbody></table>

      <h4 className="micro" style={{ marginTop: 16 }}>LLM providers</h4>
      <table className="grid"><tbody>
        {providers.map((p) => (
          <tr key={p.id}>
            <td>
              {p.id}
              {chain[0] === p.id && <span className="esc-badge"
                style={{ borderColor: 'var(--green)', color: 'var(--green)' }}>
                PRIMARY</span>}
            </td>
            <td className="micro">{p.api_style} · {p.model}</td>
            <td className="micro">{p.key_present === false ? '⚠ no key' :
              p.key_present ? '🔑' : ''}</td>
            <td>
              {canConfig && p.api_style === 'ollama' && ollama?.models?.length
                ? (
                  <span className="row" style={{ gap: 4 }}>
                    <select value={pick[p.id] || p.model} style={{ maxWidth: 170 }}
                      onChange={(e) =>
                        setPick({ ...pick, [p.id]: e.target.value })}>
                      {[...new Set([p.model, ...ollama.models])].map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))}
                    </select>
                    <button className="ghost" onClick={() => applyModel(p.id)}>
                      Use
                    </button>
                  </span>
                ) : null}
            </td>
            <td><button className="ghost" onClick={() => testProvider(p.id)}
              disabled={!canConfig}>Test</button></td>
          </tr>
        ))}
        {providers.length === 0 && <tr><td className="micro">AI disabled</td></tr>}
        {ollama === null && (
          <tr><td colSpan={5} className="micro">
            ollama not reachable on localhost:11434
          </td></tr>
        )}
      </tbody></table>

      {canConfig && (
        <div className="row" style={{ marginTop: 16 }}>
          <button className="ghost" onClick={exportConfig}>Export config</button>
          {isAdmin && <button className="ghost" onClick={backup}>Backup databases</button>}
        </div>
      )}
    </div>
  );
}
