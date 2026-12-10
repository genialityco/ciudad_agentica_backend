"""
Economía de Ciudad Coral: oficios (minero / constructor), producción de la mina, experiencia y niveles,
cristales de color, demanda de cada orilla y metas de toda la ciudad.

El servidor lleva la cuenta y Unity solo la anima:
  · Cada segundo, cada minero que está en la pared avanza según su nivel. Al completar un bloque se manda el
    evento "mined": en Unity ese minero lo arranca de la mina. Si la pila de la estación tiene lugar, el bloque
    vuela allí; si está llena, va a la RESERVA de la mina (un montón de bloques junto a la roca) y sale a la pila
    cuando haya lugar. Así el minero de un visitante nunca se queda quieto.
  · Solo hay producción si Unity está vivo: no se cuentan bloques que nadie vio.
  · La experiencia sale de lo que hizo cada agente (bloques minados, cristales, bloques colocados, figuras
    terminadas) más un bono por hacer lo que su orilla necesita. El nivel sale de la experiencia.
  · Demanda: si a una orilla le faltan mineros (o constructores, porque la reserva se acumula), ese oficio da
    +50 % de experiencia y el celular lo pide. La gente se reparte sola.
  · Los cristales son de la orilla (de todos) y pagan el color de las figuras. El primero de cada minero está
    asegurado en sus primeros bloques.
  · Las metas son de toda la ciudad (bloques minados en total) y regalan algunos cristales a las dos orillas.
  · Métricas por hora para afinar el balance con datos reales (/api/admin/metricas).

El balance está en economia.json. Lo que cambia se guarda cada pocos segundos, no en cada bloque.
Requiere una sola instancia del servidor (igual que la cola de eventos).
"""
import json
import logging
import random
import statistics
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import db, eventos

log = logging.getLogger("ciudad.economia")

OFICIOS = ("minero", "constructor")
ORILLAS = ("hotel", "centro")

REGLAS_POR_DEFECTO: dict[str, Any] = {
    "fraccion_mineros": 0.35,          # qué parte de cada orilla debería minar
    "segundos_por_bloque": 10.0,       # un minero de nivel 1
    "bono_velocidad_por_nivel": 0.2,   # +20 % de velocidad por cada nivel
    "progreso_inicial_minero": 0.6,    # el primer bloque sale enseguida
    "prob_cristal": 0.12,              # probabilidad de que un bloque traiga además un cristal de color
    "prob_cristal_por_nivel": 0.03,
    "cristal_asegurado_en": 6,         # si no le salió ninguno, el cristal llega a más tardar en este bloque
    "costo_color": 3,                  # cristales de la orilla para pintar una figura de un color
    "cristales_iniciales": 6,          # por orilla, para poder probar el color desde el principio
    "xp_bloque_minado": 10,
    "xp_cristal": 15,
    "xp_bloque_colocado": 15,
    "xp_figura_terminada": 60,         # a cada integrante del equipo
    "niveles": [0, 40, 200, 900, 3000],
    "nivel_minimo_bitacora": 3,        # los niveles más bajos no se anuncian en la bitácora
    "bono_demanda": 0.5,               # +50 % de experiencia en el oficio que la orilla necesita
    "margen_demanda": 0.1,
    "reserva_para_pedir_constructores": 30,
    "segundos_estable_demanda": 20,    # la demanda cambia solo si se mantiene este tiempo (no parpadea)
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
_agentes: dict[str, dict[str, Any]] = {}   # id → ver _entrada
_orillas: dict[str, dict[str, int]] = {
    o: {"minado": 0, "cristales": int(R["cristales_iniciales"]), "hallados": 0, "reserva": 0} for o in ORILLAS}
_metas_logradas: list[str] = []
_presentes: set[str] = set()                         # agentes que Unity tiene en la pared (último reporte)
_espacio: dict[str, int] = {o: -1 for o in ORILLAS}  # lugar libre en la pila de la mina de cada orilla
_demanda: dict[str, str] = {o: "" for o in ORILLAS}  # "minero", "constructor" o "" (equilibrada)
_candidata: dict[str, tuple[str, float]] = {o: ("", 0.0) for o in ORILLAS}
_ultimo_unity = 0.0
_sucios: set[str] = set()
_orillas_sucias = False
_bitacora_pendiente: list[tuple[str, str]] = []
_ultimo_guardado = 0.0

# Métricas para afinar el balance: por hora y orilla, y minutos de vida hasta cada nivel.
_metricas: dict[str, Any] = {"horas": {}, "niveles": {}}
_metricas_sucias = False
MAX_HORAS = 96
MAX_MUESTRAS_NIVEL = 300
METRICAS_HORA = ("minados", "cristales", "colocados", "figuras", "muestras", "mineros", "constructores",
                 "pila_llena", "reserva")


# ───────────── Cálculos ─────────────

def nivel_de(xp: int) -> int:
    return sum(1 for umbral in R["niveles"] if xp >= umbral) or 1


def _xp(e: dict[str, Any]) -> int:
    return (e["minado"] * int(R["xp_bloque_minado"]) + e["cristales"] * int(R["xp_cristal"])
            + e["bloques"] * int(R["xp_bloque_colocado"]) + e["figuras"] * int(R["xp_figura_terminada"])
            + e["xp_bono"])


def segundos_por_bloque(nivel: int) -> float:
    return float(R["segundos_por_bloque"]) / (1.0 + float(R["bono_velocidad_por_nivel"]) * (nivel - 1))


def _ts(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return time.time()


def _entrada(row: dict[str, Any]) -> dict[str, Any]:
    e = {
        "team": row.get("team", "hotel"), "nombre": row.get("agent_name", ""),
        "oficio": row.get("oficio") if row.get("oficio") in OFICIOS else "constructor",
        "minado": int(row.get("minado") or 0), "cristales": int(row.get("cristales") or 0),
        "bloques": int(row.get("blocks") or 0), "figuras": int(row.get("figuras") or 0),
        "xp_bono": int(row.get("xp_bono") or 0), "creado": _ts(row.get("created_at", "")),
        "progreso": random.random() * 0.5,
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


def _hora(team: str) -> dict[str, int]:
    """Contadores de esta hora para esa orilla (se crean al vuelo; se guardan las últimas MAX_HORAS)."""
    global _metricas_sucias
    _metricas_sucias = True
    horas = _metricas["horas"]
    clave = datetime.now().strftime("%Y-%m-%dT%H")
    if clave not in horas:
        horas[clave] = {o: {k: 0 for k in METRICAS_HORA} for o in ORILLAS}
        for vieja in sorted(horas)[:-MAX_HORAS]:
            del horas[vieja]
    return horas[clave][team]


# ───────────── Arranque y guardado ─────────────

def cargar() -> None:
    """Al arrancar: reservas, metas, métricas y los agentes recientes (los que Unity puede tener en la pared)."""
    guardado = db.get_kv("economia", None) or {}
    metricas = db.get_kv("metricas", None) or {}
    with _lock:
        for o in ORILLAS:
            _orillas[o].update({k: int(v) for k, v in (guardado.get("orillas", {}).get(o) or {}).items()
                                if k in _orillas[o]})
        _metas_logradas[:] = list(guardado.get("metas", []))
        if isinstance(metricas.get("horas"), dict):
            _metricas["horas"] = metricas["horas"]
        if isinstance(metricas.get("niveles"), dict):
            _metricas["niveles"] = metricas["niveles"]
        for row in db.recent_agents(500):
            _agentes.setdefault(row["id"], _entrada(row))
    mineros = sum(1 for e in _agentes.values() if e["oficio"] == "minero")
    log.info("Economía: %d agentes (%d mineros), cristales H/C %d/%d, reserva H/C %d/%d", len(_agentes), mineros,
             _orillas["hotel"]["cristales"], _orillas["centro"]["cristales"],
             _orillas["hotel"]["reserva"], _orillas["centro"]["reserva"])


def guardar(forzar: bool = False) -> None:
    """Escribe lo que cambió (bloqueante: main.py lo llama en un hilo)."""
    global _ultimo_guardado, _orillas_sucias, _metricas_sucias
    if not forzar and time.monotonic() - _ultimo_guardado < float(R["guardar_cada_segundos"]):
        return
    with _lock:
        _ultimo_guardado = time.monotonic()
        cambios = {i: {k: _agentes[i][k] for k in ("minado", "cristales", "figuras", "xp_bono")}
                   for i in _sucios if i in _agentes}
        _sucios.clear()
        estado = {"orillas": {o: dict(v) for o, v in _orillas.items()}, "metas": list(_metas_logradas)} \
            if _orillas_sucias else None
        _orillas_sucias = False
        metricas = json.loads(json.dumps(_metricas)) if _metricas_sucias else None
        _metricas_sucias = False
        bitacora = list(_bitacora_pendiente)
        _bitacora_pendiente.clear()
    try:
        if cambios:
            db.update_agents_many(cambios)
        if estado:
            db.set_kv("economia", estado)
        if metricas:
            db.set_kv("metricas", metricas)
        for kind, text in bitacora:
            db.log(kind, text)
    except Exception:  # noqa: BLE001 — se reintenta en el siguiente guardado
        log.exception("No se pudo guardar la economía")
        with _lock:
            _sucios.update(cambios)
            _orillas_sucias = _orillas_sucias or bool(estado)
            _metricas_sucias = _metricas_sucias or bool(metricas)


# ───────────── Oficios ─────────────

def elegir_oficio(team: str, pedido: str) -> str:
    """El que pidió o (auto) el que su orilla necesita; si está equilibrada, según fraccion_mineros."""
    if pedido in OFICIOS:
        return pedido
    with _lock:
        if _demanda.get(team):
            return _demanda[team]
        de_orilla = [e for e in _agentes.values() if e["team"] == team]
        mineros = sum(1 for e in de_orilla if e["oficio"] == "minero")
    return "minero" if mineros < float(R["fraccion_mineros"]) * (len(de_orilla) + 1) else "constructor"


def nuevo_agente(row: dict[str, Any]) -> None:
    with _lock:
        e = _agentes[row["id"]] = _entrada(row)
        e["creado"] = time.time()
        if e["oficio"] == "minero":
            e["progreso"] = float(R["progreso_inicial_minero"])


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
        e["progreso"] = float(R["progreso_inicial_minero"]) if nuevo == "minero" else 0.0
    db.update_agents_many({row["id"]: {"oficio": nuevo}})
    return True


# ───────────── Reporte de Unity, demanda y producción ─────────────

def reporte_unity(presentes: list[str], espacio: dict[str, int], reserva: dict[str, int],
                  bloques: dict[str, int], figuras: dict[str, int]) -> None:
    """
    Cada ~5 s Unity dice qué agentes tiene en la pared, cuánto lugar queda en la pila de cada mina, cuántos
    bloques hay en la reserva de cada mina y los bloques colocados y figuras terminadas de cada agente.
    """
    global _ultimo_unity, _orillas_sucias
    with _lock:
        _ultimo_unity = time.monotonic()
        _presentes.clear()
        _presentes.update(presentes)
        for o in ORILLAS:
            _espacio[o] = int(espacio.get(o, -1))
            if o in reserva and reserva[o] >= 0 and reserva[o] != _orillas[o]["reserva"]:
                _orillas[o]["reserva"] = int(reserva[o])
                _orillas_sucias = True
        for agent_id, n in bloques.items():
            e = _agentes.get(agent_id)
            if not e or n <= e["bloques"]:
                continue
            delta = n - e["bloques"]
            e["bloques"] = n
            if _demanda[e["team"]] == "constructor" and e["oficio"] == "constructor":
                e["xp_bono"] += round(delta * int(R["xp_bloque_colocado"]) * float(R["bono_demanda"]))
            _sucios.add(agent_id)
            _hora(e["team"])["colocados"] += delta
            _revisar_nivel(agent_id, e)
        for agent_id, n in figuras.items():
            e = _agentes.get(agent_id)
            if e and n > e["figuras"]:
                _hora(e["team"])["figuras"] += n - e["figuras"]
                e["figuras"] = n
                _sucios.add(agent_id)
                _revisar_nivel(agent_id, e)
        _actualizar_demanda()
        _muestrear()


def _actualizar_demanda() -> None:
    """Qué oficio le falta a cada orilla, según quién está en la pared y si la reserva se acumula."""
    meta = float(R["fraccion_mineros"])
    margen = float(R["margen_demanda"])
    ahora = time.monotonic()
    for o in ORILLAS:
        oficios = [e["oficio"] for i in _presentes if (e := _agentes.get(i)) and e["team"] == o]
        total = len(oficios)
        mineros = oficios.count("minero")
        frac = mineros / total if total else 0.0
        if not total:
            quiere = ""
        elif _orillas[o]["reserva"] >= int(R["reserva_para_pedir_constructores"]) and _espacio[o] == 0:
            quiere = "constructor"     # la mina produce más de lo que se alcanza a construir
        elif mineros == 0 or frac < meta - margen:
            quiere = "minero"
        elif frac > meta + margen * 1.5:
            quiere = "constructor"
        else:
            quiere = ""
        # Solo cambia si la nueva demanda se mantiene un rato: no parpadea con cada reporte.
        if quiere != _candidata[o][0]:
            _candidata[o] = (quiere, ahora)
        if quiere != _demanda[o] and ahora - _candidata[o][1] >= float(R["segundos_estable_demanda"]):
            _demanda[o] = quiere
            if quiere:
                plural = "mineros" if quiere == "minero" else "constructores"
                _bitacora_pendiente.append(("oficio", f"La orilla {o.capitalize()} necesita {plural}: "
                                                      f"ese oficio da más experiencia por un rato."))


def _muestrear() -> None:
    for o in ORILLAS:
        h = _hora(o)
        h["muestras"] += 1
        for i in _presentes:
            e = _agentes.get(i)
            if e and e["team"] == o:
                h["mineros" if e["oficio"] == "minero" else "constructores"] += 1
        if _espacio[o] == 0:
            h["pila_llena"] += 1
        h["reserva"] = max(h["reserva"], _orillas[o]["reserva"])


def paso(dt: float) -> None:
    """Avanza la mina dt segundos (lo llama main.py cada segundo)."""
    with _lock:
        if time.monotonic() - _ultimo_unity > float(R["unity_vivo_segundos"]):
            return   # sin pared no hay mina: no se cuentan bloques que nadie vio
        dt = min(max(dt, 0.0), 5.0)
        for agent_id in list(_presentes):
            e = _agentes.get(agent_id)
            if not e or e["oficio"] != "minero":
                continue
            e["progreso"] += dt / segundos_por_bloque(e["nivel"])
            if e["progreso"] >= 1.0:
                e["progreso"] -= 1.0
                _extraer(agent_id, e)


def _extraer(agent_id: str, e: dict[str, Any]) -> None:
    global _orillas_sucias
    o = _orillas[e["team"]]
    prob = float(R["prob_cristal"]) + float(R["prob_cristal_por_nivel"]) * (e["nivel"] - 1)
    asegurado = e["cristales"] == 0 and e["minado"] + 1 >= int(R["cristal_asegurado_en"])
    cristal = asegurado or random.random() < prob
    e["minado"] += 1
    o["minado"] += 1
    if _demanda[e["team"]] == "minero":
        e["xp_bono"] += round(int(R["xp_bloque_minado"]) * float(R["bono_demanda"]))
    h = _hora(e["team"])
    h["minados"] += 1
    if cristal:
        e["cristales"] += 1
        o["cristales"] += 1
        o["hallados"] += 1
        h["cristales"] += 1
    _sucios.add(agent_id)
    _orillas_sucias = True
    # Unity decide si el bloque va a la pila o a la reserva de la mina (según el lugar que tenga).
    eventos.push("mined", agent_id=agent_id, team=e["team"], name=e["nombre"], count=1, crystal=int(cristal))
    _revisar_nivel(agent_id, e)
    _revisar_metas()


def _revisar_nivel(agent_id: str, e: dict[str, Any]) -> None:
    nivel = nivel_de(_xp(e))
    if nivel <= e["nivel"]:
        return
    anterior, e["nivel"] = e["nivel"], nivel
    minutos = round((time.time() - e["creado"]) / 60, 1)
    for n in range(anterior + 1, nivel + 1):
        muestras = _metricas["niveles"].setdefault(str(n), [])
        muestras.append(minutos)
        del muestras[:-MAX_MUESTRAS_NIVEL]
    que = "minero" if e["oficio"] == "minero" else "constructor"
    eventos.push("level", agent_id=agent_id, team=e["team"], name=e["nombre"], level=nivel,
                 text=f"¡Subí a nivel {nivel}!", job=e["oficio"])
    if nivel >= int(R["nivel_minimo_bitacora"]):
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


def reservas() -> dict[str, int]:
    """Bloques en la reserva de cada mina (Unity los recupera si se reinicia)."""
    with _lock:
        return {o: v["reserva"] for o, v in _orillas.items()}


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
    """Para la bitácora: reservas de cada orilla, mineros trabajando, demanda y la meta en curso."""
    with _lock:
        mineros = {o: sum(1 for i in _presentes if (e := _agentes.get(i)) and e["oficio"] == "minero" and e["team"] == o)
                   for o in ORILLAS}
        return {
            "orillas": {o: {**v, "mineros": mineros[o], "demanda": _demanda[o]} for o, v in _orillas.items()},
            "minado_total": sum(o["minado"] for o in _orillas.values()),
            "meta": meta_actual(),
            "metas_logradas": len(_metas_logradas),
            "costo_color": int(R["costo_color"]),
            "bono_demanda": round(float(R["bono_demanda"]) * 100),
            "mina_activa": time.monotonic() - _ultimo_unity <= float(R["unity_vivo_segundos"]),
        }


def perfil(row: dict[str, Any]) -> dict[str, Any]:
    """Oficio, nivel, experiencia y lo que necesita su orilla (para su celular)."""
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
            "minado": e["minado"], "cristales": e["cristales"], "figuras": e["figuras"],
            "cristales_orilla": _orillas[e["team"]]["cristales"],
            "demanda": _demanda[e["team"]], "bono_demanda": round(float(R["bono_demanda"]) * 100),
        }


def recalcular_niveles() -> None:
    """Cambiaron los umbrales de nivel (panel): cada agente queda en el nivel que le toca, sin anunciarlo."""
    with _lock:
        for e in _agentes.values():
            e["nivel"] = nivel_de(_xp(e))


def conteo_oficios() -> dict[str, dict[str, int]]:
    """Agentes conocidos (sembrados recientes) por orilla y oficio, estén o no en la pared."""
    with _lock:
        out = {o: {"minero": 0, "constructor": 0} for o in ORILLAS}
        for e in _agentes.values():
            out.setdefault(e["team"], {"minero": 0, "constructor": 0})[e["oficio"]] += 1
        return out


def mineros_en_orilla(team: str, excepto: str = "") -> int:
    with _lock:
        return sum(1 for i, e in _agentes.items() if e["team"] == team and e["oficio"] == "minero" and i != excepto)


def es_minero(agent_id: str, row: Optional[dict[str, Any]] = None) -> bool:
    """Oficio actual (la memoria va por delante de la base)."""
    with _lock:
        e = _agentes.get(agent_id)
        if e:
            return e["oficio"] == "minero"
    return bool(row and row.get("oficio") == "minero")


def nivel(agent_id: str) -> int:
    with _lock:
        e = _agentes.get(agent_id)
        return e["nivel"] if e else 1


def metricas() -> dict[str, Any]:
    """
    Resumen para afinar economia.json: por hora y orilla (bloques minados y colocados, mineros y constructores
    promedio en la pared, % del tiempo con la pila llena, reserva máxima) y minutos de vida hasta cada nivel.
    """
    with _lock:
        horas = []
        for clave in sorted(_metricas["horas"]):
            fila: dict[str, Any] = {"hora": clave}
            for o, h in _metricas["horas"][clave].items():
                m = max(1, h["muestras"])
                fila[o] = {
                    "minados": h["minados"], "cristales": h["cristales"], "colocados": h["colocados"],
                    "figuras": h["figuras"],
                    "mineros_prom": round(h["mineros"] / m, 1), "constructores_prom": round(h["constructores"] / m, 1),
                    "pila_llena_pct": round(100 * h["pila_llena"] / m), "reserva_max": h["reserva"],
                }
            horas.append(fila)
        niveles = {n: {"agentes": len(v), "mediana_min": round(statistics.median(v), 1),
                       "min": min(v), "max": max(v)}
                   for n, v in sorted(_metricas["niveles"].items(), key=lambda kv: int(kv[0])) if v}
        agentes = list(_agentes.values())
        return {
            "reglas": {k: v for k, v in R.items() if k != "metas"},
            "horas": horas,
            "minutos_hasta_nivel": niveles,
            "agentes": {"total": len(agentes), "mineros": sum(1 for e in agentes if e["oficio"] == "minero"),
                        "por_nivel": {str(n): sum(1 for e in agentes if e["nivel"] == n)
                                      for n in range(1, len(R["niveles"]) + 1)}},
            "estado": estado(),
        }
