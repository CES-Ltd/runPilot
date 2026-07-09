import React, { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api.js';
import { TILE_COMPONENTS, TILE_TYPES } from './tiles.jsx';

const LIVE_TYPES = new Set(['value', 'gauge']);

function AddTileForm({ palette, onAdd }) {
  const [type, setType] = useState('value');
  const [tag, setTag] = useState('');
  const [title, setTitle] = useState('');
  const tags = useMemo(
    () =>
      (palette?.devices || []).flatMap((d) =>
        d.tags.map((t) => `${d.id}.${t.name}`),
      ),
    [palette],
  );
  const needsTag = LIVE_TYPES.has(type) || type === 'sparkline';
  return (
    <div className="row add-tile">
      <select value={type} onChange={(e) => setType(e.target.value)}>
        {TILE_TYPES.map((t) => (
          <option key={t} value={t}>{t}</option>
        ))}
      </select>
      {needsTag && (
        <select value={tag} onChange={(e) => setTag(e.target.value)}>
          <option value="">tag…</option>
          {tags.map((t) => (
            <option key={t} value={t}>{t}</option>
          ))}
        </select>
      )}
      <input placeholder="title" value={title}
        onChange={(e) => setTitle(e.target.value)} />
      <button
        className="ghost"
        disabled={needsTag && !tag}
        onClick={() => {
          onAdd({
            id: `t${Date.now().toString(36)}`,
            type,
            title: title || (tag ? tag.split('.').pop() : type),
            tag: needsTag ? tag : null,
            params: type === 'gauge' ? { lo: 0, hi: 100 } : {},
            layout: { x: 0, y: 0, w: 3, h: 2 },
          });
          setTitle('');
        }}
      >
        + add tile
      </button>
    </div>
  );
}

export default function Dashboard({ readOnly }) {
  const [dashboards, setDashboards] = useState([]);
  const [currentId, setCurrentId] = useState(null);
  const [config, setConfig] = useState(null);
  const [edit, setEdit] = useState(false);
  const [palette, setPalette] = useState(null);
  const [live, setLive] = useState({});
  const [err, setErr] = useState('');
  const esRef = useRef(null);

  const load = async () => {
    const resp = await api('/api/dashboards');
    setDashboards(resp.dashboards);
    if (resp.dashboards.length && !currentId) {
      setCurrentId(resp.dashboards[0].id);
      setConfig(resp.dashboards[0]);
    }
  };
  useEffect(() => { load(); api('/api/palette').then(setPalette).catch(() => {}); }, []);
  useEffect(() => {
    const d = dashboards.find((x) => x.id === currentId);
    if (d) setConfig(JSON.parse(JSON.stringify(d)));
  }, [currentId, dashboards]);

  // one shared SSE for every live tile tag on this dashboard
  useEffect(() => {
    if (!config) return undefined;
    const tags = [...new Set(
      config.tiles.filter((t) => t.tag).map((t) => t.tag.split('.').pop()),
    )];
    if (esRef.current) esRef.current.close();
    if (!tags.length) return undefined;
    const es = new EventSource(`/api/sensors/live?tags=${tags.join(',')}`);
    es.onmessage = (ev) => {
      try {
        const m = JSON.parse(ev.data);
        if (m.type !== 'reading') return;
        setLive((prev) => ({
          ...prev,
          [`${m.device_id}.${m.tag_id}`]: {
            value: m.value, unit: m.unit, ts: Date.now(),
          },
        }));
      } catch { /* heartbeat */ }
    };
    esRef.current = es;
    return () => es.close();
  }, [config?.id, config?.tiles?.length]);

  const mutateTile = (id, fn) => {
    setConfig((c) => ({
      ...c,
      tiles: c.tiles.map((t) => (t.id === id ? fn(t) : t)).filter(Boolean),
    }));
  };
  const move = (id, dir) => {
    setConfig((c) => {
      const i = c.tiles.findIndex((t) => t.id === id);
      const j = i + dir;
      if (j < 0 || j >= c.tiles.length) return c;
      const tiles = [...c.tiles];
      [tiles[i], tiles[j]] = [tiles[j], tiles[i]];
      return { ...c, tiles };
    });
  };
  const resize = (id, dw, dh) =>
    mutateTile(id, (t) => ({
      ...t,
      layout: {
        ...t.layout,
        w: Math.max(2, Math.min(12, (t.layout.w || 3) + dw)),
        h: Math.max(1, Math.min(8, (t.layout.h || 2) + dh)),
      },
    }));

  const save = async () => {
    setErr('');
    try {
      await api(`/api/dashboards/${config.id}`, {
        method: 'PUT', body: { config },
      });
      setEdit(false);
      load();
    } catch (e) {
      setErr(e.detail || e.message);
    }
  };
  const createNew = async () => {
    const name = window.prompt('Dashboard name?');
    if (!name) return;
    const id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
    await api(`/api/dashboards/${id}`, {
      method: 'PUT', body: { config: { id, name, tiles: [] } },
    });
    await load();
    setCurrentId(id);
    setEdit(true);
  };
  const remove = async () => {
    if (!window.confirm(`Delete dashboard ${config.name}?`)) return;
    await api(`/api/dashboards/${config.id}`, { method: 'DELETE' });
    setCurrentId(null);
    setConfig(null);
    load();
  };

  if (!dashboards.length) {
    return (
      <div className="page">
        <h2>Dashboards</h2>
        <div className="micro">no dashboards yet</div>
        {!readOnly && (
          <button className="primary" style={{ marginTop: 12 }} onClick={createNew}>
            + New dashboard
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="page page-wide">
      <div className="row">
        <select value={currentId || ''} onChange={(e) => setCurrentId(e.target.value)}>
          {dashboards.map((d) => (
            <option key={d.id} value={d.id}>{d.name}</option>
          ))}
        </select>
        <span className="spacer" />
        {!readOnly && !edit && (
          <>
            <button className="ghost" onClick={() => setEdit(true)}>Edit</button>
            <button className="ghost" onClick={createNew}>+ New</button>
          </>
        )}
        {edit && (
          <>
            <button className="ghost danger" onClick={remove}>Delete dashboard</button>
            <button className="ghost" onClick={() => { setEdit(false); load(); }}>Cancel</button>
            <button className="primary" onClick={save}>Save</button>
          </>
        )}
      </div>
      {err && <div className="error">{err}</div>}
      {edit && <AddTileForm palette={palette} onAdd={(t) =>
        setConfig((c) => ({ ...c, tiles: [...c.tiles, t] }))} />}

      <div className="dash-grid">
        {config?.tiles.map((tile) => {
          const Comp = TILE_COMPONENTS[tile.type];
          return (
            <div
              key={tile.id}
              className="tile"
              style={{
                gridColumn: `span ${tile.layout?.w || 3}`,
                gridRow: `span ${tile.layout?.h || 2}`,
              }}
            >
              <div className="tile-head">
                <span className="micro">{tile.title || tile.tag || tile.type}</span>
                {edit && (
                  <span className="tile-tools">
                    <button onClick={() => move(tile.id, -1)}>←</button>
                    <button onClick={() => move(tile.id, 1)}>→</button>
                    <button onClick={() => resize(tile.id, -1, 0)}>w−</button>
                    <button onClick={() => resize(tile.id, 1, 0)}>w+</button>
                    <button onClick={() => resize(tile.id, 0, -1)}>h−</button>
                    <button onClick={() => resize(tile.id, 0, 1)}>h+</button>
                    <button className="danger" onClick={() => mutateTile(tile.id, () => null)}>×</button>
                  </span>
                )}
              </div>
              {Comp ? <Comp tile={tile} live={live} /> : <div className="micro">?</div>}
            </div>
          );
        })}
      </div>
    </div>
  );
}
