import React from 'react';
import { Handle, Position } from '@xyflow/react';

function Frame({ kind, title, sub, selected, inPort, outPort }) {
  return (
    <div className={`node ${kind} ${selected ? 'selected' : ''}`}>
      {inPort && <Handle type="target" position={Position.Left} />}
      <div className="head">{kind}</div>
      <div className="body">
        <div>{title}</div>
        {sub && <div className="sub">{sub}</div>}
      </div>
      {outPort && <Handle type="source" position={Position.Right} />}
    </div>
  );
}

export const nodeTypes = {
  source: ({ data, selected }) => (
    <Frame
      kind="source"
      title={data.source}
      selected={selected}
      outPort
    />
  ),
  transform: ({ data, selected }) => (
    <Frame
      kind="transform"
      title={data.ttype}
      sub={Object.entries(data.params || {})
        .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
        .join(' ')}
      selected={selected}
      inPort
      outPort
    />
  ),
  destination: ({ data, selected }) => (
    <Frame
      kind="destination"
      title={data.connector}
      selected={selected}
      inPort
    />
  ),
};
