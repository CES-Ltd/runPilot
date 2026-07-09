import React, { useEffect, useRef, useState } from 'react';
import CodeMirror from '@uiw/react-codemirror';
import { python } from '@codemirror/lang-python';
import { api } from '../api.js';

/* Code Studio — an industrial, Colab-style notebook over the sandboxed
   /api/code/run kernel. Develop and test custom-code nodes against real
   platform data (same RestrictedPython rules as deployment), manage a
   reusable code repository, and push code back into a workflow node. */

let seq = 0;
const cellId = () => `cell_${Date.now().toString(36)}_${++seq}`;
const slug = (s) =>
  s.toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
    .slice(0, 48) || 'module';

function ResultTable({ rows }) {
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))];
  return (
    <div className="nb-table-wrap">
      <table className="nb-table">
        <thead>
          <tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {cols.map((c) => (
                <td key={c}>
                  {typeof r[c] === 'object' ? JSON.stringify(r[c]) : String(r[c] ?? '')}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Output({ out }) {
  if (!out) return null;
  const { stdout, result, result_kind, error } = out;
  return (
    <div className="nb-output">
      {stdout ? <pre className="nb-stdout">{stdout}</pre> : null}
      {error ? <pre className="nb-error">{error}</pre> : null}
      {result_kind === 'table' && Array.isArray(result) && result.length
        ? <ResultTable rows={result} /> : null}
      {result_kind === 'json'
        ? <pre className="nb-json">{JSON.stringify(result, null, 2)}</pre> : null}
      {result_kind === 'scalar' && result !== null
        ? <div className="nb-scalar">{String(result)}</div> : null}
      {result_kind === 'text'
        ? <pre className="nb-textout">{result}</pre> : null}
    </div>
  );
}

function Cell({ cell, index, running, out, onChange, onRun, onDelete, onMove }) {
  const [aiOpen, setAiOpen] = useState(false);
  const [instr, setInstr] = useState('');
  const [aiBusy, setAiBusy] = useState(false);

  const writeAI = async () => {
    if (!instr.trim() || aiBusy) return;
    setAiBusy(true);
    try {
      const r = await api('/api/ai/generate-code', {
        method: 'POST',
        body: { node_type: 'python_code', instruction: instr,
                current_code: cell.source || undefined },
      });
      onChange(r.code);
      setInstr('');
      setAiOpen(false);
    } catch (e) {
      onChange(`${cell.source}\n# AI error: ${e.detail || e.message}`);
    } finally {
      setAiBusy(false);
    }
  };

  return (
    <div className={`nb-cell ${running ? 'running' : ''}`}>
      <div className="nb-gutter">
        <button className="nb-run" title="Run cell (Shift+Enter)"
          onClick={onRun} disabled={running}>
          {running ? '◌' : '▶'}
        </button>
        <span className="nb-idx">[{index + 1}]</span>
      </div>
      <div className="nb-body">
        <CodeMirror
          value={cell.source}
          theme="dark"
          height="auto"
          extensions={[python()]}
          basicSetup={{ lineNumbers: true, foldGutter: false,
            highlightActiveLine: true }}
          onChange={onChange}
          onKeyDownCapture={(e) => {
            if (e.key === 'Enter' && e.shiftKey) { e.preventDefault(); onRun(); }
          }}
        />
        <div className="nb-cell-tools">
          <button className="ghost" onClick={() => setAiOpen((o) => !o)}>✨ AI</button>
          <button className="ghost" title="move up" onClick={() => onMove(-1)}>↑</button>
          <button className="ghost" title="move down" onClick={() => onMove(1)}>↓</button>
          <button className="ghost danger" title="delete cell" onClick={onDelete}>×</button>
        </div>
        {aiOpen && (
          <div className="nb-ai">
            <input placeholder="describe the code to generate…" value={instr}
              onChange={(e) => setInstr(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && writeAI()} />
            <button className="ghost" onClick={writeAI} disabled={aiBusy}>
              {aiBusy ? '…' : 'Generate'}
            </button>
          </div>
        )}
        <Output out={out} />
      </div>
    </div>
  );
}

export default function CodeStudio({ node, onUseInWorkflow, onClose }) {
  const [modules, setModules] = useState([]);
  const [moduleId, setModuleId] = useState(null);
  const [name, setName] = useState('');
  const [desc, setDesc] = useState('');
  const [cells, setCells] = useState([]);
  const [outputs, setOutputs] = useState({});
  const [running, setRunning] = useState(null);
  const [busyAll, setBusyAll] = useState(false);
  const [note, setNote] = useState('');
  const session = useRef(`nb_${Date.now().toString(36)}_${Math.floor(seq += 1)}`);

  const loadModules = () =>
    api('/api/code').then((r) => setModules(r.modules)).catch(() => {});

  useEffect(() => {
    loadModules();
    if (node) {
      setName(node.data.params?.module || node.data.tid || 'node code');
      setCells([
        { id: cellId(), source: node.data.params?.code || '' },
        { id: cellId(),
          source: 'out = transform([dict(r) for r in sample], {})\nout' },
      ]);
    } else {
      setCells([{ id: cellId(), source: '# scratch notebook — `sample` and '
        + '`history(tag, hours)` are available\n' }]);
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const setSource = (id, src) =>
    setCells((cs) => cs.map((c) => (c.id === id ? { ...c, source: src } : c)));

  const runCell = async (cell, reset = false) => {
    setRunning(cell.id);
    try {
      const out = await api('/api/code/run', {
        method: 'POST',
        body: { session_id: session.current, source: cell.source, reset },
      });
      setOutputs((o) => ({ ...o, [cell.id]: out }));
      return out;
    } catch (e) {
      setOutputs((o) => ({ ...o, [cell.id]: { error: e.detail || e.message } }));
      return null;
    } finally {
      setRunning(null);
    }
  };

  const runAll = async (restart = false) => {
    setBusyAll(true);
    for (let i = 0; i < cells.length; i += 1) {
      // eslint-disable-next-line no-await-in-loop
      await runCell(cells[i], restart && i === 0);
    }
    setBusyAll(false);
  };

  const addCell = () => setCells((cs) => [...cs, { id: cellId(), source: '' }]);
  const deleteCell = (id) => {
    setCells((cs) => (cs.length > 1 ? cs.filter((c) => c.id !== id) : cs));
    setOutputs((o) => { const n = { ...o }; delete n[id]; return n; });
  };
  const moveCell = (id, dir) => setCells((cs) => {
    const i = cs.findIndex((c) => c.id === id);
    const j = i + dir;
    if (j < 0 || j >= cs.length) return cs;
    const next = [...cs];
    [next[i], next[j]] = [next[j], next[i]];
    return next;
  });

  const openModule = async (id) => {
    if (!id) return;
    const m = await api(`/api/code/${id}`);
    setModuleId(m.id);
    setName(m.name);
    setDesc(m.description || '');
    setCells((m.cells?.length ? m.cells : [{ id: cellId(), source: m.code }])
      .map((c) => ({ id: c.id || cellId(), source: c.source })));
    setOutputs({});
    setNote(`opened “${m.name}”`);
  };

  const newModule = () => {
    setModuleId(null); setName(''); setDesc('');
    setCells([{ id: cellId(), source: '' }]); setOutputs({});
  };

  const save = async () => {
    if (!name.trim()) { setNote('give the module a name first'); return; }
    const id = moduleId || slug(name);
    try {
      await api(`/api/code/${id}`, {
        method: 'PUT',
        body: { config: { name: name.trim(), description: desc,
          code: cells[0]?.source || '',
          cells: cells.map((c) => ({ id: c.id, source: c.source })) } },
      });
      setModuleId(id);
      await loadModules();
      setNote(`saved to repository as “${name}”`);
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };

  const del = async (id, e) => {
    e.stopPropagation();
    if (!window.confirm(`Delete module ${id}?`)) return;
    await api(`/api/code/${id}`, { method: 'DELETE' });
    if (moduleId === id) newModule();
    loadModules();
  };

  return (
    <div className="studio-backdrop">
      <div className="studio">
        <div className="studio-head">
          <span className="brand">RUN<b>PILOT</b></span>
          <span className="micro">CODE STUDIO</span>
          <input className="studio-name" placeholder="module name"
            value={name} onChange={(e) => setName(e.target.value)} />
          <span className="spacer" />
          {note && <span className="micro ok">{note}</span>}
          <button className="ghost" onClick={() => runAll(false)} disabled={busyAll}>
            ▶▶ Run all
          </button>
          <button className="ghost" onClick={() => runAll(true)} disabled={busyAll}>
            ⟳ Restart &amp; run
          </button>
          <button className="ghost" onClick={save}>💾 Save to repository</button>
          {node && (
            <button className="primary"
              onClick={() => onUseInWorkflow(cells[0]?.source || '',
                moduleId ? name : null)}>
              ✓ Use in workflow
            </button>
          )}
          <button className="ghost" onClick={onClose}>Close</button>
        </div>
        <div className="studio-body">
          <div className="studio-repo">
            <div className="row">
              <h4 className="micro">Repository</h4>
              <span className="spacer" />
              <button className="ghost" onClick={newModule}>+ New</button>
            </div>
            {modules.map((m) => (
              <div key={m.id}
                className={`repo-item ${moduleId === m.id ? 'active' : ''}`}
                onClick={() => openModule(m.id)}>
                <div>
                  <b>{m.name}</b>
                  <div className="micro">{m.lines} lines · {m.id}</div>
                </div>
                <button className="ghost danger" onClick={(e) => del(m.id, e)}>×</button>
              </div>
            ))}
            {modules.length === 0 && (
              <div className="micro">no saved modules yet</div>
            )}
          </div>
          <div className="studio-notebook">
            {node && (
              <div className="nb-hint micro">
                cell 1 is the workflow transform · edit &amp; run against
                <code> sample</code>, then “Use in workflow”
              </div>
            )}
            {cells.map((c, i) => (
              <Cell key={c.id} cell={c} index={i} running={running === c.id}
                out={outputs[c.id]}
                onChange={(src) => setSource(c.id, src)}
                onRun={() => runCell(c)}
                onDelete={() => deleteCell(c.id)}
                onMove={(d) => moveCell(c.id, d)} />
            ))}
            <button className="ghost nb-add" onClick={addCell}>+ Cell</button>
          </div>
        </div>
      </div>
    </div>
  );
}
