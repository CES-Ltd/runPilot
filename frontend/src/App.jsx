import React, { useState } from 'react';
import { getSession, logout } from './api.js';
import Login from './components/Login.jsx';
import WorkflowList from './components/WorkflowList.jsx';
import Editor from './components/Editor.jsx';
import Devices from './components/Devices.jsx';
import Users from './components/Users.jsx';
import System from './components/System.jsx';
import Dashboard from './components/Dashboard.jsx';
import Twin from './components/Twin.jsx';
import Alarms from './components/Alarms.jsx';
import Kiosk from './components/Kiosk.jsx';
import Knowledge from './components/Knowledge.jsx';

const NAV = [
  { key: 'dashboards', label: 'Dashboards' },
  { key: 'assets', label: 'Assets' },
  { key: 'alarms', label: 'Alarms' },
  { key: 'knowledge', label: 'Knowledge' },
  { key: 'workflows', label: 'Workflows' },
  { key: 'devices', label: 'Devices' },
  { key: 'users', label: 'Users', adminOnly: true },
  { key: 'system', label: 'System' },
];

export default function App() {
  const [session, setSessionState] = useState(getSession());
  // view: {name:<nav key>} | {name:'editor', id}
  const [view, setView] = useState({ name: 'dashboards' });

  if (!session) return <Login onLogin={setSessionState} />;
  const readOnly = session.role === 'viewer';
  if (view.name === 'kiosk' ||
      new URLSearchParams(window.location.search).get('kiosk') === '1') {
    return <Kiosk onExit={() => {
      window.history.replaceState(null, '', window.location.pathname);
      setView({ name: 'dashboards' });
    }} />;
  }
  const section = view.name === 'editor' ? 'workflows' : view.name;

  return (
    <>
      <div className="topbar">
        <span className="brand">
          RUN<b>PILOT</b>
        </span>
        <nav className="nav">
          {NAV.filter((n) => !n.adminOnly || session.role === 'admin').map(
            (n) => (
              <button
                key={n.key}
                className={`navlink ${section === n.key ? 'active' : ''}`}
                onClick={() => setView({ name: n.key })}
              >
                {n.label}
              </button>
            ),
          )}
        </nav>
        <span className="spacer" />
        <button className="ghost" onClick={() => setView({ name: 'kiosk' })}>
          Kiosk
        </button>
        <span className="micro">
          {session.username} · {session.role}
        </span>
        {view.name === 'editor' && (
          <button
            className="ghost"
            onClick={() => setView({ name: 'workflows' })}
          >
            ← Workflows
          </button>
        )}
        <button
          className="ghost"
          onClick={async () => {
            await logout().catch(() => {});
            setSessionState(null);
          }}
        >
          Logout
        </button>
      </div>
      {view.name === 'workflows' && (
        <WorkflowList
          readOnly={readOnly}
          onOpen={(id, draft, resume) =>
            setView({ name: 'editor', id, draft, resume })}
        />
      )}
      {view.name === 'editor' && (
        <Editor
          key={view.resume?.key || view.id || 'new'}
          workflowId={view.id}
          draft={view.draft}
          resume={view.resume}
          readOnly={readOnly}
          onBack={() => setView({ name: 'workflows' })}
        />
      )}
      {view.name === 'dashboards' && <Dashboard readOnly={readOnly} />}
      {view.name === 'assets' && <Twin readOnly={readOnly} />}
      {view.name === 'alarms' && <Alarms readOnly={readOnly} />}
      {view.name === 'devices' && <Devices readOnly={readOnly} />}
      {view.name === 'users' && <Users />}
      {view.name === 'knowledge' && <Knowledge />}
      {view.name === 'system' && <System />}
    </>
  );
}
