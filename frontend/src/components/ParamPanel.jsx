import React from 'react';

function Field({ spec, value, onChange }) {
  const v = value ?? spec.default ?? '';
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
