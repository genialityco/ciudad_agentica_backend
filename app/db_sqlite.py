"""Almacenamiento local en SQLite (respaldo sin internet). Misma interfaz que db_firestore."""
import json
import sqlite3
import threading
from datetime import datetime
from typing import Any, Optional

from .config import settings

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    team TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    contact TEXT NOT NULL DEFAULT '',
    consent INTEGER NOT NULL DEFAULT 0,
    badge TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL,
    role TEXT NOT NULL,
    color TEXT NOT NULL,
    personality TEXT NOT NULL,
    greeting TEXT NOT NULL,
    blocks INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS agents_badge ON agents(badge);
CREATE TABLE IF NOT EXISTS energy (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    station INTEGER NOT NULL,
    badge TEXT NOT NULL,
    agent_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logbook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    text TEXT NOT NULL,
    reply TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS obras (
    code TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    team TEXT NOT NULL,
    figure TEXT NOT NULL,
    place TEXT NOT NULL DEFAULT '',
    members TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init() -> None:
    global _conn
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(SCHEMA)
    cols = {row[1] for row in _conn.execute("PRAGMA table_info(agents)")}
    for col in ("figure", "place", "obra", "obra_owner"):  # bases creadas antes de las figuras y obras
        if col not in cols:
            _conn.execute(f"ALTER TABLE agents ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    for col, tipo in (("oficio", "TEXT NOT NULL DEFAULT ''"), ("minado", "INTEGER NOT NULL DEFAULT 0"),
                      ("cristales", "INTEGER NOT NULL DEFAULT 0"), ("figuras", "INTEGER NOT NULL DEFAULT 0"),
                      ("xp_bono", "INTEGER NOT NULL DEFAULT 0"),    # economía
                      ("device", "TEXT NOT NULL DEFAULT ''")):       # celular que lo sembró
        if col not in cols:
            _conn.execute(f"ALTER TABLE agents ADD COLUMN {col} {tipo}")
    _conn.execute("CREATE INDEX IF NOT EXISTS agents_device ON agents(device)")
    _conn.commit()


def _exec(sql: str, args: tuple = ()) -> sqlite3.Cursor:
    assert _conn is not None, "db.init() no se ha llamado"
    with _lock:
        cur = _conn.execute(sql, args)
        _conn.commit()
        return cur


def _all(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    assert _conn is not None
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def _one(sql: str, args: tuple = ()) -> Optional[dict[str, Any]]:
    assert _conn is not None
    with _lock:
        r = _conn.execute(sql, args).fetchone()
        return dict(r) if r else None


# ───────────── Agentes ─────────────

def insert_agent(a: dict[str, Any]) -> None:
    _exec(
        """INSERT INTO agents (id, created_at, team, agent_name, owner_name, contact, consent, badge,
                               instruction, role, color, personality, greeting, oficio, device)
           VALUES (:id, :created_at, :team, :agent_name, :owner_name, :contact, :consent, :badge,
                   :instruction, :role, :color, :personality, :greeting, :oficio, :device)""",
        {"oficio": "", "device": "", **a},  # type: ignore[arg-type]
    )


def get_agent(agent_id: str) -> Optional[dict[str, Any]]:
    return _one("SELECT * FROM agents WHERE id = ?", (agent_id,))


def agent_by_badge(badge: str) -> Optional[dict[str, Any]]:
    return _one("SELECT * FROM agents WHERE badge = ? ORDER BY created_at DESC LIMIT 1", (badge,))


def agents_by_device(device: str, limit: int = 50) -> list[dict[str, Any]]:
    """Agentes sembrados desde un mismo celular (cookie del navegador)."""
    if not device:
        return []
    return _all("SELECT * FROM agents WHERE device = ? ORDER BY created_at LIMIT ?", (device, limit))


def recent_agents(limit: int = 30) -> list[dict[str, Any]]:
    return _all("SELECT * FROM agents ORDER BY created_at DESC LIMIT ?", (limit,))


def count_by_team() -> dict[str, int]:
    rows = _all("SELECT team, COUNT(*) AS n FROM agents GROUP BY team")
    out = {"hotel": 0, "centro": 0}
    for r in rows:
        out[r["team"]] = r["n"]
    return out


def set_agent_obra(agent_id: str, code: str, owner_id: str) -> None:
    """A qué obra pertenece el agente ("" = ninguna) y quién es su dueño."""
    _exec("UPDATE agents SET obra = ?, obra_owner = ? WHERE id = ?", (code, owner_id if code else "", agent_id))


# ───────────── Obras en equipo ─────────────

def _obra_row(r: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if r is None:
        return None
    return {**r, "members": json.loads(r["members"] or "[]"), "active": bool(r["active"])}


def create_obra(o: dict[str, Any]) -> None:
    _exec("""INSERT INTO obras (code, created_at, owner_id, owner_name, team, figure, place, members, active)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
          (o["code"], now(), o["owner_id"], o["owner_name"], o["team"], o["figure"], o.get("place", ""),
           json.dumps(list(o.get("members", [])))))


def get_obra(code: str) -> Optional[dict[str, Any]]:
    return _obra_row(_one("SELECT * FROM obras WHERE code = ?", (code,)))


def update_obra(code: str, fields: dict[str, Any]) -> None:
    allowed = {"figure", "place", "active", "members"}
    sets, args = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        sets.append(f"{k} = ?")
        args.append(json.dumps(v) if k == "members" else int(v) if k == "active" else v)
    if sets:
        _exec(f"UPDATE obras SET {', '.join(sets)} WHERE code = ?", (*args, code))


def add_obra_member(code: str, agent_id: str) -> None:
    with _lock:
        assert _conn is not None
        r = _conn.execute("SELECT members FROM obras WHERE code = ?", (code,)).fetchone()
        if r is None:
            return
        members = json.loads(r[0] or "[]")
        if agent_id not in members:
            members.append(agent_id)
        _conn.execute("UPDATE obras SET members = ? WHERE code = ?", (json.dumps(members), code))
        _conn.commit()


def remove_obra_member(code: str, agent_id: str) -> None:
    with _lock:
        assert _conn is not None
        r = _conn.execute("SELECT members FROM obras WHERE code = ?", (code,)).fetchone()
        if r is None:
            return
        members = [m for m in json.loads(r[0] or "[]") if m != agent_id]
        _conn.execute("UPDATE obras SET members = ? WHERE code = ?", (json.dumps(members), code))
        _conn.commit()


def set_role(agent_id: str, role: str, figure: Optional[str] = None, place: str = "") -> None:
    """figure None = no se toca la figura; "" = se borra; otra = figura nueva con su lugar."""
    if figure is None:
        _exec("UPDATE agents SET role = ? WHERE id = ?", (role, agent_id))
    else:
        _exec("UPDATE agents SET role = ?, figure = ?, place = ? WHERE id = ?",
              (role, figure, place if figure else "", agent_id))


def set_blocks(agent_id: str, blocks: int) -> None:
    _exec("UPDATE agents SET blocks = ? WHERE id = ?", (blocks, agent_id))


def set_blocks_many(blocks: dict[str, int]) -> None:
    for agent_id, n in blocks.items():
        set_blocks(agent_id, n)


def update_agents_many(changes: dict[str, dict[str, Any]]) -> None:
    """Campos de la economía (oficio, minado, cristales, figuras, xp_bono) de varios agentes."""
    allowed = ("oficio", "minado", "cristales", "figuras", "xp_bono")
    assert _conn is not None
    with _lock:
        for agent_id, fields in changes.items():
            sets = [(k, v) for k, v in fields.items() if k in allowed]
            if sets:
                _conn.execute(f"UPDATE agents SET {', '.join(k + ' = ?' for k, _ in sets)} WHERE id = ?",
                              (*[v for _, v in sets], agent_id))
        _conn.commit()


def log_energy(station: int, badge: str, agent_id: str) -> None:
    _exec("INSERT INTO energy (created_at, station, badge, agent_id) VALUES (?, ?, ?, ?)", (now(), station, badge, agent_id))


def consented_contacts() -> list[dict[str, Any]]:
    return _all(
        "SELECT created_at, owner_name, contact, agent_name, team FROM agents "
        "WHERE consent = 1 AND contact <> '' ORDER BY created_at"
    )


def insert_task(agent_id: str, text: str, reply: str, agent_name: str = "", team: str = "") -> None:
    _exec("INSERT INTO tasks (created_at, agent_id, text, reply) VALUES (?, ?, ?, ?)", (now(), agent_id, text, reply))


def recent_tasks(limit: int = 20) -> list[dict[str, Any]]:
    return _all(
        "SELECT t.created_at, t.text, t.reply, a.id AS agent_id, a.agent_name, a.team "
        "FROM tasks t JOIN agents a ON a.id = t.agent_id ORDER BY t.id DESC LIMIT ?",
        (limit,),
    )


# ───────────── Bitácora ─────────────

def log(kind: str, text: str) -> None:
    _exec("INSERT INTO logbook (created_at, kind, text) VALUES (?, ?, ?)", (now(), kind, text))


def logbook(limit: int = 40) -> list[dict[str, Any]]:
    return _all("SELECT id, created_at, kind, text FROM logbook ORDER BY id DESC LIMIT ?", (limit,))


# ───────────── Estado de la ciudad (lo reporta Unity) ─────────────

def set_kv(key: str, value: Any) -> None:
    _exec("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))


def get_kv(key: str, default: Any = None) -> Any:
    r = _one("SELECT value FROM kv WHERE key = ?", (key,))
    return json.loads(r["value"]) if r else default
