import React, { useEffect, useState } from 'react';
import { api } from '../api.js';

export default function WorkflowList({ onOpen, readOnly }) {
  const [workflows, setWorkflows] = useState(null);
  const [drafts, setDrafts] = useState([]);
  const [error, setError] = useState(null);
  const [genOpen, setGenOpen] = useState(false);
  const [genPrompt, setGenPrompt] = useState('');
  const [genBusy, setGenBusy] = useState(false);
  const [genError, setGenError] = useState(null);

  async function generate() {
    setGenBusy(true);
    setGenError(null);
    try {
      const draft = await api('/api/ai/generate-workflow', {
        method: 'POST',
        body: { prompt: genPrompt },
      });
      onOpen(null, draft);
    } catch (e) {
      setGenError(String(e.message));
    } finally {
      setGenBusy(false);
    }
  }

  async function load() {
    try {
      const [wf, dr] = await Promise.all([
        api('/api/workflows'),
        api('/api/drafts?kind=workflow').then((r) => r.drafts).catch(() => []),
      ]);
      setWorkflows(wf);
      setDrafts(dr);
    } catch (e) {
      setError(String(e.message));
    }
  }

  function duplicate(wf) {
    onOpen(null, {
      config: { ...wf.config, id: '', name: `${wf.config.name} (copy)` },
      ui: wf.ui || {},
    });
  }

  async function resumeDraft(d) {
    try {
      const full = await api(`/api/drafts/${d.key}`);
      onOpen(null, null, { key: d.key, data: full.data });
    } catch (e) {
      setError(String(e.message));
    }
  }

  async function discardDraft(d) {
    if (!window.confirm(`Discard draft "${d.name || d.key}"?`)) return;
    await api(`/api/drafts/${d.key}`, { method: 'DELETE' });
    load();
  }

  useEffect(() => {
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, []);

  async function toggle(wf) {
    const verb = wf.config.enabled ? 'disable' : 'enable';
    await api(`/api/workflows/${wf.config.id}/${verb}`, { method: 'POST' });
    load();
  }

  async function remove(wf) {
    if (!window.confirm(`Delete workflow "${wf.config.name}"?`)) return;
    await api(`/api/workflows/${wf.config.id}`, { method: 'DELETE' });
    load();
  }

  if (error) return <div className="list-wrap toast">{error}</div>;
  if (!workflows) return <div className="list-wrap micro">loading…</div>;

  return (
    <div className="list-wrap">
      <div className="list-head">
        <h2>WORKFLOWS</h2>
        <span className="micro">{workflows.length} configured</span>
        <span style={{ flex: 1 }} />
        {!readOnly && (
          <>
            <button onClick={() => setGenOpen(!genOpen)}>
              ✨ Generate with AI
            </button>
            <button className="primary" onClick={() => onOpen(null)}>
              + New workflow
            </button>
          </>
        )}
      </div>
      {genOpen && !readOnly && (
        <div className="gen-box">
          <textarea
            rows={2}
            autoFocus
            placeholder="Describe the workflow… e.g. “smooth motor_temp, alert above 90C, and stream everything to kafka”"
            value={genPrompt}
            onChange={(e) => setGenPrompt(e.target.value)}
          />
          <div className="gen-actions">
            {genError && <span className="login-error">{genError}</span>}
            <span style={{ flex: 1 }} />
            <button
              className="primary"
              disabled={genBusy || !genPrompt.trim()}
              onClick={generate}
            >
              {genBusy ? 'Designing…' : 'Draft workflow'}
            </button>
          </div>
        </div>
      )}
      {!readOnly && drafts.length > 0 && (
        <div className="drafts-section">
          <div className="micro" style={{ marginBottom: 8 }}>
            unsaved drafts · auto-saved checkpoints
          </div>
          {drafts.map((d) => (
            <div key={d.key} className="wf-card draft">
              <span className="draft-badge">DRAFT</span>
              <div className="grow">
                <h3>{d.name || 'Untitled workflow'}</h3>
                <div className="meta">
                  last saved {new Date(d.updated_at).toLocaleString()}
                  {d.key.startsWith('wf-new-') ? ' · never deployed'
                    : ` · edits to ${d.key.replace(/^wf-/, '')}`}
                </div>
              </div>
              <button className="primary" onClick={() => resumeDraft(d)}>
                Resume
              </button>
              <button className="danger" onClick={() => discardDraft(d)}>
                Discard
              </button>
            </div>
          ))}
        </div>
      )}
      {workflows.length === 0 && drafts.length === 0 && (
        <div className="micro">
          no workflows yet — build one from device tags, transforms, and
          connectors
        </div>
      )}
      {workflows.map((wf) => {
        const s = wf.status || {};
        const cls = s.last_error
          ? 'errored'
          : wf.config.enabled
            ? 'enabled'
            : '';
        return (
          <div key={wf.config.id} className={`wf-card ${cls}`}>
            <span
              className={`dot ${s.last_error ? 'err' : s.running ? 'on' : ''}`}
            />
            <div className="grow">
              <h3>{wf.config.name}</h3>
              <div className="meta">
                {wf.config.sources.length} src · {wf.config.transforms.length}{' '}
                transforms · {wf.config.destinations.length} dst
                {s.readings_in != null &&
                  ` · in ${s.readings_in} / out ${s.readings_out ?? 0}`}
                {s.alarms_raised ? ` · alarms ${s.alarms_raised}` : ''}
                {s.last_error ? ` · ERROR: ${s.last_error}` : ''}
              </div>
            </div>
            <button className="ghost" onClick={() => onOpen(wf.config.id)}>
              {readOnly ? 'View' : 'Edit'}
            </button>
            {!readOnly && (
              <>
                <button onClick={() => duplicate(wf)}>Duplicate</button>
                <button onClick={() => toggle(wf)}>
                  {wf.config.enabled ? 'Disable' : 'Enable'}
                </button>
                <button className="danger" onClick={() => remove(wf)}>
                  Delete
                </button>
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}
