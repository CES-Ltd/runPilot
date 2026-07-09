import React, { useEffect, useState } from 'react';
import { api } from '../api.js';

const ROLES = ['viewer', 'operator', 'engineer', 'admin'];

export default function Users() {
  const [users, setUsers] = useState([]);
  const [form, setForm] = useState({ username: '', password: '', role: 'viewer' });
  const [err, setErr] = useState('');

  const load = async () => setUsers((await api('/api/users')).users);
  useEffect(() => { load(); }, []);

  const create = async () => {
    setErr('');
    try {
      await api('/api/users', { method: 'POST', body: form });
      setForm({ username: '', password: '', role: 'viewer' });
      load();
    } catch (e) {
      setErr(e.detail || e.message);
    }
  };
  const setRole = async (id, role) => {
    await api(`/api/users/${id}/role`, { method: 'PUT', body: { role } });
    load();
  };
  const del = async (id, name) => {
    if (!window.confirm(`Delete user ${name}?`)) return;
    try {
      await api(`/api/users/${id}`, { method: 'DELETE' });
      load();
    } catch (e) {
      setErr(e.detail || e.message);
    }
  };

  return (
    <div className="page">
      <h2>Users</h2>
      {err && <div className="error">{err}</div>}
      <table className="grid">
        <thead><tr><th>Username</th><th>Role</th><th>Last login</th><th /></tr></thead>
        <tbody>
          {users.map((u) => (
            <tr key={u.id}>
              <td>{u.username}</td>
              <td>
                <select value={u.role} onChange={(e) => setRole(u.id, e.target.value)}>
                  {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                </select>
              </td>
              <td className="micro">{u.last_login || '—'}</td>
              <td><button className="ghost danger" onClick={() => del(u.id, u.username)}>Delete</button></td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="panel" style={{ marginTop: 16, maxWidth: 460 }}>
        <h4 className="micro">Add user</h4>
        <div className="row">
          <input placeholder="username" value={form.username}
            onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <input type="password" placeholder="password (min 12)" value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })} />
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
            {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
          <button className="primary" onClick={create}>Create</button>
        </div>
      </div>
    </div>
  );
}
