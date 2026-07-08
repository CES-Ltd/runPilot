import React from 'react';

function Item({ kindClass, label, payload, disabled, title }) {
  return (
    <div
      className={`pal-item ${disabled ? 'off' : ''}`}
      title={title}
      draggable={!disabled}
      onDragStart={(e) => {
        e.dataTransfer.setData('application/runpilot-node', JSON.stringify(payload));
        e.dataTransfer.effectAllowed = 'move';
      }}
    >
      <span className={`k ${kindClass}`} />
      {label}
    </div>
  );
}

export default function Palette({ palette, transforms }) {
  return (
    <div className="palette">
      <h4 className="micro">Sources · device tags</h4>
      {(palette?.devices || []).flatMap((d) =>
        d.tags.map((t) => (
          <Item
            key={`${d.id}.${t.name}`}
            kindClass="src"
            label={`${d.id}.${t.name}`}
            title={`${d.driver} · ${t.data_type}${t.unit ? ` · ${t.unit}` : ''} · ${d.state}`}
            payload={{ kind: 'source', source: `${d.id}.${t.name}` }}
          />
        )),
      )}
      <h4 className="micro">Transforms</h4>
      {(transforms || []).map((t) => (
        <Item
          key={t.type}
          kindClass="tr"
          label={t.label || t.type}
          title={t.description}
          payload={{ kind: 'transform', ttype: t.type }}
        />
      ))}
      <h4 className="micro">Destinations · connectors</h4>
      {(palette?.connectors || []).map((c) => (
        <Item
          key={c.id}
          kindClass="dst"
          label={c.id}
          title={`${c.type}${c.enabled ? '' : ' (disabled)'}`}
          payload={{ kind: 'destination', connector: c.id }}
        />
      ))}
      {(palette?.devices || []).flatMap((d) =>
        d.tags
          .filter((t) => t.writable)
          .map((t) => (
            <Item
              key={`plc:${d.id}.${t.name}`}
              kindClass="dst"
              label={`plc → ${d.id}.${t.name}`}
              title="writes workflow output to this PLC tag (gated by
security.plc_write_from_workflows + WriteGuard)"
              payload={{
                kind: 'destination',
                connector: `plc:${d.id}.${t.name}`,
              }}
            />
          )),
      )}
    </div>
  );
}
