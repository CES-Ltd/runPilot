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

// Keep the canvas readable: never dump code into the node. Code nodes show a
// terse summary; other nodes show their params, truncated.
function transformSub(data) {
  const p = data.params || {};
  if (data.ttype === 'python_code') {
    if (p.module) return `▤ ${p.module}`;
    const lines = String(p.code || '').split('\n').filter((l) => l.trim()).length;
    return `▤ custom code · ${lines} line${lines === 1 ? '' : 's'}`;
  }
  let sub = Object.entries(p)
    .filter(([k]) => k !== 'code')
    .map(([k, v]) => {
      const s = typeof v === 'string' ? v : JSON.stringify(v);
      return `${k}=${s.length > 24 ? `${s.slice(0, 21)}…` : s}`;
    })
    .join(' ');
  if (sub.length > 64) sub = `${sub.slice(0, 61)}…`;
  return sub;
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
      sub={transformSub(data)}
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
