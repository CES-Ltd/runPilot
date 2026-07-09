import React, { useEffect, useRef, useState } from 'react';
import { api, getSession } from '../api.js';
import Markdown from './Markdown.jsx';

const CATS = ['issue', 'fix', 'note', 'question'];
const CAT_LABEL = { issue: '⚠ Issue', fix: '🔧 Fix', note: '📝 Note', question: '❓ Question' };

/* Knowledge — OEM manuals (RAG corpus) + a low-friction technician
   forum/ticket log. Both feed the AI copilot (search_knowledge +
   search_plant_log tools). */
export default function Knowledge() {
  const [tab, setTab] = useState('log');
  const role = getSession()?.role;
  const canLog = role !== 'viewer';
  const canManuals = role === 'admin' || role === 'engineer';
  return (
    <div className="page">
      <div className="row">
        <h2>Knowledge</h2>
        <span className="spacer" />
        <div className="tabs">
          <button className={`tab ${tab === 'log' ? 'active' : ''}`}
            onClick={() => setTab('log')}>Plant Log</button>
          <button className={`tab ${tab === 'manuals' ? 'active' : ''}`}
            onClick={() => setTab('manuals')}>Manuals</button>
        </div>
      </div>
      {tab === 'log' ? <PlantLog canLog={canLog} />
        : <Manuals canManuals={canManuals} />}
    </div>
  );
}

// ── Plant Log (technician forum) ──────────────────────────────────

function PlantLog({ canLog }) {
  const [entries, setEntries] = useState([]);
  const [assets, setAssets] = useState([]);
  const [filter, setFilter] = useState({ q: '', status: '', category: '' });
  const [open, setOpen] = useState(null); // expanded entry detail
  const [draft, setDraft] = useState({ title: '', body: '', category: 'note', asset_id: '' });
  const [capturing, setCapturing] = useState(false);
  const [note, setNote] = useState('');

  const load = async () => {
    const qs = new URLSearchParams(
      Object.fromEntries(Object.entries(filter).filter(([, v]) => v)),
    ).toString();
    setEntries((await api(`/api/plant-log${qs ? `?${qs}` : ''}`)).entries);
  };
  useEffect(() => { load(); }, [JSON.stringify(filter)]);
  useEffect(() => {
    api('/api/assets').then((a) =>
      setAssets(a.filter((x) => x.asset_type === 'equipment'))).catch(() => {});
  }, []);

  const submit = async () => {
    if (!draft.title.trim()) return;
    try {
      await api('/api/plant-log', { method: 'POST', body: {
        ...draft, asset_id: draft.asset_id || undefined,
      } });
      setDraft({ title: '', body: '', category: 'note', asset_id: '' });
      setCapturing(false);
      setNote('logged — thanks!');
      load();
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };

  return (
    <div>
      <div className="row filters" style={{ marginTop: 10 }}>
        <input placeholder="search the log…" value={filter.q}
          onChange={(e) => setFilter({ ...filter, q: e.target.value })} />
        <select value={filter.status}
          onChange={(e) => setFilter({ ...filter, status: e.target.value })}>
          <option value="">all status</option>
          <option value="open">open</option>
          <option value="resolved">resolved</option>
        </select>
        <select value={filter.category}
          onChange={(e) => setFilter({ ...filter, category: e.target.value })}>
          <option value="">all types</option>
          {CATS.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
        <span className="spacer" />
        {canLog && (
          <button className="primary" onClick={() => setCapturing(!capturing)}>
            {capturing ? 'Cancel' : '+ Log work'}
          </button>
        )}
      </div>
      {note && <div className="note">{note}</div>}

      {capturing && (
        <div className="panel capture" style={{ marginTop: 10 }}>
          <input className="capture-title" autoFocus
            placeholder="What happened? (e.g. Capper jam cleared)"
            value={draft.title}
            onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
          <textarea rows={3}
            placeholder="What did you do / observe? (optional — markdown ok)"
            value={draft.body}
            onChange={(e) => setDraft({ ...draft, body: e.target.value })} />
          <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
            {CATS.map((c) => (
              <button key={c}
                className={`chip ${draft.category === c ? 'on' : ''}`}
                onClick={() => setDraft({ ...draft, category: c })}>
                {CAT_LABEL[c]}
              </button>
            ))}
            <select value={draft.asset_id}
              onChange={(e) => setDraft({ ...draft, asset_id: e.target.value })}>
              <option value="">— equipment (optional) —</option>
              {assets.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
            </select>
            <span className="spacer" />
            <button className="primary" onClick={submit}
              disabled={!draft.title.trim()}>Log it</button>
          </div>
        </div>
      )}

      <div className="log-list">
        {entries.length === 0 && <div className="micro" style={{ marginTop: 16 }}>
          no entries yet — log the first bit of tribal knowledge</div>}
        {entries.map((e) => (
          <div key={e.id} className={`log-card ${e.status}`}
            onClick={() => setOpen(e.id)}>
            <span className={`log-cat ${e.category}`}>{e.category}</span>
            <div className="grow">
              <b>{e.title}</b>
              <div className="micro">
                {e.author} · {new Date(e.created_at).toLocaleString()}
                {e.asset_id ? ` · ${e.asset_id}` : ''}
                {e.comment_count ? ` · 💬 ${e.comment_count}` : ''}
              </div>
            </div>
            <span className={`log-status ${e.status}`}>{e.status}</span>
          </div>
        ))}
      </div>

      {open && (
        <EntryDetail id={open} canLog={canLog}
          onClose={() => setOpen(null)} onChanged={load} />
      )}
    </div>
  );
}

function EntryDetail({ id, canLog, onClose, onChanged }) {
  const [entry, setEntry] = useState(null);
  const [comment, setComment] = useState('');
  const me = getSession()?.username;
  const role = getSession()?.role;

  const load = () => api(`/api/plant-log/${id}`).then(setEntry);
  useEffect(() => { load(); }, [id]);
  if (!entry) return null;

  const addComment = async () => {
    if (!comment.trim()) return;
    await api(`/api/plant-log/${id}/comment`, { method: 'POST', body: { body: comment } });
    setComment('');
    load();
  };
  const toggleStatus = async () => {
    const next = entry.status === 'open' ? 'resolved' : 'open';
    await api(`/api/plant-log/${id}/status`, { method: 'POST', body: { status: next } });
    load(); onChanged();
  };
  const del = async () => {
    if (!window.confirm('Delete this entry?')) return;
    await api(`/api/plant-log/${id}`, { method: 'DELETE' });
    onChanged(); onClose();
  };
  const canDelete = canLog && (entry.author === me || role === 'admin' || role === 'engineer');

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal log-modal" onClick={(e) => e.stopPropagation()}>
        <div className="row">
          <span className={`log-cat ${entry.category}`}>{entry.category}</span>
          <h3>{entry.title}</h3>
          <span className="spacer" />
          <span className={`log-status ${entry.status}`}>{entry.status}</span>
          <button className="ghost" onClick={onClose}>×</button>
        </div>
        <div className="micro">
          {entry.author} · {new Date(entry.created_at).toLocaleString()}
          {entry.asset_id ? ` · ${entry.asset_id}` : ''}
        </div>
        {entry.body && <div className="log-body"><Markdown>{entry.body}</Markdown></div>}

        <h4 className="micro" style={{ marginTop: 14 }}>
          Comments ({entry.comments.length})
        </h4>
        {entry.comments.map((c) => (
          <div key={c.id} className="comment">
            <div className="micro">{c.author} · {new Date(c.created_at).toLocaleString()}</div>
            <Markdown>{c.body}</Markdown>
          </div>
        ))}
        {canLog && (
          <div className="row" style={{ marginTop: 8, gap: 6 }}>
            <input placeholder="add a comment…" value={comment}
              onChange={(e) => setComment(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && addComment()} />
            <button className="ghost" onClick={addComment}>Comment</button>
          </div>
        )}
        {canLog && (
          <div className="row" style={{ marginTop: 12 }}>
            <button className="ghost" onClick={toggleStatus}>
              {entry.status === 'open' ? '✓ Mark resolved' : 'Reopen'}
            </button>
            <span className="spacer" />
            {canDelete && <button className="ghost danger" onClick={del}>Delete</button>}
          </div>
        )}
      </div>
    </div>
  );
}

// ── Manuals (RAG corpus) ──────────────────────────────────────────

function Manuals({ canManuals }) {
  const [docs, setDocs] = useState([]);
  const [chunks, setChunks] = useState(0);
  const [form, setForm] = useState({ filename: '', content: '', open: false });
  const [note, setNote] = useState('');
  const fileRef = useRef(null);

  const load = async () => {
    const r = await api('/api/ai/knowledge');
    setDocs(r.documents); setChunks(r.chunk_count);
  };
  useEffect(() => { load(); }, []);

  const save = async () => {
    let filename = form.filename.trim();
    if (filename && !/\.(md|txt)$/.test(filename)) filename += '.md';
    if (!filename || !form.content.trim()) { setNote('name and content required'); return; }
    try {
      const r = await api('/api/ai/knowledge', { method: 'POST', body: {
        filename, content: form.content } });
      setNote(`indexed ${r.chunks_indexed} chunks from ${filename}`);
      setForm({ filename: '', content: '', open: false });
      load();
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    }
  };
  const onFile = (file) => {
    if (!file) return;
    setNote(`reading ${file.name}…`);
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const b64 = String(reader.result).split(',')[1] || '';
        const r = await api('/api/ai/knowledge', {
          method: 'POST', body: { filename: file.name, file_b64: b64 },
        });
        setNote(`indexed ${r.chunks_indexed} chunks from ${file.name}`);
        load();
      } catch (e) {
        setNote(`✗ ${e.detail || e.message}`);
      }
    };
    reader.readAsDataURL(file); // any type — server extracts the text
  };
  const del = async (name) => {
    if (!window.confirm(`Remove "${name}" from the knowledge base?`)) return;
    await api(`/api/ai/knowledge/${encodeURIComponent(name)}`, { method: 'DELETE' });
    load();
  };

  return (
    <div>
      <div className="row" style={{ marginTop: 10 }}>
        <span className="micro">
          {docs.length} documents · {chunks} indexed chunks · searched by the AI copilot
        </span>
        <span className="spacer" />
        {canManuals && (
          <>
            <input ref={fileRef} type="file" hidden
              accept=".md,.txt,.csv,.tsv,.pdf,.xlsx,.xlsm,.docx,.json,.log,.yaml,.yml"
              onChange={(e) => onFile(e.target.files[0])} />
            <button className="ghost" onClick={() => fileRef.current.click()}>
              ⬆ Upload file (PDF / XLSX / DOCX / CSV / TXT)
            </button>
            <button className="primary"
              onClick={() => setForm({ ...form, open: !form.open })}>
              {form.open ? 'Cancel' : '+ Add manual'}
            </button>
          </>
        )}
      </div>
      {note && <div className="note">{note}</div>}

      {form.open && canManuals && (
        <div className="panel" style={{ marginTop: 10 }}>
          <input placeholder="filename (e.g. pump-x200-manual.md)"
            value={form.filename}
            onChange={(e) => setForm({ ...form, filename: e.target.value })} />
          <textarea rows={10} style={{ fontFamily: 'var(--mono)', marginTop: 8 }}
            placeholder="paste the manual / SOP text (markdown ok)…"
            value={form.content}
            onChange={(e) => setForm({ ...form, content: e.target.value })} />
          <div className="row" style={{ marginTop: 8 }}>
            <span className="spacer" />
            <button className="primary" onClick={save}>Ingest</button>
          </div>
        </div>
      )}

      <table className="grid" style={{ marginTop: 12 }}>
        <tbody>
          {docs.map((d) => (
            <tr key={d}>
              <td>📄 {d}</td>
              <td style={{ textAlign: 'right' }}>
                {canManuals && (
                  <button className="ghost danger" onClick={() => del(d)}>Remove</button>
                )}
              </td>
            </tr>
          ))}
          {docs.length === 0 && <tr><td className="micro">
            no manuals yet — add OEM manuals and SOPs the copilot can cite</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
