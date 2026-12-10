"""
Ajustes que se cambian en vivo desde el panel de administración (/admin), sin redesplegar.

Cada parámetro se define una sola vez en CAMPOS (grupo, tipo, rango, explicación) y el panel se arma solo.
Se guardan en la base (state/ajustes) solo los valores que difieren de los de fábrica:
  · los de la economía parten de economia.json y se aplican sobre economia.R;
  · los límites (por dispositivo, por orilla, por IP) y los de la pared (Unity) parten de DEFAULTS.
Unity pide los suyos en /api/unity/config al arrancar y cada vez que llega el evento "config".
"""
import copy
import logging
import secrets
import threading
from typing import Any

from . import db, economia
from .config import settings

log = logging.getLogger("ciudad.ajustes")

# (clave, grupo, etiqueta, tipo, mínimo, máximo, ayuda). tipo: int | float | niveles
CAMPOS: list[tuple[str, str, str, str, float, float, str]] = [
    # Agentes por dispositivo y por tipo
    ("max_agentes_por_dispositivo", "agentes", "Agentes por celular", "int", 0, 50,
     "Cuántos agentes puede sembrar un mismo celular (0 = sin límite)."),
    ("max_mineros_por_dispositivo", "agentes", "Mineros por celular", "int", 0, 50,
     "Cuántos de esos agentes pueden ser mineros a la vez (0 = sin límite)."),
    ("max_mineros_por_orilla", "agentes", "Mineros por orilla", "int", 0, 500,
     "Tope de mineros en cada orilla, contando todos los celulares (0 = sin límite)."),
    ("fraccion_mineros", "agentes", "Fracción de mineros", "float", 0, 1,
     "Qué parte de cada orilla debería minar: guía «que elija la ciudad» y la demanda (0,35 = 35 %)."),
    ("sembrados_por_ip", "agentes", "Siembras por red cada 10 min", "int", 1, 500,
     "Freno contra abusos por IP. En el wifi del evento mucha gente comparte la IP: mejor un número alto."),
    ("tareas_por_ip", "agentes", "Tareas por red cada 5 min", "int", 1, 1000,
     "Freno contra abusos por IP para las tareas que se envían desde los celulares."),
    # Mina
    ("segundos_por_bloque", "mina", "Segundos por bloque (nivel 1)", "float", 1, 600,
     "Cuánto tarda un minero de nivel 1 en sacar un bloque."),
    ("bono_velocidad_por_nivel", "mina", "Velocidad extra por nivel", "float", 0, 2,
     "0,2 = cada nivel pica un 20 % más rápido."),
    ("progreso_inicial_minero", "mina", "Arranque del primer bloque", "float", 0, 0.99,
     "Qué tan rápido sale el primer bloque al volverse minero (0,6 = ya lleva el 60 %)."),
    # Cristales
    ("prob_cristal", "cristales", "Probabilidad de cristal", "float", 0, 1,
     "Probabilidad de que un bloque traiga además un cristal de color (0,12 = 12 %)."),
    ("prob_cristal_por_nivel", "cristales", "Probabilidad extra por nivel", "float", 0, 1,
     "Se suma por cada nivel del minero."),
    ("cristal_asegurado_en", "cristales", "Primer cristal asegurado en el bloque", "int", 0, 100,
     "Si a un minero no le salió ninguno, el cristal llega a más tardar en este bloque (0 = sin asegurar)."),
    ("costo_color", "cristales", "Costo de pintar", "int", 0, 100,
     "Cristales de la orilla para pintar una figura de un color nuevo (0 = gratis)."),
    # Experiencia y niveles
    ("xp_bloque_minado", "niveles", "XP por bloque minado", "int", 0, 1000, ""),
    ("xp_cristal", "niveles", "XP por cristal hallado", "int", 0, 1000, ""),
    ("xp_bloque_colocado", "niveles", "XP por bloque colocado", "int", 0, 1000, ""),
    ("xp_figura_terminada", "niveles", "XP por figura terminada", "int", 0, 10000, "A cada integrante del equipo."),
    ("niveles", "niveles", "Experiencia para cada nivel", "niveles", 0, 1_000_000,
     "Separados por comas, del nivel 1 en adelante. Ej.: 0, 40, 200, 900, 3000."),
    ("nivel_minimo_bitacora", "niveles", "Nivel mínimo que se anuncia", "int", 1, 20,
     "Los niveles más bajos no se anuncian en la bitácora (sí sobre el agente)."),
    # Demanda
    ("bono_demanda", "demanda", "Bono por el oficio que falta", "float", 0, 5,
     "0,5 = +50 % de experiencia en el oficio que necesita la orilla."),
    ("margen_demanda", "demanda", "Margen de la demanda", "float", 0, 0.5,
     "Cuánto puede alejarse la orilla de la fracción de mineros antes de pedir un oficio."),
    ("reserva_para_pedir_constructores", "demanda", "Reserva que pide constructores", "int", 1, 10000,
     "Con la pila llena y esta reserva en la mina, la orilla pide constructores."),
    ("segundos_estable_demanda", "demanda", "Segundos para cambiar la demanda", "int", 0, 600,
     "La demanda cambia solo si se mantiene este tiempo (no parpadea)."),
    # Pared (Unity)
    ("unity_max_agentes", "pared", "Agentes en la pared", "int", 10, 200,
     "Máximo de agentes en pantalla (incluye los de la ciudad, que se retiran para dar lugar)."),
    ("unity_mineros_ciudad", "pared", "Mineros de la ciudad por mina", "int", 0, 20,
     "Trabajan mientras no haya mineros de visitantes; cada minero de visitante releva a uno."),
    ("unity_max_mineros_ciudad", "pared", "Máximo de mineros de la ciudad", "int", 0, 30,
     "Tope por mina (la tecla K agrega uno)."),
    ("unity_segundos_bloque_ciudad", "pared", "Segundos por bloque (mineros de la ciudad)", "float", 1, 600, ""),
    ("unity_trafico_segundos", "pared", "Tráfico simulado (segundos)", "float", 0, 600,
     "Cada cuántos segundos llega en promedio una persona simulada a cada estación (0 = apagado)."),
    # Consejo
    ("consejo_cada_segundos", "consejo", "Consejo cada (segundos)", "float", 10, 3600,
     "Cada cuánto se reúne el consejo de agentes (con IA, cada reunión es una consulta a Gemini)."),
]

GRUPOS = {
    "agentes": "Agentes por celular y por tipo",
    "mina": "Mina y producción",
    "cristales": "Cristales y color",
    "niveles": "Experiencia y niveles",
    "demanda": "Lo que necesita cada orilla",
    "pared": "Pared (Unity)",
    "consejo": "Consejo de agentes",
}

DEFAULTS: dict[str, Any] = {
    "max_agentes_por_dispositivo": 3,
    "max_mineros_por_dispositivo": 2,
    "max_mineros_por_orilla": 0,
    "sembrados_por_ip": 30,
    "tareas_por_ip": 60,
    "unity_max_agentes": 60,
    "unity_mineros_ciudad": 3,
    "unity_max_mineros_ciudad": 8,
    "unity_segundos_bloque_ciudad": 8.0,
    "unity_trafico_segundos": 10.0,
    "consejo_cada_segundos": settings.council_interval,
}

_ESPEC = {c[0]: c for c in CAMPOS}
_FABRICA_ECONOMIA = copy.deepcopy(economia.R)    # economia.json tal cual se leyó al arrancar
_lock = threading.Lock()
_propios: dict[str, Any] = dict(DEFAULTS)         # los que no son de la economía
_cambiados: dict[str, Any] = {}                   # lo que difiere de fábrica (se guarda en la base)


def _fabrica(clave: str) -> Any:
    return copy.deepcopy(_FABRICA_ECONOMIA.get(clave, DEFAULTS.get(clave)))


def valor(clave: str) -> Any:
    if clave == "metas" or clave in economia.R and clave not in DEFAULTS:
        return economia.R[clave]
    return _propios[clave]


def _validar(clave: str, v: Any) -> Any:
    _, _, etiqueta, tipo, lo, hi, _ = _ESPEC[clave]
    try:
        if tipo == "niveles":
            partes = v if isinstance(v, list) else str(v).replace(";", ",").split(",")
            niveles = sorted({int(float(str(x).strip())) for x in partes if str(x).strip()})
            if not niveles or niveles[0] != 0 or len(niveles) < 2 or niveles[-1] > hi:
                raise ValueError
            return niveles
        num = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"«{etiqueta}»: valor inválido") from None
    if not lo <= num <= hi:
        raise ValueError(f"«{etiqueta}» debe estar entre {lo:g} y {hi:g}")
    return int(round(num)) if tipo == "int" else round(num, 4)


def _validar_metas(metas: Any) -> list[dict[str, Any]]:
    if not isinstance(metas, list) or len(metas) > 30:
        raise ValueError("Metas: lista inválida (máximo 30)")
    out, vistos = [], set()
    for m in metas:
        texto = str(m.get("texto", "")).strip()[:120]
        try:
            objetivo = int(float(m.get("objetivo", 0)))
            premio = int(float(m.get("recompensa_cristales", 0)))
        except (TypeError, ValueError):
            raise ValueError(f"Meta «{texto or '?'}»: números inválidos") from None
        if not texto or objetivo < 1 or not 0 <= premio <= 1000:
            raise ValueError(f"Meta «{texto or '?'}»: necesita texto, un objetivo de al menos 1 bloque y un premio de 0 a 1000")
        mid = str(m.get("id") or "").strip()[:40] or "meta-" + secrets.token_hex(3)
        if mid in vistos:
            mid = "meta-" + secrets.token_hex(3)
        vistos.add(mid)
        out.append({"id": mid, "texto": texto, "objetivo": objetivo, "recompensa_cristales": premio})
    return sorted(out, key=lambda m: m["objetivo"])


def _aplicar(valores: dict[str, Any]) -> list[str]:
    """Pone los valores en su lugar. Devuelve las claves que cambiaron."""
    cambiaron = []
    for clave, v in valores.items():
        if valor(clave) == v:
            continue
        cambiaron.append(clave)
        if clave in DEFAULTS:
            _propios[clave] = v
        else:
            economia.R[clave] = v
        if v == _fabrica(clave):
            _cambiados.pop(clave, None)
        else:
            _cambiados[clave] = v
    if "niveles" in cambiaron:
        economia.recalcular_niveles()
    return cambiaron


def cargar() -> None:
    """Al arrancar: lo guardado en el panel por encima de los valores de fábrica."""
    guardado = db.get_kv("ajustes", None) or {}
    validos = {}
    for clave, v in guardado.items():
        try:
            validos[clave] = _validar_metas(v) if clave == "metas" else _validar(clave, v)
        except (KeyError, ValueError) as e:
            log.warning("Ajuste guardado ignorado (%s): %s", clave, e)
    with _lock:
        _aplicar(validos)
    if validos:
        log.info("Ajustes del panel: %s", ", ".join(sorted(validos)))


def actualizar(valores: dict[str, Any], metas: Any = None) -> list[str]:
    """Valida todo primero (si algo falla no cambia nada), aplica y guarda. Devuelve lo que cambió."""
    nuevos = {}
    for clave, v in (valores or {}).items():
        if clave not in _ESPEC:
            raise ValueError(f"Parámetro desconocido: {clave}")
        nuevos[clave] = _validar(clave, v)
    if metas is not None:
        nuevos["metas"] = _validar_metas(metas)
    with _lock:
        cambiaron = _aplicar(nuevos)
        guardar = dict(_cambiados)
    if cambiaron:
        db.set_kv("ajustes", guardar)
    return cambiaron


def restablecer() -> list[str]:
    """Vuelve todo a fábrica (economia.json y DEFAULTS)."""
    with _lock:
        claves = [c[0] for c in CAMPOS] + ["metas"]
        cambiaron = _aplicar({c: _fabrica(c) for c in claves})
        _cambiados.clear()
    db.set_kv("ajustes", {})
    return cambiaron


def panel() -> dict[str, Any]:
    """Lo que necesita el panel: grupos con sus campos, valores actuales y de fábrica, y las metas."""
    grupos = []
    for gid, titulo in GRUPOS.items():
        campos = []
        for clave, grupo, etiqueta, tipo, lo, hi, ayuda in CAMPOS:
            if grupo != gid:
                continue
            campos.append({"clave": clave, "etiqueta": etiqueta, "tipo": tipo, "min": lo, "max": hi, "ayuda": ayuda,
                           "valor": valor(clave), "fabrica": _fabrica(clave), "cambiado": clave in _cambiados})
        grupos.append({"id": gid, "titulo": titulo, "campos": campos})
    return {"grupos": grupos, "metas": valor("metas"), "metas_cambiadas": "metas" in _cambiados}


def unity() -> dict[str, Any]:
    """Lo que aplica la pared: /api/unity/config."""
    return {
        "max_agents": int(_propios["unity_max_agentes"]),
        "city_miners": int(_propios["unity_mineros_ciudad"]),
        "max_city_miners": int(_propios["unity_max_mineros_ciudad"]),
        "city_seconds_per_block": float(_propios["unity_segundos_bloque_ciudad"]),
        "traffic_seconds": float(_propios["unity_trafico_segundos"]),
    }


CLAVES_UNITY = {c[0] for c in CAMPOS if c[1] == "pared"}
