import React, {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  Controls,
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  useReactFlow,
} from '@xyflow/react';
import { api } from '../api.js';
import {
  configToGraph,
  graphToConfig,
  validateWiring,
  isValidConnection,
  nodeId,
} from '../serialize.js';
import { nodeTypes } from './nodes.jsx';
import Palette from './Palette.jsx';
import ParamPanel from './ParamPanel.jsx';
import StatusBar from './StatusBar.jsx';

// heavy (CodeMirror) — only load when the studio opens
const CodeStudio = lazy(() => import('./CodeStudio.jsx'));

let counter = 0;
const fresh = (prefix) => `${prefix}_${++counter}`;

const slug = (s) =>
  (s || '').toLowerCase().trim().replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '').slice(0, 48) || 'workflow';

// A readable label for a draft/workflow when the user hasn't named it.
function autoName(nodes, meta) {
  if (meta.name?.trim()) return meta.name.trim();
  const src = nodes.find((n) => n.type === 'source');
  const base = src ? src.data.source.split('.').slice(1).join('.') : null;
  const tCount = nodes.filter((n) => n.type === 'transform').length;
  return base ? `${base}${tCount ? ` +${tCount}` : ''}` : 'Untitled workflow';
}

function EditorInner({ workflowId, draft, resume, readOnly, onBack }) {
  const [nodes, setNodes] = useState([]);
  const [edges, setEdges] = useState([]);
  const [meta, setMeta] = useState({
    id: workflowId || '',
    name: '',
    enabled: true,
    error_policy: 'skip_and_log',
    locked: Boolean(workflowId),
  });
  const [palette, setPalette] = useState(null);
  const [schemas, setSchemas] = useState([]);
  const [workflows, setWorkflows] = useState([]);
  const [selected, setSelected] = useState(null);
  const [studioNode, setStudioNode] = useState(null);
  const [menu, setMenu] = useState(null); // {node, x, y} right-click menu
  const [toast, setToast] = useState(null);
  const [savedAt, setSavedAt] = useState(null);
  const { screenToFlowPosition } = useReactFlow();
  const wrapper = useRef(null);
  // stable auto-save key for this editing session
  const draftKey = useRef(
    resume?.key || (workflowId ? `wf-${workflowId}` : `wf-new-${Date.now()}`),
  );
  const loaded = useRef(false); // don't auto-save until initial load settles

  useEffect(() => {
    (async () => {
      const [pal, tf, wfs] = await Promise.all([
        api('/api/palette'),
        api('/api/workflows/transforms'),
        api('/api/workflows').catch(() => []),
      ]);
      setPalette(pal);
      setSchemas(tf.transforms);
      // sub-workflows selectable in run_workflow nodes (exclude self)
      setWorkflows((wfs || [])
        .map((w) => ({ id: w.config.id, name: w.config.name }))
        .filter((w) => w.id !== workflowId));
      if (resume?.data) {
        // resume an auto-saved checkpoint — exact canvas state; guard old/
        // malformed drafts (React Flow needs a position on every node)
        const d = resume.data;
        setNodes((d.nodes || []).map((n) => ({
          ...n, position: n.position || { x: 0, y: 0 },
        })));
        setEdges(d.edges || []);
        if (d.meta) setMeta(d.meta);
        showToast('Resumed from your last saved draft.', true);
      } else if (workflowId) {
        const wf = await api(`/api/workflows/${workflowId}`);
        const graph = configToGraph(wf.config, wf.ui);
        setNodes(graph.nodes);
        setEdges(graph.edges);
        setMeta({
          id: wf.config.id,
          name: wf.config.name,
          enabled: wf.config.enabled,
          error_policy: wf.config.error_policy,
          locked: true,
        });
      } else if (draft?.config) {
        // AI-generated draft — review on the canvas, nothing saved yet
        const graph = configToGraph(draft.config, draft.ui || {});
        setNodes(graph.nodes);
        setEdges(graph.edges);
        setMeta({
          id: draft.config.id,
          name: draft.config.name,
          enabled: draft.config.enabled ?? true,
          error_policy: draft.config.error_policy || 'skip_and_log',
          locked: false,
        });
      }
      loaded.current = true;
    })().catch((e) => showToast(String(e.message)));
  }, [workflowId]);

  // Auto-save the canvas as a draft (debounced) so accidental closes keep a
  // checkpoint. Stores the exact node/edge/meta state — no validation.
  useEffect(() => {
    if (readOnly || !loaded.current || nodes.length === 0) return undefined;
    const t = setTimeout(async () => {
      try {
        const r = await api(`/api/drafts/${draftKey.current}`, {
          method: 'PUT',
          body: { kind: 'workflow', name: autoName(nodes, meta),
                  data: { nodes, edges, meta } },
        });
        setSavedAt(r.updated_at);
      } catch { /* transient — will retry on next change */ }
    }, 1500);
    return () => clearTimeout(t);
  }, [nodes, edges, meta, readOnly]);

  function showToast(msg, ok = false) {
    setToast({ msg, ok });
    setTimeout(() => setToast(null), ok ? 2500 : 7000);
  }

  const onNodesChange = useCallback(
    (changes) => setNodes((ns) => applyNodeChanges(changes, ns)),
    [],
  );
  const onEdgesChange = useCallback(
    (changes) => setEdges((es) => applyEdgeChanges(changes, es)),
    [],
  );

  const onConnect = useCallback(
    (conn) =>
      setEdges((es) => {
        const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
        if (!isValidConnection(byId[conn.source], byId[conn.target])) return es;
        return addEdge(conn, es);
      }),
    [nodes],
  );

  const onDrop = useCallback(
    (event) => {
      event.preventDefault();
      if (readOnly) return;
      const raw = event.dataTransfer.getData('application/runpilot-node');
      if (!raw) return;
      const payload = JSON.parse(raw);
      const position = screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      setNodes((ns) => {
        if (payload.kind === 'source') {
          const id = nodeId('source', payload.source);
          if (ns.some((n) => n.id === id)) return ns;
          return [...ns, { id, type: 'source', position, data: { source: payload.source } }];
        }
        if (payload.kind === 'destination') {
          const id = nodeId('destination', payload.connector);
          if (ns.some((n) => n.id === id)) return ns;
          return [...ns, { id, type: 'destination', position, data: { connector: payload.connector } }];
        }
        if (payload.kind === 'transform') {
          const tid = fresh(payload.ttype);
          // seed params from the transform's schema defaults (e.g. the
          // python_code stub) so the node starts from a usable template
          const schema = schemas.find((s) => s.type === payload.ttype);
          const params = {};
          for (const p of schema?.params || []) {
            if (p.default !== undefined) params[p.name] = p.default;
          }
          return [...ns, {
            id: nodeId('transform', tid),
            type: 'transform',
            position,
            data: { tid, ttype: payload.ttype, params },
          }];
        }
        return ns;
      });
    },
    [readOnly, screenToFlowPosition, schemas],
  );

  function updateParams(id, params) {
    setNodes((ns) =>
      ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, params } } : n)),
    );
  }

  function updateTransformId(id, tid) {
    if (!tid) return;
    setNodes((ns) =>
      ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, tid } } : n)),
    );
  }

  function useStudioCode(code, moduleName) {
    setNodes((ns) =>
      ns.map((n) => (n.id === studioNode.id
        ? { ...n, data: { ...n.data,
            params: { ...n.data.params, code, module: moduleName || undefined } } }
        : n)),
    );
    setStudioNode(null);
    showToast('Code updated on the node.', true);
  }

  async function deploy() {
    // auto-fill id/name from the graph if the user left them blank
    const name = meta.name?.trim() || autoName(nodes, meta);
    const id = meta.id?.trim() || slug(name);
    const m = { ...meta, id, name };
    const missing = validateWiring(nodes, edges);
    if (missing.length) {
      showToast(
        `${missing.length} implicit edge(s) missing — the engine feeds all ` +
          'sources to root transforms and all leaves to destinations. ' +
          'Click "Fix wiring" to draw them.',
      );
      return;
    }
    const { config, ui } = graphToConfig(nodes, edges, m);
    try {
      await api(`/api/workflows/${config.id}`, {
        method: 'PUT',
        body: { config, ui },
      });
      // deployed cleanly — drop the auto-save draft
      await api(`/api/drafts/${draftKey.current}`, { method: 'DELETE' })
        .catch(() => {});
      setMeta({ ...m, locked: true });
      showToast('Deployed.', true);
    } catch (e) {
      showToast(String(e.message));
    }
  }

  function fixWiring() {
    setEdges((es) => [...es, ...validateWiring(nodes, es)]);
  }

  // ── canvas right-click context menu ──
  function deleteNode(id) {
    setNodes((ns) => ns.filter((n) => n.id !== id));
    setEdges((es) => es.filter((e) => e.source !== id && e.target !== id));
    if (selected === id) setSelected(null);
    if (studioNode?.id === id) setStudioNode(null);
  }

  function disconnectNode(id) {
    setEdges((es) => es.filter((e) => e.source !== id && e.target !== id));
  }

  function duplicateNode(node) {
    const tid = fresh(node.data.ttype);
    setNodes((ns) => [...ns, {
      ...node,
      id: nodeId('transform', tid),
      position: { x: node.position.x + 48, y: node.position.y + 48 },
      selected: false,
      data: { ...node.data, tid, params: { ...node.data.params } },
    }]);
    showToast('Node duplicated.', true);
  }

  function editNode(node) {
    setSelected(node.id);
    if (node.type === 'transform' && node.data.ttype === 'python_code') {
      setStudioNode(node);
    }
  }

  function menuItems(node) {
    const hasEdges = edges.some((e) => e.source === node.id || e.target === node.id);
    const items = [];
    if (node.type === 'transform') {
      items.push({
        label: node.data.ttype === 'python_code'
          ? '⧉ Open Code Studio' : '✎ Edit parameters',
        onClick: () => editNode(node),
      });
      items.push({ label: '⧉ Duplicate', onClick: () => duplicateNode(node) });
    }
    if (node.type === 'source') {
      items.push({
        label: '⧉ Copy tag id',
        onClick: () => navigator.clipboard?.writeText(node.data.source),
      });
    }
    if (node.type !== 'transform') {
      items.push({ label: '✎ Select', onClick: () => setSelected(node.id) });
    }
    if (hasEdges) {
      items.push({ label: '✂ Disconnect edges', onClick: () => disconnectNode(node.id) });
    }
    items.push({ label: '🗑 Delete', danger: true, onClick: () => deleteNode(node.id) });
    return items;
  }

  function menuTitle(node) {
    if (node.type === 'source') return node.data.source;
    if (node.type === 'destination') return node.data.connector;
    return node.data.tid;
  }

  const onNodeContextMenu = useCallback((event, node) => {
    if (readOnly) return;
    event.preventDefault();
    setSelected(node.id);
    setMenu({ node, x: event.clientX, y: event.clientY });
  }, [readOnly]);

  const selectedNode = nodes.find((n) => n.id === selected) || null;

  return (
    <div className="editor">
      <Palette palette={palette} transforms={schemas} />
      <div className="canvas" ref={wrapper}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          onDrop={onDrop}
          onDragOver={(e) => {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
          }}
          onSelectionChange={({ nodes: sel }) => setSelected(sel[0]?.id ?? null)}
          onNodeContextMenu={onNodeContextMenu}
          onPaneClick={() => setMenu(null)}
          onPaneContextMenu={(e) => { e.preventDefault(); setMenu(null); }}
          onMoveStart={() => setMenu(null)}
          nodesDraggable={!readOnly}
          nodesConnectable={!readOnly}
          elementsSelectable
          deleteKeyCode={readOnly ? null : ['Backspace', 'Delete']}
          fitView
          proOptions={{ hideAttribution: false }}
        >
          <Background gap={18} size={1} color="#20241f" />
          <Controls showInteractive={false} />
        </ReactFlow>
        {menu && !readOnly && (
          <>
            <div className="ctx-backdrop"
              onClick={() => setMenu(null)}
              onContextMenu={(e) => { e.preventDefault(); setMenu(null); }} />
            <div className="ctx-menu"
              style={{
                left: Math.min(menu.x, window.innerWidth - 220),
                top: Math.min(menu.y, window.innerHeight - 220),
              }}>
              <div className="ctx-head">
                <span className={`k ${menu.node.type === 'source' ? 'src'
                  : menu.node.type === 'destination' ? 'dst' : 'tr'}`} />
                {menu.node.type} · {menuTitle(menu.node)}
              </div>
              {menuItems(menu.node).map((it) => (
                <button key={it.label}
                  className={`ctx-item ${it.danger ? 'danger' : ''}`}
                  onClick={() => { it.onClick(); setMenu(null); }}>
                  {it.label}
                </button>
              ))}
            </div>
          </>
        )}
        <StatusBar
          workflowId={meta.locked ? meta.id : null}
          sourceTags={nodes
            .filter((n) => n.type === 'source')
            .map((n) => n.data.source.split('.').slice(1).join('.'))}
          onDeploy={readOnly ? null : deploy}
          onFixWiring={readOnly ? null : fixWiring}
          savedAt={savedAt}
        />
        {toast && <div className={`toast ${toast.ok ? 'ok' : ''}`}>{toast.msg}</div>}
      </div>
      <div className="sidepanel">
        <ParamPanel
          node={selectedNode}
          schemas={schemas}
          meta={meta}
          onMetaChange={setMeta}
          onParamsChange={updateParams}
          onIdChange={updateTransformId}
          onOpenStudio={setStudioNode}
          workflows={workflows}
          readOnly={readOnly}
        />
      </div>
      {studioNode && (
        <Suspense fallback={<div className="studio-backdrop">
          <div className="micro" style={{ margin: 'auto' }}>loading editor…</div>
        </div>}>
          <CodeStudio
            node={studioNode}
            onUseInWorkflow={useStudioCode}
            onClose={() => setStudioNode(null)}
          />
        </Suspense>
      )}
    </div>
  );
}

export default function Editor(props) {
  return (
    <ReactFlowProvider>
      <EditorInner {...props} />
    </ReactFlowProvider>
  );
}
