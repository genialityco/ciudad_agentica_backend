"""
Cola de eventos para Unity, en memoria.

Unity pregunta cada medio segundo "¿qué pasó después del evento N?". Los eventos son efímeros
(órdenes para la pared); lo que hay que guardar ya queda en la base de datos.
Cada arranque del servidor tiene un 'boot' distinto: si Unity ve que cambió, pide todo desde 0.
Nota: requiere una sola instancia del servidor (en Cloud Run: max-instances=1).
"""
import secrets
import threading
from collections import deque
from typing import Any

BOOT = secrets.token_hex(4)
_lock = threading.Lock()
_events: deque = deque(maxlen=5000)
_last_id = 0


def push(type_: str, **payload: Any) -> int:
    global _last_id
    with _lock:
        _last_id += 1
        _events.append({"id": _last_id, "type": type_, **payload})
        return _last_id


def after(event_id: int, limit: int = 100) -> list[dict[str, Any]]:
    with _lock:
        return [e for e in _events if e["id"] > event_id][:limit]


def last_id() -> int:
    return _last_id
