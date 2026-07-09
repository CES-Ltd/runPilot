import React, { useEffect, useRef, useState } from 'react';
import { api } from '../api.js';

export default function StatusBar({
  workflowId, sourceTags, onDeploy, onFixWiring, savedAt,
}) {
  const [status, setStatus] = useState({});
  const [lastReading, setLastReading] = useState(null);
  const esRef = useRef(null);

  // poll deploy status every 5s while a saved workflow is open
  useEffect(() => {
    if (!workflowId) return undefined;
    let alive = true;
    async function tick() {
      try {
        const wf = await api(`/api/workflows/${workflowId}`);
        if (alive) setStatus(wf.status || {});
      } catch {
        /* transient */
      }
    }
    tick();
    const t = setInterval(tick, 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [workflowId]);

  // live tag ticker via SSE (cookie auth — set at login)
  useEffect(() => {
    if (!sourceTags?.length) return undefined;
    const es = new EventSource(
      `/api/sensors/live?tags=${encodeURIComponent(sourceTags.join(','))}`,
    );
    es.onmessage = (e) => {
      try {
        const data = JSON.parse(e.data);
        if (data.type === 'reading') setLastReading(data);
      } catch {
        /* ignore */
      }
    };
    esRef.current = es;
    return () => es.close();
  }, [JSON.stringify(sourceTags)]);

  return (
    <div className="statusbar">
      {onDeploy && (
        <button className="primary" onClick={onDeploy}>
          Deploy
        </button>
      )}
      {onFixWiring && (
        <button className="ghost" onClick={onFixWiring}>
          Fix wiring
        </button>
      )}
      <span>
        run <b>{status.running ? 'yes' : 'no'}</b>
      </span>
      <span>
        in <b>{status.readings_in ?? '—'}</b> / out{' '}
        <b>{status.readings_out ?? '—'}</b>
      </span>
      <span>
        alarms <b>{status.alarms_raised ?? '—'}</b>
      </span>
      {status.last_error && <span className="err">ERR {status.last_error}</span>}
      {savedAt && (
        <span className="saved">
          ✓ draft saved {new Date(savedAt).toLocaleTimeString()}
        </span>
      )}
      {lastReading && (
        <span>
          live {lastReading.tag_id} = <b>{Number(lastReading.value).toFixed(2)}</b>
          {lastReading.unit}
        </span>
      )}
    </div>
  );
}
