"""
Almacenamiento en Firebase Firestore.

Todo vive bajo un documento raíz propio, para no mezclarse con las otras colecciones del proyecto:

  ciudad_agentica/{entorno}/
      agents/{id}      agentes sembrados
      tasks/{auto}     tareas que asignan los dueños
      logbook/{auto}   bitácora (consejo, nacimientos, hitos)
      energy/{auto}    registro de escarapelas leídas
      state/ciudad     estado que reporta Unity
      state/foco       última decisión del consejo
"""
import threading
import time
from datetime import datetime
from typing import Any, Optional

import firebase_admin
from firebase_admin import credentials, firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from .config import settings

_root = None
_lock = threading.Lock()
_kv_cache: dict[str, Any] = {}
_log_cache: list[dict[str, Any]] = []      # más nuevo primero
_blocks_cache: dict[str, int] = {}
LOG_CACHE_SIZE = 100


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init() -> None:
    global _root
    if not firebase_admin._apps:
        cred = credentials.Certificate(settings.firebase_credentials_info())
        firebase_admin.initialize_app(cred)
    client = firestore.client()
    coleccion, entorno = settings.firestore_root.split("/", 1)
    _root = client.collection(coleccion).document(entorno)
    _root.set({"experiencia": "Ciudad Agéntica", "entorno": entorno, "actualizado": now()}, merge=True)

    # Precarga de cachés (estado y bitácora reciente).
    for doc in _root.collection("state").stream():
        _kv_cache[doc.id] = (doc.to_dict() or {}).get("value")
    q = _root.collection("logbook").order_by("ts", direction=firestore.Query.DESCENDING).limit(LOG_CACHE_SIZE)
    _log_cache[:] = [{"id": d.id, **(d.to_dict() or {})} for d in q.stream()]


def _col(name: str):
    assert _root is not None, "db.init() no se ha llamado"
    return _root.collection(name)


def _doc(snap) -> Optional[dict[str, Any]]:
    return snap.to_dict() if snap.exists else None


# ───────────── Agentes ─────────────

def insert_agent(a: dict[str, Any]) -> None:
    data = dict(a)
    data["consent"] = bool(data.get("consent"))
    data.setdefault("blocks", 0)
    data["ts"] = time.time()
    _col("agents").document(a["id"]).set(data)


def get_agent(agent_id: str) -> Optional[dict[str, Any]]:
    if not agent_id or "/" in agent_id:
        return None
    return _doc(_col("agents").document(agent_id).get())


def agent_by_badge(badge: str) -> Optional[dict[str, Any]]:
    docs = [d.to_dict() for d in _col("agents").where(filter=FieldFilter("badge", "==", badge)).limit(20).stream()]
    return max(docs, key=lambda d: d.get("ts", 0)) if docs else None


def agents_by_device(device: str, limit: int = 50) -> list[dict[str, Any]]:
    """Agentes sembrados desde un mismo celular (cookie del navegador)."""
    if not device:
        return []
    q = _col("agents").where(filter=FieldFilter("device", "==", device)).limit(limit)
    return sorted((d.to_dict() for d in q.stream()), key=lambda d: d.get("ts", 0))


def recent_agents(limit: int = 30) -> list[dict[str, Any]]:
    q = _col("agents").order_by("ts", direction=firestore.Query.DESCENDING).limit(limit)
    return [d.to_dict() for d in q.stream()]


def count_by_team() -> dict[str, int]:
    out = {}
    for team in ("hotel", "centro"):
        res = _col("agents").where(filter=FieldFilter("team", "==", team)).count().get()
        out[team] = int(res[0][0].value)
    return out


def set_role(agent_id: str, role: str, figure: Optional[str] = None, place: str = "") -> None:
    """figure None = no se toca la figura; "" = se borra; otra = figura nueva con su lugar."""
    data: dict[str, Any] = {"role": role}
    if figure is not None:
        data["figure"] = figure
        data["place"] = place if figure else ""
    _col("agents").document(agent_id).update(data)


def set_agent_obra(agent_id: str, code: str, owner_id: str) -> None:
    """A qué obra pertenece el agente ("" = ninguna) y quién es su dueño."""
    _col("agents").document(agent_id).update({"obra": code, "obra_owner": owner_id if code else ""})


# ───────────── Obras en equipo ─────────────

def create_obra(o: dict[str, Any]) -> None:
    data = {**o, "members": list(o.get("members", [])), "active": True, "created_at": now(), "ts": time.time()}
    _col("obras").document(o["code"]).set(data)


def get_obra(code: str) -> Optional[dict[str, Any]]:
    if not code or "/" in code:
        return None
    return _doc(_col("obras").document(code).get())


def update_obra(code: str, fields: dict[str, Any]) -> None:
    _col("obras").document(code).update(fields)


def add_obra_member(code: str, agent_id: str) -> None:
    _col("obras").document(code).update({"members": firestore.ArrayUnion([agent_id])})


def remove_obra_member(code: str, agent_id: str) -> None:
    _col("obras").document(code).update({"members": firestore.ArrayRemove([agent_id])})


def set_blocks(agent_id: str, blocks: int) -> None:
    set_blocks_many({agent_id: blocks})


def set_blocks_many(blocks: dict[str, int]) -> None:
    """Unity reporta cada 5 s; solo se escribe lo que cambió."""
    changed = {k: v for k, v in blocks.items() if _blocks_cache.get(k) != v}
    if not changed:
        return
    batch = firestore.client().batch()
    for agent_id, n in list(changed.items())[:400]:
        if not agent_id or "/" in agent_id:
            continue
        batch.set(_col("agents").document(agent_id), {"blocks": n}, merge=True)
    batch.commit()
    _blocks_cache.update(changed)


ECON_FIELDS = {"oficio", "minado", "cristales", "figuras", "xp_bono"}


def update_agents_many(changes: dict[str, dict[str, Any]]) -> None:
    """Campos de la economía (oficio, minado, cristales, figuras, xp_bono) de varios agentes, en lotes."""
    items = [(k, {f: v for f, v in d.items() if f in ECON_FIELDS}) for k, d in changes.items()
             if k and "/" not in k]
    items = [(k, d) for k, d in items if d]
    for i in range(0, len(items), 400):
        batch = firestore.client().batch()
        for agent_id, data in items[i:i + 400]:
            batch.set(_col("agents").document(agent_id), data, merge=True)
        batch.commit()


def consented_contacts() -> list[dict[str, Any]]:
    docs = [d.to_dict() for d in _col("agents").where(filter=FieldFilter("consent", "==", True)).stream()]
    docs = [d for d in docs if d.get("contact")]
    return sorted(docs, key=lambda d: d.get("ts", 0))


def insert_task(agent_id: str, text: str, reply: str, agent_name: str = "", team: str = "") -> None:
    _col("tasks").add({"created_at": now(), "ts": time.time(), "agent_id": agent_id,
                       "agent_name": agent_name, "team": team, "text": text, "reply": reply})


def recent_tasks(limit: int = 20) -> list[dict[str, Any]]:
    q = _col("tasks").order_by("ts", direction=firestore.Query.DESCENDING).limit(limit)
    return [d.to_dict() for d in q.stream()]


def log_energy(station: int, badge: str, agent_id: str) -> None:
    _col("energy").add({"created_at": now(), "ts": time.time(), "station": station, "badge": badge, "agent_id": agent_id})


# ───────────── Bitácora ─────────────

def log(kind: str, text: str) -> None:
    entry = {"created_at": now(), "ts": time.time(), "kind": kind, "text": text}
    _, ref = _col("logbook").add(entry)
    with _lock:
        _log_cache.insert(0, {"id": ref.id, **entry})
        del _log_cache[LOG_CACHE_SIZE:]


def logbook(limit: int = 40) -> list[dict[str, Any]]:
    with _lock:
        return [dict(e) for e in _log_cache[:limit]]


# ───────────── Estado (clave-valor) ─────────────

def set_kv(key: str, value: Any) -> None:
    if _kv_cache.get(key) == value:
        return
    _kv_cache[key] = value
    _col("state").document(key).set({"value": value, "updated_at": now()})


def get_kv(key: str, default: Any = None) -> Any:
    return _kv_cache.get(key, default)
