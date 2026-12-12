"""Persistent swarm records."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from .assignments import Agent


class Records:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS agents (id TEXT PRIMARY KEY, data TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS assignments ("
            "run_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, root_run_id TEXT NOT NULL, "
            "data TEXT NOT NULL);"
            "CREATE INDEX IF NOT EXISTS runs_by_mission ON assignments(root_run_id);"
            "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, data TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS shared "
            "(key TEXT PRIMARY KEY, text TEXT NOT NULL, owner TEXT NOT NULL, "
            "revision INTEGER, run_id TEXT);"
            "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE INDEX IF NOT EXISTS events_by_run_and_kind ON events "
            "(json_extract(data, '$.payload.run_id'), json_extract(data, '$.kind'), id);"
            "CREATE INDEX IF NOT EXISTS events_by_mission ON events "
            "(json_extract(data, '$.payload.root_run_id'), id) "
            "WHERE json_extract(data, '$.payload.root_run_id') IS NOT NULL;"
            "CREATE INDEX IF NOT EXISTS events_without_mission ON events "
            "(json_extract(data, '$.payload.run_id'), id) "
            "WHERE json_extract(data, '$.payload.root_run_id') IS NULL;"
            "CREATE INDEX IF NOT EXISTS assignment_events ON events "
            "(json_extract(data, '$.payload.root_run_id'), id) "
            "WHERE json_extract(data, '$.kind') IN ('agent.task','agent.finished','agent.cancel');"
        )
        # Existing notes keep their text and ownership. Their run is unknown.
        if "run_id" not in {row["name"] for row in self.db.execute("PRAGMA table_info(shared)")}:
            with self.db:
                self.db.execute("ALTER TABLE shared ADD COLUMN run_id TEXT")

        try:
            self._split_saved_agents()
        except Exception:
            self.db.close()
            raise

    def _split_saved_agents(self) -> None:
        """Separate existing assignments in one transaction. Keep event history intact."""
        with self.db:
            rows = self.db.execute(
                "SELECT id, data FROM agents WHERE json_type(data, '$.current_run_id') IS NULL"
            ).fetchall()
            for key, data in rows:
                agent = Agent.from_snapshot(json.loads(data))
                if agent.id != key:
                    raise ValueError("Saved agent identity is inconsistent. Inspect the records.")
                run = agent.current
                if run_id := run.get("run_id"):
                    if parent := run.get("parent"):
                        links = self.db.execute(
                            "SELECT DISTINCT json_extract(data, '$.payload.run_id') FROM events "
                            "WHERE json_extract(data, '$.kind')='team.assigned' "
                            "AND json_extract(data, '$.agent_id')=? "
                            "AND json_extract(data, '$.payload.target_run_id')=?",
                            (parent, run_id),
                        ).fetchall()
                        if len(links) != 1 or not links[0][0] or not run.get("root_run_id"):
                            raise ValueError(f"Inspect the parent assignment for {run_id}.")
                        run["parent_run_id"] = links[0][0]
                    run["root_run_id"] = run.get("root_run_id") or run_id
                self._save_agent(agent)

    def _save_agent(self, agent: Agent) -> None:
        run = agent.current
        run_id = run.get("run_id")
        identity = {**agent.identity(), "current_run_id": run_id}
        if run_id:
            changed = self.db.execute(
                "INSERT INTO assignments VALUES (?,?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET data=excluded.data "
                "WHERE agent_id=excluded.agent_id AND root_run_id=excluded.root_run_id",
                (run_id, agent.id, run["root_run_id"], json.dumps(run)),
            )
            if not changed.rowcount:
                raise ValueError(f"Inspect conflicting assignment ownership for {run_id}.")
        else:
            identity["idle"] = run
        self.db.execute(
            "INSERT INTO agents VALUES (?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            (agent.id, json.dumps(identity)),
        )

    def save_agent(self, agent: Agent) -> None:
        with self.db:
            self._save_agent(agent)

    def assignment(self, run_id: str) -> dict[str, Any]:
        row = self.db.execute(
            "SELECT agent_id,root_run_id,data FROM assignments WHERE run_id=?", (run_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"Inspect missing assignment {run_id}.")
        run = json.loads(row["data"])
        if run["run_id"] != run_id or run["root_run_id"] != row["root_run_id"]:
            raise ValueError(f"Inspect inconsistent assignment {run_id}.")
        return {**run, "agent_id": row["agent_id"]}

    def agents(self) -> list[Agent]:
        agents = []
        for key, data in self.db.execute("SELECT id,data FROM agents"):
            identity = json.loads(data)
            if identity["id"] != key:
                raise ValueError(f"Inspect saved agent {key}.")
            if run_id := identity.pop("current_run_id"):
                current = self.assignment(run_id)
                if current.pop("agent_id") != key:
                    raise ValueError(f"Inspect the owner of assignment {run_id}.")
            else:
                current = identity.pop("idle")
            agents.append(Agent(current=current, **identity))
        return agents

    def mission_runs(self, root: str) -> set[str]:
        rows = self.db.execute("SELECT run_id FROM assignments WHERE root_run_id=?", (root,))
        runs = {row[0] for row in rows}
        # Assignment events also cover older workers that had already moved to another task.
        runs.update(
            event["payload"]["run_id"]
            for event in self.assignments(root)
            if event["kind"] == "agent.task"
        )
        return runs

    def event(self, record: dict[str, Any]) -> dict[str, Any]:
        with self.db:
            cursor = self.db.execute("INSERT INTO events(data) VALUES(?)", (json.dumps(record),))
        return {**record, "id": cursor.lastrowid}

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT id,data FROM events ORDER BY id DESC LIMIT ?", (limit,))
        return [{**json.loads(row[1]), "id": row[0]} for row in reversed(list(rows))]

    def run_events(
        self, run_id: str, kinds: tuple[str, ...], limit: int = 30
    ) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in kinds)
        rows = self.db.execute(
            "SELECT id,data FROM events WHERE json_extract(data, '$.payload.run_id') = ? "
            f"AND json_extract(data, '$.kind') IN ({placeholders}) ORDER BY id DESC LIMIT ?",
            (run_id, *kinds, limit),
        )
        return [{**json.loads(row[1]), "id": row[0]} for row in rows]

    def assignments(self, root_id: str | None) -> list[dict[str, Any]]:
        where = "json_extract(data, '$.kind') IN ('agent.task','agent.finished','agent.cancel')"
        where += " AND json_extract(data, '$.payload.root_run_id') IS NOT NULL"
        if root_id is not None:
            where += " AND json_extract(data, '$.payload.root_run_id') = ?"
        rows = self.db.execute(
            f"SELECT data FROM events WHERE {where} "
            "ORDER BY json_extract(data, '$.payload.root_run_id'), id",
            (root_id,) if root_id is not None else (),
        )
        return [json.loads(row[0]) for row in rows]

    def unscoped_runs(self, run_id: str | None) -> list[tuple[str, str]]:
        """Find saved runs that have no task metadata. Omit ambiguous owners."""
        run = "json_extract(data, '$.payload.run_id')"
        owner = "json_extract(data, '$.agent_id')"
        where = f"{run} IS NOT NULL" if run_id is None else f"{run}=?"
        rows = self.db.execute(
            f"SELECT {run}, min({owner}) FROM events "
            f"WHERE json_extract(data, '$.payload.root_run_id') IS NULL AND {where} "
            f"GROUP BY {run} HAVING count(DISTINCT {owner})=1",
            (run_id,) if run_id is not None else (),
        )
        return [(row[0], row[1]) for row in rows]

    def mission_events(
        self,
        root_id: str,
        runs: list[str],
        *,
        before: int | None = None,
        event_id: int | None = None,
        limit: int,
    ) -> list[dict[str, Any]]:
        # Older events can have just a run ID. Never match on agent identity alone.
        placeholders = ",".join("?" for _ in runs)
        root = "json_extract(data, '$.payload.root_run_id')"
        run = "json_extract(data, '$.payload.run_id')"
        low = event_id if event_id is not None else 1
        high = event_id if event_id is not None else (before or 2**63) - 1
        # Merge two indexed ranges. Avoid sorting all events on each live state update.
        rows = self.db.execute(
            f"SELECT id,data FROM events WHERE {root}=? AND id BETWEEN ? AND ? "
            "UNION ALL "
            f"SELECT id,data FROM events WHERE {root} IS NULL AND {run} IN ({placeholders}) "
            "AND id BETWEEN ? AND ? ORDER BY id DESC LIMIT ?",
            (root_id, low, high, *runs, low, high, limit),
        )
        return [{**json.loads(row[1]), "id": row[0]} for row in rows]

    def run_references(self, run_id: str, source_id: int) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT id,data FROM events WHERE json_extract(data, '$.payload.run_id') = ? "
            "AND json_extract(data, '$.kind') = 'model.request' "
            "AND json_extract(data, '$.payload.source_event_id') = ? AND id > ? ORDER BY id",
            (run_id, source_id, source_id),
        )
        return [{**json.loads(row[1]), "id": row[0]} for row in rows]

    def shared(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute("SELECT * FROM shared ORDER BY key")]

    def share(
        self, key: str, text: str, owner: str, revision: int, *, run_id: str | None = None
    ) -> dict[str, Any]:
        if not key or len(key) > 120 or len(text) > 24000:
            raise ValueError("Use a key up to 120 characters and text up to 24000 characters.")
        with self.db:
            row = self.db.execute("SELECT * FROM shared WHERE key=?", (key,)).fetchone()
            current = row["revision"] if row else 0
            if current != revision:
                raise ValueError(f"Shared context changed. Read revision {current} before writing.")
            if row and row["owner"] != owner and owner != "user":
                raise ValueError("Another agent owns this entry. Publish under your own key.")
            self.db.execute(
                "INSERT INTO shared(key,text,owner,revision,run_id) VALUES(?,?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET text=excluded.text, owner=excluded.owner, "
                "revision=excluded.revision, run_id=excluded.run_id",
                (key, text, owner, current + 1, run_id),
            )
        return {
            "key": key,
            "text": text,
            "owner": owner,
            "revision": current + 1,
            "run_id": run_id,
        }

    def setting_keys(self, prefix: str) -> list[str]:
        rows = self.db.execute(
            "SELECT key FROM settings WHERE substr(key, 1, length(?)) = ?", (prefix, prefix)
        )
        return [row[0] for row in rows]

    def setting(self, key: str, value: str | None = None) -> str | None:
        if value is not None:
            with self.db:
                self.db.execute(
                    "INSERT INTO settings VALUES(?,?) ON CONFLICT(key) "
                    "DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            return value
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def close(self) -> None:
        self.db.close()
