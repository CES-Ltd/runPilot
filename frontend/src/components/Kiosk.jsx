import React, { useEffect, useRef, useState } from 'react';
import { api, getSession } from '../api.js';

/* Operator kiosk — fullscreen line view: big live tiles for one asset,
   one-tap andon, and the AI copilot. Reuses /api/ai/chat SSE. */

export default function Kiosk({ onExit }) {
  const [assets, setAssets] = useState([]);
  const [assetId, setAssetId] = useState(
    localStorage.getItem('kiosk_asset') || '',
  );
  const [twin, setTwin] = useState(null);
  const [chat, setChat] = useState([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const chatEnd = useRef(null);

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
    try {
      const resp = await fetch('/api/ai/chat', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${getSession().token}`,
        },
        body: JSON.stringify({
          messages: history.filter((m) => m.role !== 'tool'),
        }),
      });
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let answer = '';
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
            setChat((c) => [...c.filter((m) => m.role !== 'tool'),
              { role: 'tool', content: `⚙ ${ev.name}…` }]);
          }
          if (ev.type === 'text') answer = ev.content;
        }
      }
      setChat((c) => [...c.filter((m) => m.role !== 'tool'),
        { role: 'assistant', content: answer || '(no answer)' }]);
    } catch (e) {
      setChat((c) => [...c, { role: 'assistant', content: `error: ${e.message}` }]);
    } finally {
      setBusy(false);
      chatEnd.current?.scrollIntoView({ behavior: 'smooth' });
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
        {chat.map((m, i) => (
          <div key={i} className={`chat-msg ${m.role}`}>
            <span className="micro">{m.role === 'user' ? 'you' :
              m.role === 'tool' ? '' : 'copilot'}</span>
            <div>{m.content}</div>
          </div>
        ))}
        <div ref={chatEnd} />
      </div>
      <div className="row kiosk-ask">
        <input placeholder="ask the copilot — e.g. why is the capper vibrating?"
          value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && ask()} />
        <button className="primary" onClick={ask} disabled={busy}>
          {busy ? '…' : 'Ask'}
        </button>
      </div>
    </div>
  );
}
