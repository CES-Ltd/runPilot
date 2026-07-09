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

function EditorInner({ workflowId, draft, readOnly, onBack }) {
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
  const [selected, setSelected] = useState(null);
  const [studioNode, setStudioNode] = useState(null);
  const [toast, setToast] = useState(null);
  const { screenToFlowPosition } = useReactFlow();
  const wrapper = useRef(null);

  useEffect(() => {
    (async () => {
      const [pal, tf] = await Promise.all([
        api('/api/palette'),
        api('/api/workflows/transforms'),
      ]);
      setPalette(pal);
      setSchemas(tf.transforms);
      if (workflowId) {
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
    })().catch((e) => showToast(String(e.message)));
  }, [workflowId]);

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
    if (!meta.id || !meta.name) {
      showToast('Set a workflow id and name in the right panel first.');
      return;
    }
    const missing = validateWiring(nodes, edges);
    if (missing.length) {
      showToast(
        `${missing.length} implicit edge(s) missing — the engine feeds all ` +
          'sources to root transforms and all leaves to destinations. ' +
          'Click "Fix wiring" to draw them.',
      );
      return;
    }
    const { config, ui } = graphToConfig(nodes, edges, meta);
    try {
      await api(`/api/workflows/${config.id}`, {
        method: 'PUT',
        body: { config, ui },
      });
      setMeta((m) => ({ ...m, locked: true }));
      showToast('Deployed.', true);
    } catch (e) {
      showToast(String(e.message));
    }
  }

  function fixWiring() {
    setEdges((es) => [...es, ...validateWiring(nodes, es)]);
  }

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
        <StatusBar
          workflowId={meta.locked ? meta.id : null}
          sourceTags={nodes
            .filter((n) => n.type === 'source')
            .map((n) => n.data.source.split('.').slice(1).join('.'))}
          onDeploy={readOnly ? null : deploy}
          onFixWiring={readOnly ? null : fixWiring}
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
