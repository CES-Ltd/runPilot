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
  const [modelLists, setModelLists] = useState({}); // id -> [models]
  const [form, setForm] = useState({
    id: '', api_style: 'anthropic', base_url: '', api_key: '',
    model: '', api_version: '', open: false, saved_id: null,
  });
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
  const applyModel = async (id, modelOverride) => {
    const model = modelOverride || pick[id];
    if (!model) return;
    try {
      const r = await api(`/api/ai/providers/${id}/model`, {
        method: 'POST', body: { model, make_primary: true },
      });
      setNote(`${id} → ${model} (default${r.persisted ? '' : '; until restart'})`);
      setChain(r.chain);
      load();
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };
  const fetchModels = async (id) => {
    setNote(`fetching models from ${id}…`);
    try {
      const r = await api(`/api/ai/providers/${id}/models`);
      if (!r.models?.length) {
        setNote(r.note || `${id}: no models listed — type one manually`);
        return;
      }
      setModelLists((m) => ({ ...m, [id]: r.models }));
      setNote(`${id}: ${r.models.length} models`);
    } catch (e) {
      setNote(`${id}: ✗ ${e.detail || e.message}`);
    }
  };
  const deleteProvider = async (id) => {
    if (!window.confirm(`Remove LLM provider ${id}?`)) return;
    try {
      await api(`/api/ai/providers/${id}`, { method: 'DELETE' });
      setNote(`${id} removed`);
      load();
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };
  const saveProvider = async () => {
    try {
      const r = await api('/api/ai/providers', {
        method: 'POST',
        body: {
          id: form.id, api_style: form.api_style,
          base_url: form.base_url || undefined,
          api_key: form.api_key || undefined,
          model: form.model || undefined,
          api_version: form.api_version || undefined,
        },
      });
      setNote(`saved ${r.id} — pick its default model`);
      setForm((f) => ({ ...f, saved_id: r.id, api_key: '' }));
      await load();
      await fetchModels(r.id);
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
              {(() => {
                const models = p.api_style === 'ollama'
                  ? (modelLists[p.id] || ollama?.models)
                  : modelLists[p.id];
                if (!canConfig) return null;
                if (models?.length) {
                  return (
                    <span className="row" style={{ gap: 4 }}>
                      <select value={pick[p.id] || p.model}
                        style={{ maxWidth: 170 }}
                        onChange={(e) =>
                          setPick({ ...pick, [p.id]: e.target.value })}>
                        {[...new Set([p.model, ...models])].map((m) => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      </select>
                      <button className="ghost"
                        onClick={() => applyModel(p.id, pick[p.id] || p.model)}>
                        Use
                      </button>
                    </span>
                  );
                }
                return (
                  <button className="ghost" onClick={() => fetchModels(p.id)}>
                    Models…
                  </button>
                );
              })()}
            </td>
            <td className="row" style={{ gap: 4 }}>
              <button className="ghost" onClick={() => testProvider(p.id)}
                disabled={!canConfig}>Test</button>
              {canConfig && p.stored && (
                <button className="ghost danger"
                  onClick={() => deleteProvider(p.id)}>×</button>
              )}
            </td>
          </tr>
        ))}
        {providers.length === 0 && <tr><td className="micro">AI disabled</td></tr>}
        {ollama === null && (
          <tr><td colSpan={5} className="micro">
            ollama not reachable on localhost:11434
          </td></tr>
        )}
      </tbody></table>

      {canConfig && !form.open && (
        <button className="ghost" style={{ marginTop: 8 }}
          onClick={() => setForm({ ...form, open: true })}>
          + Add LLM provider
        </button>
      )}
      {canConfig && form.open && (
        <div className="panel" style={{ marginTop: 10, maxWidth: 640 }}>
          <h4 className="micro">Add online LLM provider</h4>
          <div className="grid2">
            <label className="field"><span className="micro">id</span>
              <input placeholder="e.g. minimax" value={form.id}
                onChange={(e) => setForm({
                  ...form, id: e.target.value.toLowerCase().trim(),
                })} /></label>
            <label className="field"><span className="micro">type</span>
              <select value={form.api_style}
                onChange={(e) => setForm({ ...form, api_style: e.target.value })}>
                <option value="anthropic">anthropic-compatible</option>
                <option value="openai">openai-compatible</option>
                <option value="azure">azure deployment</option>
                <option value="ollama">ollama</option>
              </select></label>
            <label className="field"><span className="micro">base URL</span>
              <input value={form.base_url}
                placeholder={{
                  anthropic: 'https://api.minimax.io/anthropic (blank = Anthropic)',
                  openai: 'https://api.groq.com/openai/v1 (blank = OpenAI)',
                  azure: 'https://my-res.openai.azure.com',
                  ollama: 'http://localhost:11434',
                }[form.api_style]}
                onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
            </label>
            <label className="field"><span className="micro">API key</span>
              <input type="password" value={form.api_key}
                placeholder="stored locally, never exported"
                onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
            </label>
            {form.api_style === 'azure' && (
              <label className="field"><span className="micro">api version</span>
                <input value={form.api_version} placeholder="2024-08-01-preview"
                  onChange={(e) =>
                    setForm({ ...form, api_version: e.target.value })} /></label>
            )}
            <label className="field">
              <span className="micro">model (or pick after save)</span>
              <input value={form.model} placeholder="e.g. MiniMax-M2"
                onChange={(e) => setForm({ ...form, model: e.target.value })} />
            </label>
          </div>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="primary" disabled={!form.id}
              onClick={saveProvider}>Save provider</button>
            {form.saved_id && (
              <button className="ghost"
                onClick={() => applyModel(form.saved_id,
                  pick[form.saved_id] || form.model)}>
                Set as default model
              </button>
            )}
            <span className="spacer" />
            <button className="ghost"
              onClick={() => setForm({ ...form, open: false })}>Close</button>
          </div>
          <div className="micro" style={{ marginTop: 6 }}>
            After save, use the Models… button on the provider row to pick
            the default model from the vendor's list.
          </div>
        </div>
      )}

      {canConfig && (
        <div className="row" style={{ marginTop: 16 }}>
          <button className="ghost" onClick={exportConfig}>Export config</button>
          {isAdmin && <button className="ghost" onClick={backup}>Backup databases</button>}
        </div>
      )}
    </div>
  );
}
