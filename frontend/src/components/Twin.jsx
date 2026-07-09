import React, { useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import { SparklineTile } from './tiles.jsx';

function Tree({ assets, currentId, onPick }) {
  const byParent = useMemo(() => {
    const m = {};
    assets.forEach((a) => {
      (m[a.parent_id || ''] = m[a.parent_id || ''] || []).push(a);
    });
    return m;
  }, [assets]);
  const render = (parentId, depth) =>
    (byParent[parentId] || []).map((a) => (
      <React.Fragment key={a.id}>
        <div
          className={`tree-node ${a.id === currentId ? 'active' : ''}`}
          style={{ paddingLeft: 10 + depth * 14 }}
          onClick={() => onPick(a.id)}
        >
          <span className="micro type">{a.asset_type}</span> {a.name}
        </div>
        {render(a.id, depth + 1)}
      </React.Fragment>
    ));
  return <div className="tree">{render('', 0)}</div>;
}

function healthColor(h) {
  if (h == null) return 'var(--muted)';
  if (h >= 80) return 'var(--green)';
  if (h >= 50) return 'var(--amber)';
  return 'var(--red)';
}

export default function Twin({ readOnly }) {
  const [assets, setAssets] = useState([]);
  const [currentId, setCurrentId] = useState(null);
  const [twin, setTwin] = useState(null);
  const [classes, setClasses] = useState([]);
  const [palette, setPalette] = useState(null);
  const [note, setNote] = useState('');
  const [proposal, setProposal] = useState(null);
  const [busy, setBusy] = useState(false);
  const [newBind, setNewBind] = useState({ tag: '', tag_class: 'other' });

  const loadAssets = async () => {
    const a = await api('/api/assets');
    setAssets(a);
    if (a.length && !currentId) setCurrentId(a[0].id);
  };
  useEffect(() => {
    loadAssets();
    api('/api/assets/bindings').then((r) => setClasses(r.classes)).catch(() => {});
    api('/api/palette').then(setPalette).catch(() => {});
  }, []);

  const loadTwin = async () => {
    if (!currentId) return;
    try {
      setTwin(await api(`/api/assets/${currentId}/twin`));
    } catch {
      setTwin(null);
    }
  };
  useEffect(() => {
    loadTwin();
    const t = setInterval(loadTwin, 5000);
    return () => clearInterval(t);
  }, [currentId]);

  const contextualize = async (apply) => {
    setBusy(true);
    setNote(apply ? 'applying…' : 'asking the AI to organize your tags…');
    try {
      const r = await api('/api/ai/contextualize', {
        method: 'POST', body: { apply },
      });
      if (apply) {
        setProposal(null);
        setNote(`applied: ${r.assets.length} assets, ${r.bindings.length} bindings`);
        loadAssets();
        loadTwin();
      } else {
        setProposal(r);
        setNote('');
      }
    } catch (e) {
      setNote(`✗ ${e.detail || e.message}`);
    } finally {
      setBusy(false);
    }
  };

  const saveBinding = async () => {
    if (!newBind.tag) return;
    const [device_id, ...rest] = newBind.tag.split('.');
    await api(`/api/assets/${currentId}/bindings`, {
      method: 'PUT',
      body: { bindings: [{ device_id, tag_name: rest.join('.'),
                           tag_class: newBind.tag_class }] },
    });
    setNewBind({ tag: '', tag_class: 'other' });
    loadTwin();
  };
  const dropBinding = async (b) => {
    await api(`/api/assets/bindings/${b.device_id}/${b.tag_name}`, {
      method: 'DELETE',
    });
    loadTwin();
  };
  const setClass = async (b, cls) => {
    await api(`/api/assets/${currentId}/bindings`, {
      method: 'PUT',
      body: { bindings: [{ device_id: b.device_id, tag_name: b.tag_name,
                           tag_class: cls, params: b.params }] },
    });
    loadTwin();
  };

  const allTags = useMemo(
    () => (palette?.devices || []).flatMap((d) =>
      d.tags.map((t) => `${d.id}.${t.name}`)),
    [palette],
  );
  const kpiMap = Object.fromEntries(
    (twin?.kpis || []).map((k) => [k.kpi, k.value]),
  );

  return (
    <div className="page page-wide twin-page">
      <div className="twin-cols">
        <div>
          <div className="row">
            <h2>Assets</h2>
            <span className="spacer" />
            {!readOnly && (
              <button className="ghost" onClick={() => contextualize(false)}
                disabled={busy}>
                ✨ AI contextualize
              </button>
            )}
          </div>
          {note && <div className="note">{note}</div>}
          {proposal && (
            <div className="panel proposal">
              <div className="micro">
                AI proposes {proposal.assets.length} assets and{' '}
                {proposal.bindings.length} bindings:
              </div>
              <ul className="micro">
                {proposal.assets.slice(0, 8).map((a) => (
                  <li key={a.id}>{a.asset_type}: {a.name}</li>
                ))}
                {proposal.bindings.slice(0, 8).map((b, i) => (
                  <li key={i}>{b.device_id}.{b.tag_name} → {b.asset_id} ({b.tag_class})</li>
                ))}
              </ul>
              <div className="row">
                <button className="primary" onClick={() => contextualize(true)}
                  disabled={busy}>Apply</button>
                <button className="ghost" onClick={() => setProposal(null)}>
                  Dismiss
                </button>
              </div>
            </div>
          )}
          <Tree assets={assets} currentId={currentId} onPick={setCurrentId} />
        </div>

        <div>
          {twin && (
            <>
              <div className="row">
                <h2>{twin.asset.name}</h2>
                {twin.health != null && (
                  <span className="health-badge"
                    style={{ borderColor: healthColor(twin.health),
                             color: healthColor(twin.health) }}>
                    health {Math.round(twin.health)}
                  </span>
                )}
              </div>

              {twin.kpis.length > 0 && (
                <div className="kpis" style={{ marginTop: 8 }}>
                  {['oee', 'oee_availability', 'oee_quality', 'power_avg',
                    'energy_kwh_1h', 'cpk'].filter((k) => kpiMap[k] != null)
                    .map((k) => (
                      <div className="kpi" key={k}>
                        <span className="micro">{k}</span>
                        <b>{k.startsWith('oee')
                          ? `${(kpiMap[k] * 100).toFixed(1)}%`
                          : kpiMap[k]}</b>
                      </div>
                    ))}
                </div>
              )}

              <h4 className="micro" style={{ marginTop: 14 }}>Live values</h4>
              <table className="grid"><tbody>
                {Object.entries(twin.live).map(([tag, v]) => (
                  <tr key={tag}>
                    <td>{tag}</td>
                    <td><b>{Number(v.value).toLocaleString(undefined,
                      { maximumFractionDigits: 2 })}</b> {v.unit}</td>
                    <td className="micro">{v.tag_class}</td>
                    <td className="micro">{v.quality}</td>
                  </tr>
                ))}
                {Object.keys(twin.live).length === 0 && (
                  <tr><td className="micro">
                    no live bound values — bind tags below
                  </td></tr>
                )}
              </tbody></table>

              {twin.asset.asset_type === 'equipment' && !readOnly && (
                <>
                  <h4 className="micro" style={{ marginTop: 14 }}>
                    Andon — report downtime
                  </h4>
                  <div className="row andon">
                    {['Jam', 'Changeover', 'Material', 'Break',
                      'Maintenance', 'Other'].map((reason) => (
                      <button key={reason} className="ghost"
                        onClick={async () => {
                          await api('/api/downtime', {
                            method: 'POST',
                            body: {
                              equipment_id: twin.asset.id,
                              category: reason === 'Changeover' || reason === 'Break'
                                ? 'planned' : 'unplanned',
                              subcategory: reason.toLowerCase(),
                              reason,
                            },
                          });
                          setNote(`downtime started: ${reason}`);
                        }}>
                        {reason}
                      </button>
                    ))}
                  </div>
                </>
              )}

              {twin.alarms.length > 0 && (
                <>
                  <h4 className="micro" style={{ marginTop: 14 }}>Alarms</h4>
                  {twin.alarms.map((a) => (
                    <div key={a.id} className={`alarm-row sev-${a.severity}`}>
                      <span className="micro sev">{a.severity}</span>
                      <span className="micro">{a.tag_id}</span>
                      <span className="micro msg">{a.message}</span>
                    </div>
                  ))}
                </>
              )}

              <h4 className="micro" style={{ marginTop: 14 }}>Tag bindings</h4>
              <table className="grid"><tbody>
                {twin.bindings.map((b) => (
                  <tr key={`${b.device_id}.${b.tag_name}`}>
                    <td>{b.device_id}.{b.tag_name}</td>
                    <td>
                      <select value={b.tag_class} disabled={readOnly}
                        onChange={(e) => setClass(b, e.target.value)}>
                        {classes.map((c) => <option key={c}>{c}</option>)}
                      </select>
                    </td>
                    <td>{!readOnly && (
                      <button className="ghost danger"
                        onClick={() => dropBinding(b)}>×</button>
                    )}</td>
                  </tr>
                ))}
              </tbody></table>
              {!readOnly && (
                <div className="row" style={{ marginTop: 6 }}>
                  <select value={newBind.tag}
                    onChange={(e) => setNewBind({ ...newBind, tag: e.target.value })}>
                    <option value="">bind a tag…</option>
                    {allTags.map((t) => <option key={t}>{t}</option>)}
                  </select>
                  <select value={newBind.tag_class}
                    onChange={(e) =>
                      setNewBind({ ...newBind, tag_class: e.target.value })}>
                    {classes.map((c) => <option key={c}>{c}</option>)}
                  </select>
                  <button className="ghost" onClick={saveBinding}
                    disabled={!newBind.tag}>+ bind</button>
                </div>
              )}

              {twin.bindings.slice(0, 2).map((b) => (
                <div key={b.tag_name} style={{ marginTop: 10 }}>
                  <span className="micro">{b.tag_name} (1h)</span>
                  <div className="tile" style={{ height: 90 }}>
                    <SparklineTile tile={{
                      tag: `${b.device_id}.${b.tag_name}`,
                      params: { window_m: 60 },
                    }} />
                  </div>
                </div>
              ))}
            </>
          )}
          {!twin && <div className="micro">select an asset</div>}
        </div>
      </div>
    </div>
  );
}
