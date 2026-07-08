import React, { useState } from 'react';
import { getSession, logout } from './api.js';
import Login from './components/Login.jsx';
import WorkflowList from './components/WorkflowList.jsx';
import Editor from './components/Editor.jsx';

export default function App() {
  const [session, setSessionState] = useState(getSession());
  // view: {name:'list'} | {name:'editor', id | null (new)}
  const [view, setView] = useState({ name: 'list' });

  if (!session) return <Login onLogin={setSessionState} />;
  const readOnly = session.role === 'viewer';

  return (
    <>
      <div className="topbar">
        <span className="brand">
          RUN<b>PILOT</b>
        </span>
        <span className="micro">workflow builder</span>
        <span className="spacer" />
        <span className="micro">
          {session.username} · {session.role}
        </span>
        {view.name === 'editor' && (
          <button className="ghost" onClick={() => setView({ name: 'list' })}>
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
      {view.name === 'list' ? (
        <WorkflowList
          readOnly={readOnly}
          onOpen={(id, draft) => setView({ name: 'editor', id, draft })}
        />
      ) : (
        <Editor
          workflowId={view.id}
          draft={view.draft}
          readOnly={readOnly}
          onBack={() => setView({ name: 'list' })}
        />
      )}
    </>
  );
}
