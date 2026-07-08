// Graph <-> WorkflowConfig serialization.
//
// Engine semantics the canvas must respect:
// - all sources merge into one implicit "__source__" pool
// - transforms with empty `inputs` read from that pool (so they are drawn
//   connected to EVERY source node)
// - only leaf-transform output is routed, to EVERY destination
// validateWiring() reports edges that would misrepresent this; fixWiring()
// adds them.

const SRC = 'src:';
const T = 't:';
const DST = 'dst:';

export function nodeId(kind, key) {
  return { source: SRC, transform: T, destination: DST }[kind] + key;
}

function autoLayout(nodes, edges) {
  // column per topo depth, row per index within column
  const depth = {};
  nodes.forEach((n) => {
    if (n.type === 'source') depth[n.id] = 0;
  });
  let changed = true;
  let guard = 0;
  while (changed && guard++ < 100) {
    changed = false;
    edges.forEach((e) => {
      const d = (depth[e.source] ?? 0) + 1;
      if ((depth[e.target] ?? 0) < d) {
        depth[e.target] = d;
        changed = true;
      }
    });
  }
  const maxDepth = Math.max(0, ...Object.values(depth));
  const rows = {};
  nodes.forEach((n) => {
    let d = depth[n.id] ?? 1;
    if (n.type === 'destination') d = maxDepth + 1;
    rows[d] = (rows[d] ?? 0) + 1;
    if (!n.position) n.position = { x: d * 260 + 40, y: rows[d] * 110 - 60 };
  });
}

export function configToGraph(config, ui = {}) {
  const nodes = [];
  const edges = [];
  const pos = (id) => (ui[id] ? { ...ui[id] } : undefined);

  (config.sources || []).forEach((s) => {
    nodes.push({
      id: nodeId('source', s),
      type: 'source',
      position: pos(nodeId('source', s)),
      data: { source: s },
    });
  });

  const transforms = config.transforms || [];
  const isInput = new Set(transforms.flatMap((t) => t.inputs || []));
  transforms.forEach((t) => {
    nodes.push({
      id: nodeId('transform', t.id),
      type: 'transform',
      position: pos(nodeId('transform', t.id)),
      data: { tid: t.id, ttype: t.type, params: { ...(t.params || {}) } },
    });
    if ((t.inputs || []).length) {
      t.inputs.forEach((i) =>
        edges.push(edge(nodeId('transform', i), nodeId('transform', t.id))),
      );
    } else {
      (config.sources || []).forEach((s) =>
        edges.push(edge(nodeId('source', s), nodeId('transform', t.id))),
      );
    }
  });

  const leaves = transforms.filter((t) => !isInput.has(t.id));
  (config.destinations || []).forEach((d) => {
    nodes.push({
      id: nodeId('destination', d),
      type: 'destination',
      position: pos(nodeId('destination', d)),
      data: { connector: d },
    });
    leaves.forEach((t) =>
      edges.push(edge(nodeId('transform', t.id), nodeId('destination', d))),
    );
  });

  autoLayout(nodes, edges);
  return { nodes, edges };
}

function edge(source, target) {
  return { id: `${source}->${target}`, source, target };
}

export function graphToConfig(nodes, edges, meta) {
  const sources = nodes
    .filter((n) => n.type === 'source')
    .map((n) => n.data.source);
  const tNodes = nodes.filter((n) => n.type === 'transform');
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));

  const transforms = tNodes.map((n) => ({
    id: n.data.tid,
    type: n.data.ttype,
    params: n.data.params || {},
    inputs: edges
      .filter((e) => e.target === n.id && byId[e.source]?.type === 'transform')
      .map((e) => byId[e.source].data.tid),
  }));

  const destinations = nodes
    .filter((n) => n.type === 'destination')
    .map((n) => n.data.connector);

  const ui = Object.fromEntries(
    nodes.map((n) => [n.id, { x: Math.round(n.position.x), y: Math.round(n.position.y) }]),
  );

  return {
    config: {
      id: meta.id,
      name: meta.name,
      enabled: meta.enabled ?? true,
      sources,
      transforms,
      destinations,
      error_policy: meta.error_policy || 'skip_and_log',
    },
    ui,
  };
}

// Missing edges that would make the canvas lie about engine semantics.
export function validateWiring(nodes, edges) {
  const missing = [];
  const has = new Set(edges.map((e) => `${e.source}->${e.target}`));
  const sources = nodes.filter((n) => n.type === 'source');
  const tNodes = nodes.filter((n) => n.type === 'transform');
  const dests = nodes.filter((n) => n.type === 'destination');

  const roots = tNodes.filter(
    (n) =>
      !edges.some(
        (e) => e.target === n.id && e.source.startsWith(T),
      ),
  );
  roots.forEach((r) =>
    sources.forEach((s) => {
      if (!has.has(`${s.id}->${r.id}`)) missing.push(edge(s.id, r.id));
    }),
  );

  const leaves = tNodes.filter(
    (n) => !edges.some((e) => e.source === n.id && e.target.startsWith(T)),
  );
  dests.forEach((d) =>
    leaves.forEach((l) => {
      if (!has.has(`${l.id}->${d.id}`)) missing.push(edge(l.id, d.id));
    }),
  );
  return missing;
}

export function isValidConnection(sourceNode, targetNode) {
  if (!sourceNode || !targetNode) return false;
  if (sourceNode.type === 'source') return targetNode.type === 'transform';
  if (sourceNode.type === 'transform')
    return targetNode.type === 'transform' || targetNode.type === 'destination';
  return false;
}
