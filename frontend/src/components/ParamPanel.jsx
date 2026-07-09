import React, { useEffect, useState } from 'react';
import { api } from '../api';

// Code lives in the Code Studio, not the sidebar. Here: a summary, a button
// to open the studio, and a dropdown to load a saved repository module.
function CodeField({ params, onParams, onOpenStudio, readOnly }) {
  const [modules, setModules] = useState([]);
  useEffect(() => {
    api('/api/code').then((r) => setModules(r.modules)).catch(() => {});
  }, []);
  const code = params.code || '';
  const firstLine = (code.split('\n').find((l) => l.trim()) || '').trim();
  const lines = code.split('\n').filter((l) => l.trim()).length;

  const loadModule = async (id) => {
    if (!id || readOnly) return;
    try {
      const m = await api(`/api/code/${id}`);
      onParams({ ...params, code: m.code, module: m.name });
    } catch { /* ignore */ }
  };

  return (
    <div className="code-field">
      <div className="code-summary">
        <span className="micro">
          {params.module ? `▤ ${params.module}`
            : `custom code · ${lines} line${lines === 1 ? '' : 's'}`}
        </span>
        <code className="code-preview">{firstLine || '(empty)'}</code>
      </div>
      <button className="primary" onClick={onOpenStudio}>
        ⧉ Open Code Studio
      </button>
      <div className="field" style={{ marginTop: 8 }}>
        <span className="micro">load from repository</span>
        <select value="" disabled={readOnly}
          onChange={(e) => loadModule(e.target.value)}>
          <option value="">— saved modules —</option>
          {modules.map((m) => (
            <option key={m.id} value={m.id}>{m.name}</option>
          ))}
        </select>
      </div>
      {params.module && !readOnly && (
        <button className="ghost"
          onClick={() => onParams({ ...params, module: undefined })}>
          detach from module
        </button>
      )}
    </div>
  );
}

function Field({ spec, value, onChange, nodeType, workflows }) {
  const v = value ?? spec.default ?? '';
  if (spec.type === 'workflow_ref') {
    const opts = workflows || [];
    return (
      <select value={v} onChange={(e) => onChange(e.target.value)}>
        <option value="">— select a workflow —</option>
        {opts.map((w) => (
          <option key={w.id} value={w.id}>{w.name} ({w.id})</option>
        ))}
      </select>
    );
  }
  if (spec.type === 'select') {
    return (
      <select value={v} onChange={(e) => onChange(e.target.value)}>
        {(spec.options || []).map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    );
  }
  if (spec.type === 'text') {
    return (
      <textarea
        rows={2}
        placeholder={spec.description || ''}
        value={v}
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }
  if (spec.type === 'dict') {
    return (
      <textarea
        rows={3}
        value={typeof v === 'string' ? v : JSON.stringify(v)}
        onChange={(e) => {
          try {
            onChange(JSON.parse(e.target.value));
          } catch {
            onChange(e.target.value); // keep typing; validated on deploy
          }
        }}
      />
    );
  }
  return (
    <input
      type={spec.type === 'number' ? 'number' : 'text'}
      step="any"
      value={v}
      onChange={(e) =>
        onChange(
          spec.type === 'number' && e.target.value !== ''
            ? Number(e.target.value)
            : e.target.value,
        )
      }
    />
  );
}

export default function ParamPanel({
  node,
  schemas,
  meta,
  onMetaChange,
  onParamsChange,
  onIdChange,
  onOpenStudio,
  workflows,
  readOnly,
}) {
  if (!node || node.type !== 'transform') {
    return (
      <>
        <h4 className="micro">Workflow</h4>
        <div className="field">
          <span className="micro">id</span>
          <input
            value={meta.id}
            disabled={readOnly || meta.locked}
            onChange={(e) =>
              onMetaChange({ ...meta, id: e.target.value.trim() })
            }
          />
        </div>
        <div className="field">
          <span className="micro">name</span>
          <input
            value={meta.name}
            disabled={readOnly}
            onChange={(e) => onMetaChange({ ...meta, name: e.target.value })}
          />
        </div>
        <div className="field">
          <span className="micro">error policy</span>
          <select
            value={meta.error_policy}
            disabled={readOnly}
            onChange={(e) =>
              onMetaChange({ ...meta, error_policy: e.target.value })
            }
          >
            <option value="skip_and_log">skip_and_log</option>
            <option value="stop_workflow">stop_workflow</option>
            <option value="use_last_good">use_last_good</option>
          </select>
        </div>
        <div className="micro" style={{ marginTop: 8 }}>
          select a transform node to edit its parameters
        </div>
      </>
    );
  }

  const schema = schemas.find((s) => s.type === node.data.ttype);
  return (
    <>
      <h4 className="micro">{schema?.label || node.data.ttype}</h4>
      {schema?.description && <div className="micro">{schema.description}</div>}
      <div className="field">
        <span className="micro">transform id</span>
        <input
          value={node.data.tid}
          disabled={readOnly}
          onChange={(e) => onIdChange(node.id, e.target.value.trim())}
        />
      </div>
      {(schema?.params || []).map((p) => (
        p.type === 'code' ? (
          <div className="field" key={p.name}>
            <CodeField
              params={node.data.params || {}}
              onParams={(next) => !readOnly && onParamsChange(node.id, next)}
              onOpenStudio={() => onOpenStudio?.(node)}
              readOnly={readOnly}
            />
          </div>
        ) : (
          <div className="field" key={p.name}>
            <span className="micro">
              {p.name}
              {p.required ? ' *' : ''}
            </span>
            <Field
              spec={p}
              value={node.data.params?.[p.name]}
              nodeType={node.data.ttype}
              workflows={workflows}
              onChange={(v) =>
                !readOnly &&
                onParamsChange(node.id, { ...node.data.params, [p.name]: v })
              }
            />
          </div>
        )
      ))}
    </>
  );
}
