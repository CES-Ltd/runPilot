import React, { useState } from 'react';
import { api } from '../api';

function CodeField({ spec, value, onChange, nodeType }) {
  const [instruction, setInstruction] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const v = value ?? spec.default ?? '';

  const writeWithAI = async () => {
    if (!instruction.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const resp = await api('/api/ai/generate-code', {
        method: 'POST',
        body: {
          node_type: nodeType,
          instruction,
          current_code: v || undefined,
        },
      });
      onChange(resp.code);
      setInstruction('');
    } catch (e) {
      setError(e.message || 'generation failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="code-field">
      <textarea
        rows={10}
        className="code-editor"
        spellCheck={false}
        placeholder={spec.description || ''}
        value={v}
        onChange={(e) => onChange(e.target.value)}
      />
      <div className="ai-code-row">
        <input
          placeholder="describe what the code should do…"
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && writeWithAI()}
        />
        <button className="ghost" onClick={writeWithAI} disabled={busy}>
          {busy ? '…' : '✨ Write with AI'}
        </button>
      </div>
      {error && <div className="error micro">{error}</div>}
    </div>
  );
}

function Field({ spec, value, onChange, nodeType }) {
  const v = value ?? spec.default ?? '';
  if (spec.type === 'code') {
    return (
      <CodeField
        spec={spec}
        value={value}
        onChange={onChange}
        nodeType={nodeType}
      />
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
        <div className="field" key={p.name}>
          <span className="micro">
            {p.name}
            {p.required ? ' *' : ''}
          </span>
          <Field
            spec={p}
            value={node.data.params?.[p.name]}
            nodeType={node.data.ttype}
            onChange={(v) =>
              !readOnly &&
              onParamsChange(node.id, { ...node.data.params, [p.name]: v })
            }
          />
        </div>
      ))}
    </>
  );
}
