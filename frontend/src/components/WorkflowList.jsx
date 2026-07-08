import React, { useEffect, useState } from 'react';
import { api } from '../api.js';

export default function WorkflowList({ onOpen, readOnly }) {
  const [workflows, setWorkflows] = useState(null);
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
      setWorkflows(await api('/api/workflows'));
    } catch (e) {
      setError(String(e.message));
    }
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
      {workflows.length === 0 && (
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
