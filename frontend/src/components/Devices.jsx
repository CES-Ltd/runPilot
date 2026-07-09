import React, { useEffect, useState } from 'react';
import { api } from '../api.js';

function stateColor(s) {
  if (s === 'connected') return 'ok';
  if (s === 'disabled' || s === 'not_running') return 'muted';
  return 'warn';
}

function DeviceForm({ schemas, device, onClose, onSaved }) {
  const isNew = !device;
  const [cfg, setCfg] = useState(
    device || {
      id: '', name: '', driver: 'modbus_tcp', host: '', enabled: true,
      extra: {}, poll_groups: [{ name: 'default', interval_ms: 1000, tags: [] }],
    },
  );
  const [err, setErr] = useState('');
  const [testResult, setTestResult] = useState(null);
  const [csv, setCsv] = useState('');
  const [busy, setBusy] = useState(false);
  const schema = schemas[cfg.driver] || { fields: [], address_hint: '' };

  const setField = (name, value) => {
    if (name.startsWith('extra.')) {
      const k = name.slice(6);
      setCfg({ ...cfg, extra: { ...cfg.extra, [k]: value } });
    } else {
      setCfg({ ...cfg, [name]: value });
    }
  };
  const fieldVal = (name) =>
    name.startsWith('extra.') ? cfg.extra?.[name.slice(6)] ?? '' : cfg[name] ?? '';

  const tags = cfg.poll_groups?.[0]?.tags || [];
  const setTags = (next) => {
    const pg = [...(cfg.poll_groups || [{ name: 'default', interval_ms: 1000, tags: [] }])];
    pg[0] = { ...pg[0], tags: next };
    setCfg({ ...cfg, poll_groups: pg });
  };

  const save = async () => {
    setErr('');
    setBusy(true);
    try {
      const r = await api(`/api/devices/${cfg.id}`, {
        method: 'PUT',
        body: { config: cfg },
      });
      onSaved(r.config, r.applied);
    } catch (e) {
      setErr(e.detail ? JSON.stringify(e.detail) : e.message);
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setTestResult({ pending: true });
    try {
      await api(`/api/devices/${cfg.id}`, { method: 'PUT', body: { config: cfg } });
      const r = await api(`/api/devices/${cfg.id}/test`, { method: 'POST' });
      setTestResult(r);
    } catch (e) {
      setTestResult({ ok: false, error: e.message });
    }
  };

  const importCsv = async () => {
    try {
      const r = await api(`/api/devices/${cfg.id}/tags/csv`, {
        method: 'POST',
        body: { csv, poll_group: cfg.poll_groups?.[0]?.name || 'default' },
      });
      setCfg(r.config);
      setCsv('');
    } catch (e) {
      setErr(e.detail ? JSON.stringify(e.detail) : e.message);
    }
  };

  const suggestTags = async () => {
    setBusy(true);
    setErr('');
    try {
      const raw = tags.map((t) => t.address).join('\n') || csv;
      const r = await api('/api/ai/suggest-tags', {
        method: 'POST',
        body: { tags: raw, context: cfg.name },
      });
      const byAddr = Object.fromEntries((r.tags || []).map((t) => [t.address, t]));
      setTags(
        tags.map((t) =>
          byAddr[t.address]
            ? { ...t, name: byAddr[t.address].name || t.name,
                unit: byAddr[t.address].unit || t.unit }
            : t,
        ),
      );
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="panel device-form">
      <div className="row">
        <h3>{isNew ? 'New device' : cfg.id}</h3>
        <span className="spacer" />
        <button className="ghost" onClick={onClose}>Close</button>
      </div>
      <div className="grid2">
        <label className="field"><span className="micro">id</span>
          <input value={cfg.id} disabled={!isNew}
            onChange={(e) => setField('id', e.target.value.trim())} /></label>
        <label className="field"><span className="micro">name</span>
          <input value={cfg.name} onChange={(e) => setField('name', e.target.value)} /></label>
        <label className="field"><span className="micro">driver</span>
          <select value={cfg.driver} onChange={(e) => setField('driver', e.target.value)}>
            {Object.entries(schemas).map(([k, v]) => (
              <option key={k} value={k}>{v.label || k}</option>
            ))}
          </select></label>
        <label className="field"><span className="micro">enabled</span>
          <select value={String(cfg.enabled)}
            onChange={(e) => setField('enabled', e.target.value === 'true')}>
            <option value="true">true</option><option value="false">false</option>
          </select></label>
        {schema.fields.map((f) => (
          <label className="field" key={f.name}>
            <span className="micro">{f.name}{f.required ? ' *' : ''}</span>
            {f.type === 'select' ? (
              <select value={fieldVal(f.name)}
                onChange={(e) => setField(f.name, e.target.value)}>
                {(f.options || []).map((o) => <option key={o} value={o}>{o}</option>)}
              </select>
            ) : (
              <input type={f.type === 'number' ? 'number' : 'text'} step="any"
                placeholder={f.description || ''} value={fieldVal(f.name)}
                onChange={(e) => setField(f.name,
                  f.type === 'number' && e.target.value !== ''
                    ? Number(e.target.value) : e.target.value)} />
            )}
          </label>
        ))}
      </div>

      <div className="row" style={{ marginTop: 12 }}>
        <h4 className="micro">tags — address format: {schema.address_hint}</h4>
        <span className="spacer" />
        <button className="ghost" onClick={suggestTags} disabled={busy}>
          ✨ AI clean names
        </button>
        <button className="ghost" onClick={() => setTags([
          ...tags, { name: '', address: '', data_type: 'float32', unit: '' }])}>
          + tag
        </button>
      </div>
      <table className="tags"><tbody>
        {tags.map((t, i) => (
          <tr key={i}>
            {['name', 'address', 'data_type', 'unit'].map((k) => (
              <td key={k}><input placeholder={k} value={t[k] ?? ''}
                onChange={(e) => {
                  const next = [...tags];
                  next[i] = { ...t, [k]: e.target.value };
                  setTags(next);
                }} /></td>
            ))}
            <td><label className="micro"><input type="checkbox" checked={!!t.writable}
              onChange={(e) => {
                const next = [...tags];
                next[i] = { ...t, writable: e.target.checked };
                setTags(next);
              }} /> w</label></td>
            <td><button className="ghost" onClick={() =>
              setTags(tags.filter((_, j) => j !== i))}>×</button></td>
          </tr>
        ))}
      </tbody></table>

      <details className="csv">
        <summary className="micro">bulk import CSV (name,address,data_type,scale_factor,unit,writable)</summary>
        <textarea rows={4} value={csv} onChange={(e) => setCsv(e.target.value)}
          placeholder="name,address,unit&#10;motor_temp,40001,C" />
        <button className="ghost" onClick={importCsv} disabled={!csv.trim()}>Import</button>
      </details>

      {err && <div className="error">{err}</div>}
      <div className="row" style={{ marginTop: 12 }}>
        <button className="ghost" onClick={test} disabled={!cfg.id}>Test connection</button>
        {testResult?.pending && <span className="micro">testing…</span>}
        {testResult && !testResult.pending && (
          <span className={`micro ${testResult.ok ? 'ok' : 'warn'}`}>
            {testResult.ok ? '✓ reachable' : `✗ ${testResult.error || 'unreachable'}`}
          </span>
        )}
        <span className="spacer" />
        <button className="primary" onClick={save} disabled={busy || !cfg.id}>
          Save &amp; apply
        </button>
      </div>
    </div>
  );
}

export default function Devices({ readOnly }) {
  const [devices, setDevices] = useState([]);
  const [schemas, setSchemas] = useState({});
  const [editing, setEditing] = useState(null); // config | 'new' | null
  const [note, setNote] = useState('');

  const load = async () => {
    const [d, s] = await Promise.all([
      api('/api/devices'),
      api('/api/devices/schemas'),
    ]);
    setDevices(d.devices);
    setSchemas(s.drivers);
  };
  useEffect(() => { load(); }, []);

  const del = async (id) => {
    if (!window.confirm(`Delete device ${id}?`)) return;
    await api(`/api/devices/${id}`, { method: 'DELETE' });
    load();
  };

  if (editing) {
    return (
      <div className="page">
        <DeviceForm
          schemas={schemas}
          device={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(_cfg, applied) => {
            setNote(applied ? 'Saved and applied live.' : 'Saved (restart to apply).');
            setEditing(null);
            load();
          }}
        />
      </div>
    );
  }

  return (
    <div className="page">
      <div className="row">
        <h2>Devices</h2>
        <span className="spacer" />
        {!readOnly && (
          <button className="primary" onClick={() => setEditing('new')}>
            + New device
          </button>
        )}
      </div>
      {note && <div className="note">{note}</div>}
      <div className="cards">
        {devices.map((d) => (
          <div className="card" key={d.config.id}>
            <div className="row">
              <span className={`dot ${stateColor(d.state)}`} />
              <b>{d.config.name}</b>
              <span className="spacer" />
              <span className="micro">{d.config.driver}</span>
            </div>
            <div className="micro">
              {d.config.id} · {d.state} ·{' '}
              {(d.config.poll_groups || []).reduce(
                (n, g) => n + (g.tags?.length || 0), 0)} tags
            </div>
            {!readOnly && (
              <div className="row" style={{ marginTop: 6 }}>
                <button className="ghost" onClick={() => setEditing(d.config)}>Edit</button>
                <button className="ghost danger" onClick={() => del(d.config.id)}>Delete</button>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
