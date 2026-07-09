"""SQLite layer — assets, alarms, production data."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from runpilot.config.schema import WorkflowConfig
from runpilot.models.asset import Asset

_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    parent_id TEXT REFERENCES assets(id),
    asset_type TEXT NOT NULL,
    isa95_level INTEGER NOT NULL,
    name TEXT NOT NULL,
    metadata TEXT DEFAULT '{}',
    criticality TEXT DEFAULT 'medium',
    status TEXT DEFAULT 'active',
    config_hash TEXT
);

CREATE INDEX IF NOT EXISTS idx_assets_parent ON assets(parent_id);

CREATE TABLE IF NOT EXISTS alarms (
    id TEXT PRIMARY KEY,
    tag_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    message TEXT NOT NULL,
    trigger_value REAL,
    threshold REAL,
    state TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    acknowledged_at TEXT,
    cleared_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_alarms_state ON alarms(state);

CREATE TABLE IF NOT EXISTS production_runs (
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    product TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT,
    target_count INTEGER DEFAULT 0,
    good_count INTEGER DEFAULT 0,
    reject_count INTEGER DEFAULT 0,
    planned_downtime_s REAL DEFAULT 0,
    unplanned_downtime_s REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS downtime_events (
    id TEXT PRIMARY KEY,
    equipment_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT,
    category TEXT NOT NULL,
    subcategory TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    shift_id TEXT
);

CREATE TABLE IF NOT EXISTS shifts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- WorkflowConfig JSON (source of truth)
    ui TEXT DEFAULT '{}',      -- canvas node positions
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- DeviceConfig JSON (source of truth)
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connectors (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- ConnectorConfig JSON (source of truth)
    updated_at TEXT NOT NULL
);

-- Plant log: technician forum + ticket capture (low-friction work records)
CREATE TABLE IF NOT EXISTS plant_log (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    asset_id TEXT,
    category TEXT NOT NULL DEFAULT 'note',   -- issue|fix|note|question
    status TEXT NOT NULL DEFAULT 'open',      -- open|resolved
    tags TEXT NOT NULL DEFAULT '[]',
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plant_log_asset ON plant_log(asset_id);
CREATE INDEX IF NOT EXISTS idx_plant_log_status ON plant_log(status);

CREATE TABLE IF NOT EXISTS plant_log_comments (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL REFERENCES plant_log(id) ON DELETE CASCADE,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plant_log_comments ON plant_log_comments(entry_id);

CREATE TABLE IF NOT EXISTS llm_providers (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- LLMProviderEndpoint JSON incl. api_key
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS code_modules (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- CodeModule JSON (code + notebook cells)
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    key TEXT PRIMARY KEY,      -- e.g. wf-<id> / nb-<module>
    kind TEXT NOT NULL,        -- 'workflow' | 'notebook'
    name TEXT DEFAULT '',
    data TEXT NOT NULL,        -- opaque JSON checkpoint (canvas / cells)
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_kind ON drafts(kind);

CREATE TABLE IF NOT EXISTS dashboards (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL,      -- DashboardConfig JSON (source of truth)
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_tag_bindings (
    asset_id  TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    tag_name  TEXT NOT NULL,
    tag_class TEXT NOT NULL DEFAULT 'other',
    params    TEXT DEFAULT '{}',
    PRIMARY KEY (device_id, tag_name)
);

CREATE INDEX IF NOT EXISTS idx_bindings_asset ON asset_tag_bindings(asset_id);
"""


class AssetDB:
    """SQLite-backed asset registry."""

    def __init__(self, db_path: str | Path = "data/assets.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()
        # llm_providers may hold API keys — same posture as auth.db
        import os

        try:
            os.chmod(self.db_path, 0o600)
        except OSError:  # e.g. exotic filesystems; not fatal
            pass

    def _migrate(self) -> None:
        """Column-level twin of CREATE TABLE IF NOT EXISTS: idempotent
        try-ALTER for columns added after a table shipped."""
        assert self._conn is not None
        for ddl in (
            "ALTER TABLE alarms ADD COLUMN shelved_until TEXT",
            "ALTER TABLE alarms ADD COLUMN escalated_at TEXT",
        ):
            try:
                self._conn.execute(ddl)
            except sqlite3.OperationalError:
                pass  # column already exists

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if not self._conn:
            self.connect()
        assert self._conn is not None
        return self._conn

    def create_asset(self, asset: Asset) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO assets "
            "(id, parent_id, asset_type, isa95_level, name, "
            "metadata, criticality, status, config_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset.id,
                asset.parent_id,
                asset.asset_type.value,
                asset.isa95_level,
                asset.name,
                json.dumps(asset.metadata),
                asset.criticality.value,
                asset.status.value,
                asset.config_hash,
            ),
        )
        self.conn.commit()

    def get_asset(self, asset_id: str) -> Asset | None:
        row = self.conn.execute(
            "SELECT * FROM assets WHERE id = ?", (asset_id,)
        ).fetchone()
        return self._row_to_asset(row) if row else None

    def get_children(self, parent_id: str) -> list[Asset]:
        rows = self.conn.execute(
            "SELECT * FROM assets WHERE parent_id = ?", (parent_id,)
        ).fetchall()
        return [self._row_to_asset(r) for r in rows]

    def get_path(self, asset_id: str) -> list[Asset]:
        """Return path from root to asset using recursive CTE."""
        rows = self.conn.execute(
            """
            WITH RECURSIVE ancestors(id, parent_id, asset_type,
                isa95_level, name, metadata, criticality,
                status, config_hash, depth) AS (
                SELECT *, 0 FROM assets WHERE id = ?
                UNION ALL
                SELECT a.*, ancestors.depth + 1
                FROM assets a
                JOIN ancestors ON a.id = ancestors.parent_id
            )
            SELECT id, parent_id, asset_type, isa95_level, name,
                   metadata, criticality, status, config_hash
            FROM ancestors ORDER BY depth DESC
            """,
            (asset_id,),
        ).fetchall()
        return [self._row_to_asset(r) for r in rows]

    def list_all(self) -> list[Asset]:
        rows = self.conn.execute("SELECT * FROM assets").fetchall()
        return [self._row_to_asset(r) for r in rows]

    def delete_asset(self, asset_id: str) -> None:
        self.conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
        self.conn.commit()

    # ── Workflows ─────────────────────────────────────────────────

    def list_workflows(self) -> list[tuple[WorkflowConfig, dict[str, Any]]]:
        rows = self.conn.execute(
            "SELECT config, ui FROM workflows ORDER BY id"
        ).fetchall()
        return [
            (WorkflowConfig.model_validate_json(r["config"]),
             json.loads(r["ui"] or "{}"))
            for r in rows
        ]

    def get_workflow(
        self, workflow_id: str
    ) -> tuple[WorkflowConfig, dict[str, Any]] | None:
        row = self.conn.execute(
            "SELECT config, ui FROM workflows WHERE id = ?", (workflow_id,)
        ).fetchone()
        if not row:
            return None
        return (
            WorkflowConfig.model_validate_json(row["config"]),
            json.loads(row["ui"] or "{}"),
        )

    def save_workflow(
        self, config: WorkflowConfig, ui: dict[str, Any] | None = None
    ) -> None:
        from datetime import datetime, timezone

        self.conn.execute(
            "INSERT INTO workflows (id, config, ui, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET config = excluded.config, "
            "ui = excluded.ui, updated_at = excluded.updated_at",
            (
                config.id,
                config.model_dump_json(),
                json.dumps(ui or {}),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self.conn.commit()

    def delete_workflow(self, workflow_id: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM workflows WHERE id = ?", (workflow_id,)
        )
        self.conn.commit()
        return cur.rowcount > 0

    # ── Devices & connectors (browser-managed config) ────────────────

    def _list_configs(self, table: str, model: type) -> list[Any]:
        rows = self.conn.execute(
            f"SELECT config FROM {table} ORDER BY id"  # noqa: S608
        ).fetchall()
        return [model.model_validate_json(r["config"]) for r in rows]

    def _save_config(self, table: str, cfg: Any) -> None:
        from datetime import datetime, timezone

        self.conn.execute(
            f"INSERT INTO {table} (id, config, updated_at) "  # noqa: S608
            "VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET config = excluded.config, "
            "updated_at = excluded.updated_at",
            (cfg.id, cfg.model_dump_json(),
             datetime.now(timezone.utc).isoformat()),
        )
        self.conn.commit()

    def _delete_config(self, table: str, cfg_id: str) -> bool:
        cur = self.conn.execute(
            f"DELETE FROM {table} WHERE id = ?", (cfg_id,)  # noqa: S608
        )
        self.conn.commit()
        return cur.rowcount > 0

    def list_devices(self) -> list[Any]:
        from runpilot.config.schema import DeviceConfig

        return self._list_configs("devices", DeviceConfig)

    def save_device(self, cfg: Any) -> None:
        self._save_config("devices", cfg)

    def delete_device(self, device_id: str) -> bool:
        return self._delete_config("devices", device_id)

    def list_connectors(self) -> list[Any]:
        from runpilot.config.schema import ConnectorConfig

        return self._list_configs("connectors", ConnectorConfig)

    def save_connector(self, cfg: Any) -> None:
        self._save_config("connectors", cfg)

    def delete_connector(self, connector_id: str) -> bool:
        return self._delete_config("connectors", connector_id)

    def list_llm_providers(self) -> list[Any]:
        """UI-added LLM endpoints. Explicit (de)serialization: SecretStr
        masks in model_dump_json, so the key is written verbatim here and
        reconstructed on load — never reuse _save_config for these rows."""
        from runpilot.config.schema import LLMProviderEndpoint

        rows = self.conn.execute(
            "SELECT config FROM llm_providers ORDER BY id"
        ).fetchall()
        return [
            LLMProviderEndpoint.model_validate(json.loads(r["config"]))
            for r in rows
        ]

    def save_llm_provider(self, ep: Any) -> None:
        from datetime import datetime, timezone

        data = ep.model_dump(mode="json")
        data["api_key"] = (
            ep.api_key.get_secret_value() if ep.api_key is not None else None
        )
        self.conn.execute(
            "INSERT INTO llm_providers (id, config, updated_at) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET config = excluded.config, "
            "updated_at = excluded.updated_at",
            (ep.id, json.dumps(data),
             datetime.now(timezone.utc).isoformat()),
        )
        self.conn.commit()

    def delete_llm_provider(self, provider_id: str) -> bool:
        return self._delete_config("llm_providers", provider_id)

    # ── Drafts (auto-save checkpoints for workflows + notebooks) ──────

    def list_drafts(self, kind: str | None = None) -> list[dict[str, Any]]:
        if kind:
            rows = self.conn.execute(
                "SELECT key, kind, name, updated_at FROM drafts "
                "WHERE kind = ? ORDER BY updated_at DESC", (kind,)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT key, kind, name, updated_at FROM drafts "
                "ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_draft(self, key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT key, kind, name, data, updated_at FROM drafts WHERE key = ?",
            (key,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["data"] = json.loads(d["data"])
        return d

    def save_draft(
        self, key: str, kind: str, name: str, data: Any
    ) -> str:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO drafts (key, kind, name, data, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, "
            "name = excluded.name, data = excluded.data, "
            "updated_at = excluded.updated_at",
            (key, kind, name, json.dumps(data), now),
        )
        self.conn.commit()
        return now

    def delete_draft(self, key: str) -> bool:
        cur = self.conn.execute("DELETE FROM drafts WHERE key = ?", (key,))
        self.conn.commit()
        return cur.rowcount > 0

    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ── Plant log: technician forum + tickets ────────────────────────

    @staticmethod
    def _row_to_entry(row: Any, comment_count: int = 0) -> dict[str, Any]:
        d = dict(row)
        d["tags"] = json.loads(d.get("tags") or "[]")
        d["comment_count"] = comment_count
        return d

    def list_log_entries(
        self,
        asset_id: str | None = None,
        status: str | None = None,
        category: str | None = None,
        query: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if asset_id:
            clauses.append("e.asset_id = ?")
            params.append(asset_id)
        if status:
            clauses.append("e.status = ?")
            params.append(status)
        if category:
            clauses.append("e.category = ?")
            params.append(category)
        if query:
            # match every word in the query (title OR body), so "capper
            # bearing" finds "Capper turret bearing replaced"
            for term in query.split()[:8]:
                clauses.append("(e.title LIKE ? OR e.body LIKE ?)")
                params += [f"%{term}%", f"%{term}%"]
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self.conn.execute(
            "SELECT e.*, "  # noqa: S608 — clauses are static, values bound
            "(SELECT COUNT(*) FROM plant_log_comments c "
            " WHERE c.entry_id = e.id) AS comment_count "
            f"FROM plant_log e{where} ORDER BY e.updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [
            self._row_to_entry(r, r["comment_count"]) for r in rows
        ]

    def get_log_entry(self, entry_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM plant_log WHERE id = ?", (entry_id,)
        ).fetchone()
        if not row:
            return None
        entry = self._row_to_entry(row)
        comments = self.conn.execute(
            "SELECT * FROM plant_log_comments WHERE entry_id = ? "
            "ORDER BY created_at", (entry_id,)
        ).fetchall()
        entry["comments"] = [dict(c) for c in comments]
        return entry

    def create_log_entry(self, entry: dict[str, Any]) -> str:
        import uuid
        from datetime import datetime, timezone

        eid = entry.get("id") or f"log-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO plant_log (id, title, body, asset_id, category, "
            "status, tags, author, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eid, entry["title"], entry.get("body", ""), entry.get("asset_id"),
             entry.get("category", "note"), entry.get("status", "open"),
             json.dumps(entry.get("tags", [])), entry["author"], now, now),
        )
        self.conn.commit()
        return eid

    def update_log_entry(self, entry_id: str, fields: dict[str, Any]) -> bool:
        from datetime import datetime, timezone

        allowed = {"title", "body", "asset_id", "category", "status", "tags"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ?")
            params.append(json.dumps(v) if k == "tags" else v)
        if not sets:
            return False
        sets.append("updated_at = ?")
        params.append(datetime.now(timezone.utc).isoformat())
        params.append(entry_id)
        cur = self.conn.execute(
            f"UPDATE plant_log SET {', '.join(sets)} WHERE id = ?",  # noqa: S608
            params,
        )
        self.conn.commit()
        return cur.rowcount > 0

    def delete_log_entry(self, entry_id: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM plant_log WHERE id = ?", (entry_id,)
        )
        self.conn.execute(
            "DELETE FROM plant_log_comments WHERE entry_id = ?", (entry_id,)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def add_log_comment(
        self, entry_id: str, author: str, body: str
    ) -> dict[str, Any]:
        import uuid
        from datetime import datetime, timezone

        cid = f"c-{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT INTO plant_log_comments (id, entry_id, author, body, "
            "created_at) VALUES (?, ?, ?, ?, ?)",
            (cid, entry_id, author, body, now),
        )
        # bump the entry so it resurfaces in the recent list
        self.conn.execute(
            "UPDATE plant_log SET updated_at = ? WHERE id = ?", (now, entry_id)
        )
        self.conn.commit()
        return {"id": cid, "entry_id": entry_id, "author": author,
                "body": body, "created_at": now}

    def list_code_modules(self) -> list[Any]:
        from runpilot.config.schema import CodeModule

        return self._list_configs("code_modules", CodeModule)

    def get_code_module(self, module_id: str) -> Any | None:
        from runpilot.config.schema import CodeModule

        row = self.conn.execute(
            "SELECT config FROM code_modules WHERE id = ?", (module_id,)
        ).fetchone()
        return CodeModule.model_validate_json(row["config"]) if row else None

    def save_code_module(self, cfg: Any) -> None:
        self._save_config("code_modules", cfg)

    def delete_code_module(self, module_id: str) -> bool:
        return self._delete_config("code_modules", module_id)

    def list_dashboards(self) -> list[Any]:
        from runpilot.config.schema import DashboardConfig

        return self._list_configs("dashboards", DashboardConfig)

    def save_dashboard(self, cfg: Any) -> None:
        self._save_config("dashboards", cfg)

    def delete_dashboard(self, dashboard_id: str) -> bool:
        return self._delete_config("dashboards", dashboard_id)

    # ── Asset-tag bindings (UNS / KPI layer) ─────────────────────────

    def list_bindings(self, asset_id: str | None = None) -> list[Any]:
        from runpilot.models.asset import TagBinding

        sql = "SELECT * FROM asset_tag_bindings"
        params: tuple = ()
        if asset_id:
            sql += " WHERE asset_id = ?"
            params = (asset_id,)
        rows = self.conn.execute(sql, params).fetchall()
        return [
            TagBinding(
                asset_id=r["asset_id"], device_id=r["device_id"],
                tag_name=r["tag_name"], tag_class=r["tag_class"],
                params=json.loads(r["params"] or "{}"),
            )
            for r in rows
        ]

    def save_binding(self, b: Any) -> None:
        self.conn.execute(
            "INSERT INTO asset_tag_bindings "
            "(asset_id, device_id, tag_name, tag_class, params) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(device_id, tag_name) DO UPDATE SET "
            "asset_id = excluded.asset_id, tag_class = excluded.tag_class, "
            "params = excluded.params",
            (b.asset_id, b.device_id, b.tag_name, b.tag_class.value,
             json.dumps(b.params)),
        )
        self.conn.commit()

    def delete_binding(self, device_id: str, tag_name: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM asset_tag_bindings WHERE device_id = ? "
            "AND tag_name = ?",
            (device_id, tag_name),
        )
        self.conn.commit()
        return cur.rowcount > 0

    @staticmethod
    def _row_to_asset(row: Any) -> Asset:
        return Asset(
            id=row["id"],
            parent_id=row["parent_id"],
            asset_type=row["asset_type"],
            name=row["name"],
            metadata=json.loads(row["metadata"]),
            criticality=row["criticality"],
            status=row["status"],
            config_hash=row["config_hash"],
        )
