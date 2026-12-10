"""
Economía de Ciudad Coral: oficios (minero / constructor), producción de la mina, experiencia y niveles,
cristales de color y metas de toda la ciudad.

El servidor lleva la cuenta y Unity solo la anima:
  · Cada segundo, cada minero que está en la pared avanza según su nivel. Al completar un bloque se manda el
    evento "mined": en Unity ese minero lo arranca de la mina y el bloque vuela a la pila de su estación.
  · Solo se produce si Unity está vivo y avisó que hay espacio en la pila de esa orilla (si está llena, los
    mineros descansan). Así nunca se cuentan bloques que no se vieron.
  · La experiencia sale de lo que hizo cada agente (bloques minados, cristales hallados, bloques colocados):
    no se puede contar dos veces. El nivel sale de la experiencia.
  · Los cristales son de la orilla (de todos) y pagan el color de las figuras.
  · Las metas son de toda la ciudad (bloques minados en total) y regalan cristales a las dos orillas.

El balance (velocidades, costos, niveles, metas) está en economia.json.
Lo que cambia se guarda cada pocos segundos, no en cada bloque, para no castigar a Firestore.
Requiere una sola instancia del servidor (igual que la cola de eventos).
"""
import json
import logging
import random
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import db, eventos

log = logging.getLogger("ciudad.economia")

OFICIOS = ("minero", "constructor")
ORILLAS = ("hotel", "centro")

REGLAS_POR_DEFECTO: dict[str, Any] = {
    "fraccion_mineros": 0.35,          # al sembrar con oficio "auto": qué parte de cada orilla mina
    "segundos_por_bloque": 10.0,       # un minero de nivel 1
    "bono_velocidad_por_nivel": 0.2,   # +20 % de velocidad por cada nivel
    "prob_cristal": 0.12,              # probabilidad de que un bloque traiga además un cristal de color
    "prob_cristal_por_nivel": 0.03,
    "costo_color": 3,                  # cristales de la orilla para pintar una figura de un color
    "cristales_iniciales": 6,          # por orilla, para poder probar el color desde el principio
    "xp_bloque_minado": 10,
    "xp_cristal": 15,
    "xp_bloque_colocado": 8,
    "niveles": [0, 60, 180, 400, 800],  # experiencia para llegar a cada nivel (1, 2, 3…)
    "unity_vivo_segundos": 20,         # sin noticias de Unity por más tiempo: la mina se detiene
    "guardar_cada_segundos": 20,
    "metas": [],
}


def _cargar_reglas() -> dict[str, Any]:
    reglas = dict(REGLAS_POR_DEFECTO)
    archivo = Path(__file__).with_name("economia.json")
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        reglas.update({k: v for k, v in datos.items() if not k.startswith("_")})
    except FileNotFoundError:
        pass
    except (ValueError, OSError) as e:
        log.warning("economia.json inválido (%s): se usan los valores por defecto", e)
    reglas["niveles"] = sorted(int(x) for x in reglas["niveles"]) or [0]
    return reglas


R = _cargar_reglas()

_lock = threading.RLock()
_agentes: dict[str, dict[str, Any]] = {}       # id → team, nombre, oficio, minado, cristales, bloques, nivel, progreso
_orillas: dict[str, dict[str, int]] = {o: {"minado": 0, "cristales": int(R["cristales_iniciales"]), "hallados": 0}
                                       for o in ORILLAS}
_metas_logradas: list[str] = []
_presentes: set[str] = set()                   # agentes que Unity tiene en la pared (último reporte)
_espacio: dict[str, int] = {o: -1 for o in ORILLAS}   # lugar libre en la pila de la mina de cada orilla
_ultimo_unity = 0.0
_sucios: set[str] = set()
_orillas_sucias = False
_bitacora_pendiente: list[tuple[str, str]] = []
_ultimo_guardado = 0.0


# ───────────── Cálculos ─────────────

def nivel_de(xp: int) -> int:
    return sum(1 for umbral in R["niveles"] if xp >= umbral) or 1


def _xp(e: dict[str, Any]) -> int:
    return (e["minado"] * int(R["xp_bloque_minado"]) + e["cristales"] * int(R["xp_cristal"])
            + e["bloques"] * int(R["xp_bloque_colocado"]))


def segundos_por_bloque(nivel: int) -> float:
    return float(R["segundos_por_bloque"]) / (1.0 + float(R["bono_velocidad_por_nivel"]) * (nivel - 1))


def _entrada(row: dict[str, Any]) -> dict[str, Any]:
    e = {
        "team": row.get("team", "hotel"), "nombre": row.get("agent_name", ""),
        "oficio": row.get("oficio") if row.get("oficio") in OFICIOS else "constructor",
        "minado": int(row.get("minado") or 0), "cristales": int(row.get("cristales") or 0),
        "bloques": int(row.get("blocks") or 0), "progreso": random.random() * 0.5,
    }
    e["nivel"] = nivel_de(_xp(e))
    return e


def _get(row_or_id: dict[str, Any] | str) -> Optional[dict[str, Any]]:
    """La entrada del agente; si no está en memoria y llega la fila de la base, se registra."""
    if isinstance(row_or_id, str):
        return _agentes.get(row_or_id)
    e = _agentes.get(row_or_id["id"])
    if e is None:
        e = _agentes[row_or_id["id"]] = _entrada(row_or_id)
    return e


# ───────────── Arranque y guardado ─────────────

def cargar() -> None:
    """Al arrancar: reservas, metas y los agentes recientes (los que Unity puede tener en la pared)."""
    guardado = db.get_kv("economia", None) or {}
    with _lock:
        for o in ORILLAS:
            _orillas[o].update({k: int(v) for k, v in (guardado.get("orillas", {}).get(o) or {}).items()
                                if k in _orillas[o]})
        _metas_logradas[:] = list(guardado.get("metas", []))
        for row in db.recent_agents(500):
            _agentes.setdefault(row["id"], _entrada(row))
    mineros = sum(1 for e in _agentes.values() if e["oficio"] == "minero")
    log.info("Economía: %d agentes (%d mineros), cristales H/C %d/%d", len(_agentes), mineros,
             _orillas["hotel"]["cristales"], _orillas["centro"]["cristales"])


def guardar(forzar: bool = False) -> None:
    """Escribe lo que cambió (bloqueante: main.py lo llama en un hilo)."""
    global _ultimo_guardado, _orillas_sucias
    if not forzar and time.monotonic() - _ultimo_guardado < float(R["guardar_cada_segundos"]):
        return
    with _lock:
        _ultimo_guardado = time.monotonic()
        cambios = {i: {"minado": _agentes[i]["minado"], "cristales": _agentes[i]["cristales"]}
                   for i in _sucios if i in _agentes}
        _sucios.clear()
        estado = {"orillas": {o: dict(v) for o, v in _orillas.items()}, "metas": list(_metas_logradas)} \
            if _orillas_sucias else None
        _orillas_sucias = False
        bitacora = list(_bitacora_pendiente)
        _bitacora_pendiente.clear()
    try:
        if cambios:
            db.update_agents_many(cambios)
        if estado:
            db.set_kv("economia", estado)
        for kind, text in bitacora:
            db.log(kind, text)
    except Exception:  # noqa: BLE001 — se reintenta en el siguiente guardado
        log.exception("No se pudo guardar la economía")
        with _lock:
            _sucios.update(cambios)
            if estado:
                _orillas_sucias = True


# ───────────── Oficios ─────────────

def elegir_oficio(team: str, pedido: str) -> str:
    """El que pidió, o (auto) minero si a esa orilla le faltan mineros para llegar a fraccion_mineros."""
    if pedido in OFICIOS:
        return pedido
    with _lock:
        de_orilla = [e for e in _agentes.values() if e["team"] == team]
        mineros = sum(1 for e in de_orilla if e["oficio"] == "minero")
    return "minero" if mineros < float(R["fraccion_mineros"]) * (len(de_orilla) + 1) else "constructor"


def nuevo_agente(row: dict[str, Any]) -> None:
    with _lock:
        _agentes[row["id"]] = _entrada(row)


def oficio(row: dict[str, Any]) -> str:
    with _lock:
        return _get(row)["oficio"]


def cambiar_oficio(row: dict[str, Any], nuevo: str) -> bool:
    """True si cambió (se guarda de inmediato: es raro y el celular lo muestra enseguida)."""
    if nuevo not in OFICIOS:
        return False
    with _lock:
        e = _get(row)
        if e["oficio"] == nuevo:
            return False
        e["oficio"] = nuevo
        e["progreso"] = 0.0
    db.update_agents_many({row["id"]: {"oficio": nuevo}})
    return True


# ───────────── Reporte de Unity y producción ─────────────

def reporte_unity(presentes: list[str], espacio: dict[str, int], bloques: dict[str, int]) -> None:
    """Cada ~5 s Unity dice qué agentes tiene, cuánto espacio queda en cada pila y los bloques colocados."""
    global _ultimo_unity
    with _lock:
        _ultimo_unity = time.monotonic()
        _presentes.clear()
        _presentes.update(presentes)
        for o in ORILLAS:
            _espacio[o] = int(espacio.get(o, -1))
        for agent_id, n in bloques.items():
            e = _agentes.get(agent_id)
            if e and n > e["bloques"]:
                e["bloques"] = n
                _revisar_nivel(agent_id, e)


def paso(dt: float) -> None:
    """Avanza la mina dt segundos (lo llama main.py cada segundo)."""
    with _lock:
        if time.monotonic() - _ultimo_unity > float(R["unity_vivo_segundos"]):
            return   # sin pared no hay mina: no se cuentan bloques que nadie vio
        dt = min(max(dt, 0.0), 5.0)
        orden = list(_presentes)
        random.shuffle(orden)   # si queda poco espacio, que no le toque siempre al mismo
        for agent_id in orden:
            e = _agentes.get(agent_id)
            if not e or e["oficio"] != "minero" or _espacio.get(e["team"], -1) <= 0:
                continue
            e["progreso"] += dt / segundos_por_bloque(e["nivel"])
            if e["progreso"] >= 1.0:
                e["progreso"] -= 1.0
                _espacio[e["team"]] -= 1
                _extraer(agent_id, e)


def _extraer(agent_id: str, e: dict[str, Any]) -> None:
    global _orillas_sucias
    o = _orillas[e["team"]]
    prob = float(R["prob_cristal"]) + float(R["prob_cristal_por_nivel"]) * (e["nivel"] - 1)
    cristal = random.random() < prob
    e["minado"] += 1
    o["minado"] += 1
    if cristal:
        e["cristales"] += 1
        o["cristales"] += 1
        o["hallados"] += 1
    _sucios.add(agent_id)
    _orillas_sucias = True
    eventos.push("mined", agent_id=agent_id, team=e["team"], name=e["nombre"], count=1, crystal=int(cristal))
    _revisar_nivel(agent_id, e)
    _revisar_metas()


def _revisar_nivel(agent_id: str, e: dict[str, Any]) -> None:
    nivel = nivel_de(_xp(e))
    if nivel <= e["nivel"]:
        return
    e["nivel"] = nivel
    que = "minero" if e["oficio"] == "minero" else "constructor"
    texto = f"¡Subí a nivel {nivel}!"
    eventos.push("level", agent_id=agent_id, team=e["team"], name=e["nombre"], level=nivel, text=texto, job=e["oficio"])
    _bitacora_pendiente.append(("nivel", f"{e['nombre']} sube a nivel {nivel} como {que}."))


def _revisar_metas() -> None:
    global _orillas_sucias
    total = sum(o["minado"] for o in _orillas.values())
    for meta in R["metas"]:
        if meta["id"] in _metas_logradas or total < int(meta["objetivo"]):
            continue
        _metas_logradas.append(meta["id"])
        premio = int(meta.get("recompensa_cristales", 0))
        for o in _orillas.values():
            o["cristales"] += premio
        _orillas_sucias = True
        extra = f" Cada orilla recibe {premio} cristales de color." if premio else ""
        eventos.push("goal", text=meta["texto"], count=premio)
        _bitacora_pendiente.append(("hito", f"¡Meta de la ciudad cumplida! {meta['texto']}.{extra}"))


# ───────────── Cristales ─────────────

def cristales(team: str) -> int:
    with _lock:
        return _orillas.get(team, {}).get("cristales", 0)


def gastar_cristales(team: str, n: int) -> bool:
    global _orillas_sucias
    with _lock:
        o = _orillas.get(team)
        if o is None or o["cristales"] < n:
            return False
        o["cristales"] -= n
        _orillas_sucias = True
        return True


# ───────────── Lo que se muestra ─────────────

def meta_actual() -> Optional[dict[str, Any]]:
    with _lock:
        total = sum(o["minado"] for o in _orillas.values())
        anterior = 0
        for meta in R["metas"]:
            if meta["id"] not in _metas_logradas:
                return {"texto": meta["texto"], "progreso": total, "desde": anterior, "objetivo": int(meta["objetivo"]),
                        "logradas": len(_metas_logradas), "total": len(R["metas"])}
            anterior = int(meta["objetivo"])
    return None


def estado() -> dict[str, Any]:
    """Para la bitácora: reservas de cada orilla, mineros trabajando y la meta en curso."""
    with _lock:
        mineros = {o: sum(1 for i in _presentes if (e := _agentes.get(i)) and e["oficio"] == "minero" and e["team"] == o)
                   for o in ORILLAS}
        return {
            "orillas": {o: {**v, "mineros": mineros[o]} for o, v in _orillas.items()},
            "minado_total": sum(o["minado"] for o in _orillas.values()),
            "meta": meta_actual(),
            "metas_logradas": len(_metas_logradas),
            "costo_color": int(R["costo_color"]),
            "mina_activa": time.monotonic() - _ultimo_unity <= float(R["unity_vivo_segundos"]),
        }


def perfil(row: dict[str, Any]) -> dict[str, Any]:
    """Oficio, nivel y experiencia de un agente (para su celular)."""
    with _lock:
        e = _get(row)
        e["bloques"] = max(e["bloques"], int(row.get("blocks") or 0))
        xp = _xp(e)
        nivel = nivel_de(xp)
        umbrales = R["niveles"]
        return {
            "oficio": e["oficio"], "nivel": nivel, "xp": xp,
            "xp_nivel": umbrales[nivel - 1] if nivel - 1 < len(umbrales) else xp,
            "xp_siguiente": umbrales[nivel] if nivel < len(umbrales) else 0,
            "minado": e["minado"], "cristales": e["cristales"],
            "cristales_orilla": _orillas[e["team"]]["cristales"],
        }


def nivel(agent_id: str) -> int:
    with _lock:
        e = _agentes.get(agent_id)
        return e["nivel"] if e else 1
