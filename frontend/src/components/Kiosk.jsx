import React, { useEffect, useRef, useState } from 'react';
import { api, getSession } from '../api.js';
import Markdown from './Markdown.jsx';

/* Operator kiosk — fullscreen line view: big live tiles for one asset,
   one-tap andon, and the AI copilot. Reuses /api/ai/chat SSE. */

export default function Kiosk({ onExit }) {
  const [assets, setAssets] = useState([]);
  const [assetId, setAssetId] = useState(
    localStorage.getItem('kiosk_asset') || '',
  );
  const [twin, setTwin] = useState(null);
  // chat: finalized turns [{role:'user'|'assistant', content}]
  const [chat, setChat] = useState([]);
  // live: the in-progress copilot turn {tools:[names], text, error}
  const [live, setLive] = useState(null);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const chatEnd = useRef(null);

  useEffect(() => {
    chatEnd.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chat, live]);

  useEffect(() => {
    api('/api/assets').then((a) => {
      const eq = a.filter((x) => x.asset_type === 'equipment');
      setAssets(eq);
      if (!assetId && eq.length) setAssetId(eq[0].id);
    });
  }, []);
  useEffect(() => {
    if (!assetId) return undefined;
    localStorage.setItem('kiosk_asset', assetId);
    const load = () =>
      api(`/api/assets/${assetId}/twin`).then(setTwin).catch(() => {});
    load();
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [assetId]);

  const andon = async (reason, category) => {
    await api('/api/downtime', {
      method: 'POST',
      body: { equipment_id: assetId, category,
              subcategory: reason.toLowerCase(), reason },
    });
    setNote(`⏱ downtime reported: ${reason}`);
    setTimeout(() => setNote(''), 4000);
  };

  const ask = async () => {
    if (!input.trim() || busy) return;
    const q = input.trim();
    setInput('');
    const history = [...chat, { role: 'user', content: q }];
    setChat(history);
    setBusy(true);
    setLive({ tools: [], text: '', error: null });
    try {
      const resp = await fetch('/api/ai/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${getSession().token}`,
        },
        body: JSON.stringify({ messages: history }),
      });
      if (!resp.ok || !resp.body) {
        throw new Error(`chat ${resp.status}`);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let answer = '';
      let errMsg = null;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const lines = buf.split('\n\n');
        buf = lines.pop();
        for (const line of lines) {
          if (!line.startsWith('data:')) continue;
          const ev = JSON.parse(line.slice(5));
          if (ev.type === 'tool_call') {
            setLive((l) => ({ ...l, tools: [...l.tools, ev.name] }));
          } else if (ev.type === 'proposal') {
            setLive((l) => ({ ...l, tools: [...l.tools, `proposed: ${ev.tool}`] }));
          } else if (ev.type === 'text') {
            answer = ev.content;
            setLive((l) => ({ ...l, text: answer }));
          } else if (ev.type === 'error') {
            errMsg = ev.detail || 'error';
            setLive((l) => ({ ...l, error: errMsg }));
          }
        }
      }
      setChat((c) => [...c, {
        role: 'assistant',
        content: answer || (errMsg ? `⚠ ${errMsg}` : '_(no answer)_'),
      }]);
    } catch (e) {
      setChat((c) => [...c, {
        role: 'assistant', content: `⚠ ${e.message}`,
      }]);
    } finally {
      setLive(null);
      setBusy(false);
    }
  };

  const big = (tag) => {
    const v = twin?.live?.[tag];
    return v ? Number(v.value).toLocaleString(undefined,
      { maximumFractionDigits: 1 }) : '—';
  };

  return (
    <div className="kiosk">
      <div className="row kiosk-head">
        <span className="brand">RUN<b>PILOT</b></span>
        <select value={assetId} onChange={(e) => setAssetId(e.target.value)}
          style={{ maxWidth: 260 }}>
          {assets.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        {twin?.health != null && (
          <span className="health-badge" style={{
            borderColor: twin.health >= 80 ? 'var(--green)'
              : twin.health >= 50 ? 'var(--amber)' : 'var(--red)',
            color: twin.health >= 80 ? 'var(--green)'
              : twin.health >= 50 ? 'var(--amber)' : 'var(--red)',
          }}>
            HEALTH {Math.round(twin.health)}
          </span>
        )}
        <span className="spacer" />
        {note && <span className="micro ok">{note}</span>}
        <button className="ghost" onClick={onExit}>Exit kiosk</button>
      </div>

      <div className="kiosk-grid">
        {Object.entries(twin?.live || {}).slice(0, 8).map(([tag, v]) => (
          <div className="kiosk-tile" key={tag}>
            <span className="micro">{tag}</span>
            <b>{big(tag)}</b>
            <span className="micro">{v.unit}</span>
          </div>
        ))}
      </div>

      <div className="row andon kiosk-andon">
        {[['Jam', 'unplanned'], ['Material', 'unplanned'],
          ['Changeover', 'planned'], ['Break', 'planned'],
          ['Maintenance', 'unplanned']].map(([r, c]) => (
          <button key={r} onClick={() => andon(r, c)}>{r}</button>
        ))}
      </div>

      <div className="kiosk-chat">
        {chat.length === 0 && !live && (
          <div className="chat-empty">
            <span className="micro">copilot ready</span>
            <div>Ask about this line — health, alarms, KPIs, or a manual.</div>
            <div className="chat-suggest">
              {['Why is the capper vibrating?',
                'Summarize current alarms',
                "What's the OEE this shift?"].map((s) => (
                <button key={s} className="ghost" onClick={() => {
                  setInput(s);
                }}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {chat.map((m, i) => (
          <div key={i} className={`bubble-row ${m.role}`}>
            <span className="bubble-role">{m.role === 'user' ? 'you' : 'copilot'}</span>
            <div className={`bubble ${m.role}`}>
              {m.role === 'user'
                ? <div className="user-text">{m.content}</div>
                : <Markdown>{m.content}</Markdown>}
            </div>
          </div>
        ))}
        {live && (
          <div className="bubble-row assistant">
            <span className="bubble-role">copilot</span>
            <div className="bubble assistant">
              {live.tools.map((t, i) => (
                <div className="tool-chip" key={i}>⚙ {t}…</div>
              ))}
              {live.text
                ? <Markdown>{live.text}</Markdown>
                : (
                  <span className="thinking" aria-label="thinking">
                    <span /><span /><span />
                  </span>
                )}
            </div>
          </div>
        )}
        <div ref={chatEnd} />
      </div>
      <div className="row kiosk-ask">
        <input placeholder="ask the copilot — e.g. why is the capper vibrating?"
          value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && ask()} />
        <button className="primary" onClick={ask} disabled={busy || !input.trim()}>
          {busy ? '…' : 'Ask'}
        </button>
      </div>
    </div>
  );
}
