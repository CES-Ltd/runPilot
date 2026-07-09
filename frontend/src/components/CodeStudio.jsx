import React, { useEffect, useRef, useState } from 'react';
import CodeMirror from '@uiw/react-codemirror';
import { python } from '@codemirror/lang-python';
import { api } from '../api.js';
import Markdown from './Markdown.jsx';

const cellType = (c) => (c.cell_type === 'markdown' ? 'markdown' : 'code');

/* Code Studio — an industrial, Colab-style notebook over the sandboxed
   /api/code/run kernel. Develop and test custom-code nodes against real
   platform data (same RestrictedPython rules as deployment), manage a
   reusable code repository, and push code back into a workflow node. */

let seq = 0;
const cellId = () => `cell_${Date.now().toString(36)}_${++seq}`;
const slug = (s) =>
  s.toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
    .slice(0, 48) || 'module';

// Show the sandbox reminder at most once per 24h per browser.
const TIPS_KEY = 'runpilot_sandbox_tips_seen';
function shouldShowTips() {
  try {
    return Date.now() - Number(localStorage.getItem(TIPS_KEY) || 0)
      > 24 * 3600 * 1000;
  } catch {
    return true;
  }
}

function SandboxTips({ onDismiss }) {
  return (
    <div className="tips-backdrop" onClick={onDismiss}>
      <div className="tips-modal" onClick={(e) => e.stopPropagation()}>
        <div className="row">
          <h3>Notebook sandbox — good to know</h3>
          <span className="spacer" />
          <button className="ghost" onClick={onDismiss}>×</button>
        </div>
        <p>
          This notebook runs your code under the <b>same guardrails as
          deployment</b>, so what runs here runs unchanged when you deploy the
          node. A few plain-Python idioms are intentionally rejected:
        </p>
        <div className="tips-code">
          <div className="tips-bad">
            <span className="micro">rejected</span>
            <code>{'r["value"] *= 2'}</code>
            <span className="micro">augmented item assignment</span>
          </div>
          <div className="tips-good">
            <span className="micro">use instead</span>
            <code>{'r["value"] = r["value"] * 2'}</code>
          </div>
        </div>
        <ul className="tips-list">
          <li>
            <b>Imports</b> are limited to: math, statistics, json, datetime,
            time, re, collections, itertools, functools.
          </li>
          <li>
            Attribute traversal via dunders and any file / network / OS access
            are blocked.
          </li>
          <li>
            Helpers you can call: <code>sample</code>, <code>latest(tag)</code>,{' '}
            <code>history(tag, hours)</code>, <code>tags()</code>.
          </li>
        </ul>
        <div className="row" style={{ marginTop: 4 }}>
          <span className="spacer" />
          <button className="primary" onClick={onDismiss}>
            Got it — don&apos;t show again today
          </button>
        </div>
      </div>
    </div>
  );
}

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

function MarkdownCell({ cell, index, onChange, onDelete, onMove, onType }) {
  const [editing, setEditing] = useState(!cell.source.trim());
  return (
    <div className="nb-cell md-cell">
      <div className="nb-gutter">
        <button className="nb-run" title="Render (Shift+Enter)"
          onClick={() => setEditing(false)}>✓</button>
        <span className="nb-idx">md</span>
      </div>
      <div className="nb-body">
        {editing ? (
          <textarea className="md-editor" autoFocus value={cell.source}
            placeholder="write notes in markdown… (Shift+Enter to render)"
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && e.shiftKey) {
                e.preventDefault(); setEditing(false);
              }
            }}
            onBlur={() => cell.source.trim() && setEditing(false)} />
        ) : (
          <div className="md-rendered" onDoubleClick={() => setEditing(true)}
            title="double-click to edit">
            {cell.source.trim()
              ? <Markdown>{cell.source}</Markdown>
              : <span className="micro">empty text cell — double-click to edit</span>}
          </div>
        )}
        <div className="nb-cell-tools">
          <button className="ghost" onClick={() => onType('code')}>→ code</button>
          <button className="ghost" title="move up" onClick={() => onMove(-1)}>↑</button>
          <button className="ghost" title="move down" onClick={() => onMove(1)}>↓</button>
          <button className="ghost danger" title="delete cell" onClick={onDelete}>×</button>
        </div>
      </div>
    </div>
  );
}

function CodeCellView({
  cell, index, running, out, onChange, onRun, onDelete, onMove, onType,
  onView, onFocus,
}) {
  const [aiOpen, setAiOpen] = useState(!cell.source.trim());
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
      <div className="nb-body" onFocusCapture={() => onFocus(cell.id)}>
        <CodeMirror
          value={cell.source}
          theme="dark"
          height="auto"
          extensions={[python()]}
          basicSetup={{ lineNumbers: true, foldGutter: false,
            highlightActiveLine: true }}
          onChange={onChange}
          onCreateEditor={(view) => onView(cell.id, view)}
          onKeyDownCapture={(e) => {
            if (e.key === 'Enter' && e.shiftKey) { e.preventDefault(); onRun(); }
          }}
        />
        <div className="nb-cell-tools">
          <button className="ghost" onClick={() => setAiOpen((o) => !o)}>
            ✨ Assistant
          </button>
          <button className="ghost" title="convert to text cell"
            onClick={() => onType('markdown')}>→ text</button>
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

// dispatcher — separate child components keep hooks stable across type toggles
function Cell(props) {
  return cellType(props.cell) === 'markdown'
    ? (
      <MarkdownCell cell={props.cell} index={props.index}
        onChange={props.onChange} onDelete={props.onDelete}
        onMove={props.onMove} onType={props.onType} />
    ) : <CodeCellView {...props} />;
}

const nbSlug = (s) =>
  (s || 'scratch').toLowerCase().replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '').slice(0, 60) || 'scratch';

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
  const [dataPoints, setDataPoints] = useState([]);
  const [dpMode, setDpMode] = useState('latest');
  const [dpFilter, setDpFilter] = useState('');
  const [checkpoint, setCheckpoint] = useState(null); // draft offered to restore
  const [savedAt, setSavedAt] = useState(null);
  const [showTips, setShowTips] = useState(shouldShowTips);
  const session = useRef(`nb_${Date.now().toString(36)}_${Math.floor(seq += 1)}`);
  const views = useRef({}); // cellId -> CodeMirror EditorView
  const activeCell = useRef(null);
  const ready = useRef(false);
  const nbKey = useRef(
    `nb-${nbSlug(node ? `node-${node.data.tid}` : 'scratch')}`,
  );

  const loadModules = () =>
    api('/api/code').then((r) => setModules(r.modules)).catch(() => {});

  const snippetFor = (tag) => {
    if (dpMode === 'history') return `history("${tag}", 1)`;
    if (dpMode === 'tag') return `"${tag}"`;
    return `latest("${tag}")`;
  };

  const insertRef = (tag) => {
    const view = views.current[activeCell.current]
      || views.current[cells[0]?.id];
    if (!view) { setNote('click into a cell first'); return; }
    view.dispatch(view.state.replaceSelection(snippetFor(tag)));
    view.focus();
  };

  useEffect(() => {
    loadModules();
    api('/api/palette')
      .then((p) => setDataPoints(
        (p.devices || []).flatMap((d) => d.tags.map((t) => ({
          tag: t.name, device: d.id, unit: t.unit, type: t.data_type,
        }))),
      ))
      .catch(() => {});
    if (node) {
      setName(node.data.params?.module || node.data.tid || 'node code');
      setCells([
        { id: cellId(), source: node.data.params?.code || '', cell_type: 'code' },
        { id: cellId(), cell_type: 'code',
          source: 'out = transform([dict(r) for r in sample], {})\nout' },
      ]);
    } else {
      setCells([{ id: cellId(), cell_type: 'code',
        source: '# scratch notebook — `sample`, `latest(tag)`, '
          + '`history(tag, hours)`, `tags()` are available\n' }]);
    }
    // offer to restore an auto-saved checkpoint if one exists
    api(`/api/drafts/${nbKey.current}`)
      .then((d) => { if (d?.data?.cells?.length) setCheckpoint(d); })
      .catch(() => {});
    ready.current = true;
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // auto-save checkpoint (debounced) so an accidental close keeps the cells
  useEffect(() => {
    if (!ready.current || cells.length === 0) return undefined;
    const t = setTimeout(async () => {
      try {
        const r = await api(`/api/drafts/${nbKey.current}`, {
          method: 'PUT',
          body: { kind: 'notebook', name: name || 'notebook',
                  data: { cells, moduleId } },
        });
        setSavedAt(r.updated_at);
      } catch { /* transient */ }
    }, 1500);
    return () => clearTimeout(t);
  }, [cells, name]); // eslint-disable-line react-hooks/exhaustive-deps

  const trackView = (id, view) => { views.current[id] = view; };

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
    let first = true;
    for (let i = 0; i < cells.length; i += 1) {
      if (cellType(cells[i]) !== 'code') continue; // markdown cells don't run
      // eslint-disable-next-line no-await-in-loop
      await runCell(cells[i], restart && first);
      first = false;
    }
    setBusyAll(false);
  };

  const addCell = (type = 'code') =>
    setCells((cs) => [...cs, { id: cellId(), source: '', cell_type: type }]);
  const setType = (id, type) =>
    setCells((cs) => cs.map((c) => (c.id === id ? { ...c, cell_type: type } : c)));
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
      .map((c) => ({ id: c.id || cellId(), source: c.source,
        cell_type: cellType(c) })));
    setOutputs({});
    setNote(`opened “${m.name}”`);
  };

  const newModule = () => {
    setModuleId(null); setName(''); setDesc('');
    setCells([{ id: cellId(), source: '', cell_type: 'code' }]); setOutputs({});
  };

  // the deployable transform is the first CODE cell
  const firstCodeSource = () =>
    cells.find((c) => cellType(c) === 'code')?.source || '';

  const save = async () => {
    if (!name.trim()) { setNote('give the module a name first'); return; }
    const id = moduleId || slug(name);
    try {
      await api(`/api/code/${id}`, {
        method: 'PUT',
        body: { config: { name: name.trim(), description: desc,
          code: firstCodeSource(),
          cells: cells.map((c) => ({ id: c.id, source: c.source,
            cell_type: cellType(c) })) } },
      });
      setModuleId(id);
      await loadModules();
      // persisted — drop the auto-save checkpoint
      await api(`/api/drafts/${nbKey.current}`, { method: 'DELETE' })
        .catch(() => {});
      setNote(`saved to repository as “${name}”`);
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };

  const restoreCheckpoint = () => {
    setCells(checkpoint.data.cells.map(
      (c) => ({ id: c.id || cellId(), source: c.source, cell_type: cellType(c) }),
    ));
    setNote('restored your last checkpoint');
    setCheckpoint(null);
  };

  // ── .ipynb export / import (standard Jupyter notebook) ──
  const downloadIpynb = () => {
    const nb = {
      cells: cells.map((c) => {
        const ct = cellType(c);
        const e = { cell_type: ct, metadata: {}, source: c.source || '' };
        if (ct === 'code') { e.execution_count = null; e.outputs = []; }
        return e;
      }),
      metadata: {
        kernelspec: { display_name: 'Python 3', language: 'python', name: 'python3' },
        language_info: { name: 'python', file_extension: '.py' },
        runpilot: { name: name || '' },
      },
      nbformat: 4, nbformat_minor: 5,
    };
    const blob = new Blob([JSON.stringify(nb, null, 1)],
      { type: 'application/x-ipynb+json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${nbSlug(name || 'notebook')}.ipynb`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const importFile = useRef(null);
  const importIpynb = (file) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const nb = JSON.parse(reader.result);
        const r = await api('/api/code/import', { method: 'POST', body: { ipynb: nb } });
        setCells(r.cells.map((c) => ({ id: cellId(), source: c.source,
          cell_type: cellType(c) })));
        setModuleId(null);
        if (r.name) setName(r.name);
        setOutputs({});
        setNote(`imported ${r.cells.length} cells from .ipynb`);
      } catch (e) {
        setNote(`✗ ${e.detail || e.message || 'invalid .ipynb'}`);
      }
    };
    reader.readAsText(file);
  };

  const del = async (id, e) => {
    e.stopPropagation();
    if (!window.confirm(`Delete module ${id}?`)) return;
    await api(`/api/code/${id}`, { method: 'DELETE' });
    if (moduleId === id) newModule();
    loadModules();
  };

  const dismissTips = () => {
    try { localStorage.setItem(TIPS_KEY, String(Date.now())); } catch { /* */ }
    setShowTips(false);
  };

  return (
    <div className="studio-backdrop">
      {showTips && <SandboxTips onDismiss={dismissTips} />}
      <div className="studio">
        <div className="studio-head">
          <span className="brand">RUN<b>PILOT</b></span>
          <span className="micro">CODE STUDIO</span>
          <input className="studio-name" placeholder="module name"
            value={name} onChange={(e) => setName(e.target.value)} />
          <span className="spacer" />
          {savedAt && <span className="micro ok">✓ saved
            {' '}{new Date(savedAt).toLocaleTimeString()}</span>}
          {note && <span className="micro ok">{note}</span>}
          <button className="ghost" onClick={() => runAll(false)} disabled={busyAll}>
            ▶▶ Run all
          </button>
          <button className="ghost" onClick={() => runAll(true)} disabled={busyAll}>
            ⟳ Restart &amp; run
          </button>
          <button className="ghost" title="download as a Jupyter .ipynb"
            onClick={downloadIpynb}>⬇ .ipynb</button>
          <button className="ghost" title="import a .ipynb notebook"
            onClick={() => importFile.current?.click()}>⬆ Import</button>
          <input ref={importFile} type="file" accept=".ipynb,application/json"
            style={{ display: 'none' }}
            onChange={(e) => { importIpynb(e.target.files[0]); e.target.value = ''; }} />
          <button className="ghost" onClick={save}>💾 Save to repository</button>
          {node && (
            <button className="primary"
              onClick={() => onUseInWorkflow(firstCodeSource(),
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
            <div className="nb-datapoints">
              <div className="row">
                <span className="micro">data points — drag into a cell or click to insert</span>
                <span className="spacer" />
                <select value={dpMode} onChange={(e) => setDpMode(e.target.value)}
                  style={{ width: 130 }}>
                  <option value="latest">latest(tag)</option>
                  <option value="history">history(tag,1)</option>
                  <option value="tag">"tag"</option>
                </select>
                <input placeholder="filter…" value={dpFilter}
                  onChange={(e) => setDpFilter(e.target.value)}
                  style={{ width: 120 }} />
              </div>
              <div className="dp-chips">
                {dataPoints
                  .filter((d) => !dpFilter
                    || d.tag.toLowerCase().includes(dpFilter.toLowerCase()))
                  .slice(0, 60)
                  .map((d) => (
                    <span key={`${d.device}.${d.tag}`} className="dp-chip"
                      draggable
                      title={`${d.device} · ${d.type}${d.unit ? ` · ${d.unit}` : ''}`}
                      onDragStart={(e) => {
                        e.dataTransfer.setData('text/plain', snippetFor(d.tag));
                        e.dataTransfer.effectAllowed = 'copy';
                      }}
                      onClick={() => insertRef(d.tag)}>
                      {d.tag}
                    </span>
                  ))}
                {dataPoints.length === 0 && (
                  <span className="micro">no configured tags</span>
                )}
              </div>
            </div>
            {checkpoint && (
              <div className="nb-checkpoint">
                <span className="micro">a newer auto-saved checkpoint exists
                  ({new Date(checkpoint.updated_at).toLocaleString()})</span>
                <span className="spacer" />
                <button className="ghost" onClick={restoreCheckpoint}>Restore</button>
                <button className="ghost" onClick={() => setCheckpoint(null)}>Dismiss</button>
              </div>
            )}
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
                onMove={(d) => moveCell(c.id, d)}
                onType={(t) => setType(c.id, t)}
                onView={trackView}
                onFocus={(id) => { activeCell.current = id; }} />
            ))}
            <div className="row nb-add">
              <button className="ghost" onClick={() => addCell('code')}>+ Code</button>
              <button className="ghost" onClick={() => addCell('markdown')}>+ Text</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
