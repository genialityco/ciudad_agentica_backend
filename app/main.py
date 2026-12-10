"""
Servidor de Ciudad Agéntica.

  Celulares (QR)       →  /sembrar, /agente/{id}             (web)
  Lector de escarapela →  /estacion?n=1                      (web en el PC de cada estación)
  Pantallas / prensa   →  /bitacora                          (web)
  Unity                →  GET /api/unity/events, POST /api/unity/state

Base de datos: Firebase Firestore (o SQLite de respaldo), ver db.py.
Correr:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
import asyncio
import csv
import io
import logging
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import segno
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import ajustes, db, economia, eventos, figuras, ia
from .config import settings
from .schemas import AgentOut, EnergiaIn, EstadoCiudad, SembrarIn, TareaIn, TareaOut

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ciudad")

STATIC = Path(__file__).parent / "static"
run = asyncio.to_thread  # las llamadas a la base de datos son bloqueantes: van en un hilo


# ───────────── Consejo de agentes (tarea de fondo) ─────────────

async def council_loop() -> None:
    await asyncio.sleep(5)
    while True:
        try:
            await run_council()
        except Exception:  # noqa: BLE001
            log.exception("Error en el consejo")
        await asyncio.sleep(max(10.0, float(ajustes.valor("consejo_cada_segundos"))))


async def run_council() -> dict:
    estado = db.get_kv("city_state", {})
    agentes = await run(db.recent_agents, 20)
    tareas = await run(db.recent_tasks, 8)
    bitacora = [r["text"] for r in db.logbook(5)][::-1]
    foco_prev = tuple(db.get_kv("focus", [0.5, 0.5]))
    d = await ia.reunir_consejo(estado, agentes, tareas, bitacora, foco_prev)  # type: ignore[arg-type]

    await run(db.set_kv, "focus", [round(d["foco_hotel"], 3), round(d["foco_centro"], 3)])
    for entrada in d["bitacora"]:
        await run(db.log, "consejo", entrada)
    disputa = d.get("disputa")
    eventos.push(
        "council",
        focus_hotel=round(d["foco_hotel"], 3),
        focus_centro=round(d["foco_centro"], 3),
        text=" ".join(d["bitacora"]),
        agent_id=disputa["a"] if disputa else "",
        other_id=disputa["b"] if disputa else "",
    )
    if disputa:
        nombres = {a["id"]: a["agent_name"] for a in agentes}
        if disputa["a"] in nombres and disputa["b"] in nombres:
            await run(db.log, "disputa", f"{nombres[disputa['a']]} y {nombres[disputa['b']]} discuten: {disputa['motivo']}.")
    log.info("Consejo (%s): %s", "IA" if d.get("ai") else "reglas", d["bitacora"])
    return d


# ───────────── Mina (economía, tarea de fondo) ─────────────

async def economia_loop() -> None:
    """Cada segundo avanzan los mineros; lo que cambió se guarda cada pocos segundos (en un hilo)."""
    ultimo = time.monotonic()
    while True:
        await asyncio.sleep(1.0)
        ahora = time.monotonic()
        try:
            economia.paso(ahora - ultimo)
            await run(economia.guardar)
        except Exception:  # noqa: BLE001
            log.exception("Error en la economía")
        ultimo = ahora


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run(db.init)
    await run(ajustes.cargar)      # lo guardado en el panel /admin, por encima de economia.json
    await run(economia.cargar)
    destino = f"Firestore ({settings.firestore_root})" if db.BACKEND == "firestore" else f"SQLite ({settings.db_path})"
    log.info("Base de datos: %s", destino)
    log.info("IA: %s", f"Gemini ({settings.gemini_model})" if settings.ai_enabled else "desactivada (sin GOOGLE_API_KEY): se usan reglas")
    task = asyncio.create_task(council_loop())
    mina = asyncio.create_task(economia_loop())
    yield
    task.cancel()
    mina.cancel()
    await run(economia.guardar, True)


app = FastAPI(title="Ciudad Agéntica", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/healthz", include_in_schema=False)
def healthz():
    """Para el chequeo de salud de App Platform (o cualquier monitor)."""
    return {"ok": True}


# ───────────── Utilidades ─────────────

_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(request: Request, key: str, max_hits: int, window_s: float) -> None:
    ip = request.client.host if request.client else "?"
    q = _hits[f"{key}:{ip}"]
    t = time.monotonic()
    while q and t - q[0] > window_s:
        q.popleft()
    if len(q) >= max_hits:
        raise HTTPException(429, "Demasiadas solicitudes, intenta en un momento.")
    q.append(t)


def check_unity(token: Optional[str]) -> None:
    if settings.unity_token and not secrets.compare_digest(token or "", settings.unity_token):
        raise HTTPException(401, "Token de Unity inválido")


def check_admin(token: str) -> None:
    if not settings.admin_token:
        raise HTTPException(401, "El panel está desactivado: define ADMIN_TOKEN en el servidor.")
    if not secrets.compare_digest(token or "", settings.admin_token):
        raise HTTPException(401, "Token inválido")


def admin_token(request: Request, token: str = "") -> str:
    """El token de administración llega en la cabecera X-Admin-Token (panel) o en ?token= (enlaces)."""
    return request.headers.get("x-admin-token") or token


# ───────────── Celulares: identificación y límites ─────────────
# Cada navegador recibe una cookie con un código al azar la primera vez que siembra: así se cuentan los
# agentes y mineros de cada celular. No es infalible (modo incógnito, borrar datos), pero frena el abuso
# casual sin pedir datos personales.

COOKIE_DISPOSITIVO = "ca_dispositivo"


def dispositivo(request: Request) -> str:
    d = request.cookies.get(COOKIE_DISPOSITIVO, "")
    return d if 8 <= len(d) <= 40 and d.replace("-", "").replace("_", "").isalnum() else ""


def poner_cookie_dispositivo(request: Request, response: Response, d: str) -> None:
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE_DISPOSITIVO, d, max_age=30 * 24 * 3600, httponly=True, samesite="lax", secure=https)


async def puede_minar(row: dict[str, Any]) -> str:
    """'' si el agente puede volverse minero; si no, el motivo (límite por celular o por orilla)."""
    tope_orilla = int(ajustes.valor("max_mineros_por_orilla"))
    if tope_orilla and economia.mineros_en_orilla(row["team"], excepto=row.get("id", "")) >= tope_orilla:
        return (f"La mina de la orilla {row['team'].capitalize()} está completa "
                f"({tope_orilla} {'minero' if tope_orilla == 1 else 'mineros'}). ¡Sigo construyendo!")
    tope_cel = int(ajustes.valor("max_mineros_por_dispositivo"))
    if tope_cel and row.get("device"):
        propios = await run(db.agents_by_device, row["device"], 60)
        mineros = sum(1 for a in propios if a["id"] != row.get("id") and economia.es_minero(a["id"], a))
        if mineros >= tope_cel:
            return f"Tu celular ya tiene {mineros} {'minero' if mineros == 1 else 'mineros'} (máximo {tope_cel}). ¡Sigo construyendo!"
    return ""


def agent_out(r: dict[str, Any]) -> AgentOut:
    return AgentOut(
        id=r["id"], orilla=r["team"], nombre_agente=r["agent_name"], nombre_persona=r["owner_name"],
        rol=r["role"], color=r["color"], personalidad=r["personality"], saludo=r["greeting"],
        bloques=r.get("blocks", 0), creado=r["created_at"],
        **economia.perfil(r), costo_color=int(economia.R["costo_color"]), meta=economia.meta_actual(),
    )


def base_url(request: Request) -> str:
    return settings.public_base_url or str(request.base_url).rstrip("/")


# ───────────── Páginas ─────────────

@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/sembrar")


@app.get("/sembrar", include_in_schema=False)
def page_sembrar():
    return FileResponse(STATIC / "sembrar.html")


@app.get("/agente/{agent_id}", include_in_schema=False)
def page_agente(agent_id: str):
    return FileResponse(STATIC / "agente.html")


@app.get("/estacion", include_in_schema=False)
def page_estacion():
    return FileResponse(STATIC / "estacion.html")


@app.get("/bitacora", include_in_schema=False)
def page_bitacora():
    return FileResponse(STATIC / "bitacora.html")


@app.get("/qr", include_in_schema=False)
def page_qr():
    return FileResponse(STATIC / "qr.html")


# ───────────── API web ─────────────

@app.post("/api/agents", response_model=AgentOut)
async def sembrar(body: SembrarIn, request: Request, response: Response):
    """Se llama cuando alguien escanea el QR y siembra su agente."""
    rate_limit(request, "sembrar", int(ajustes.valor("sembrados_por_ip")), 600)
    if body.contacto and not body.acepta_datos:
        raise HTTPException(400, "Para guardar tu contacto necesitamos tu autorización.")

    orilla = body.orilla
    if orilla == "auto":
        c = await run(db.count_by_team)
        orilla = "hotel" if c["hotel"] <= c["centro"] else "centro"

    # Límite de agentes por celular (cookie). Sin cookie es su primer agente: se le da una.
    disp = dispositivo(request)
    tope = int(ajustes.valor("max_agentes_por_dispositivo"))
    if disp and tope:
        propios = await run(db.agents_by_device, disp, tope + 1)
        if len(propios) >= tope:
            raise HTTPException(400, f"Este celular ya sembró {len(propios)} {'agente' if len(propios) == 1 else 'agentes'} "
                                     f"(máximo {tope}). Puedes seguir dándoles tareas: están en «Tus agentes».")
    disp = disp or secrets.token_urlsafe(12)
    poner_cookie_dispositivo(request, response, disp)

    agent_id = secrets.token_hex(4)
    oficio = economia.elegir_oficio(orilla, body.oficio)
    if oficio == "minero":
        motivo = await puede_minar({"id": agent_id, "team": orilla, "device": disp})
        if motivo and body.oficio == "minero":
            raise HTTPException(400, motivo.replace(" ¡Sigo construyendo!", " Elige constructor."))
        if motivo:
            oficio = "constructor"
    perfil = await ia.crear_perfil(orilla, body.nombre_agente.strip(), body.aporte.strip(), agent_id)

    agente = {
        "id": agent_id, "created_at": db.now(), "team": orilla,
        "agent_name": perfil["agent_name"], "owner_name": body.nombre_persona.strip(),
        "contact": body.contacto.strip() if body.acepta_datos else "", "consent": int(body.acepta_datos),
        "badge": body.escarapela.strip().upper(), "instruction": body.aporte.strip(),
        "role": perfil["role"], "color": perfil["color"],
        "personality": perfil["personality"], "greeting": perfil["greeting"], "blocks": 0,
        "oficio": oficio, "device": disp,
    }
    await run(db.insert_agent, agente)
    economia.nuevo_agente(agente)
    eventos.push("agent_seeded", agent_id=agent_id, team=orilla, name=perfil["agent_name"],
                 role=perfil["role"], color=perfil["color"], text=perfil["greeting"], job=oficio, level=1)
    como = " como minero" if oficio == "minero" else ""
    await run(db.log, "nacimiento", f"Nace {perfil['agent_name']} en la orilla {orilla.capitalize()}{como}: «{perfil['greeting']}»")
    return agent_out(agente)


@app.get("/api/mis-agentes")
async def mis_agentes(request: Request):
    """Los agentes que sembró este celular (por su cookie), para volver a ellos."""
    disp = dispositivo(request)
    filas = await run(db.agents_by_device, disp, 60) if disp else []
    return {"agentes": [{"id": r["id"], "nombre": r["agent_name"], "orilla": r["team"], "color": r["color"],
                         "oficio": economia.oficio(r)} for r in filas],
            "maximo": int(ajustes.valor("max_agentes_por_dispositivo"))}


@app.get("/api/agents/{agent_id}", response_model=AgentOut)
def ver_agente(agent_id: str):
    r = db.get_agent(agent_id)
    if not r:
        raise HTTPException(404, "Ese agente no existe")
    out = agent_out(r)
    obra = db.get_obra(r.get("obra") or "") if r.get("obra") else None
    if obra and obra.get("active"):
        nombres = []
        for m in obra.get("members", []):
            a = r if m == agent_id else db.get_agent(m)
            if a:
                nombres.append(a["agent_name"])
        out.obra = obra["code"]
        out.obra_figura = obra.get("figure", "")
        out.obra_dueno = obra.get("owner_name", "")
        out.obra_es_mia = obra.get("owner_id") == agent_id
        out.equipo = nombres
    return out


# ───────────── Obras en equipo ─────────────
# Cada figura nueva abre una obra con un código (CORAL-42). Otros agentes se unen con /unirme CÓDIGO
# (o "ayuda a <nombre>") y construyen la misma figura en paralelo. Máximo figuras.MAX_EQUIPO agentes.

_obras_lock = asyncio.Lock()   # una sola instancia del servidor: basta con un candado en memoria


async def _obra_activa(code: str) -> Optional[dict[str, Any]]:
    if not code:
        return None
    o = await run(db.get_obra, code)
    return o if o and o.get("active") else None


async def _nueva_obra(r: dict[str, Any], figura: str, place: str) -> str:
    for _ in range(30):
        code = figuras.nuevo_codigo()
        if not await _obra_activa(code):
            break
    await run(db.create_obra, {"code": code, "owner_id": r["id"], "owner_name": r["agent_name"], "team": r["team"],
                               "figure": figura, "place": place, "members": [r["id"]]})
    await run(db.set_agent_obra, r["id"], code, r["id"])
    return code


async def _cerrar_obra(obra: dict[str, Any]) -> None:
    """El dueño deshace o cambia su figura: los ayudantes quedan libres."""
    await run(db.update_obra, obra["code"], {"active": False})
    for m in obra.get("members", []):
        if m != obra["owner_id"]:
            await run(db.set_agent_obra, m, "", "")
            eventos.push("leave", agent_id=m, text="", obra=obra["code"])


async def _obra_por_objetivo(objetivo: str) -> Optional[dict[str, Any]]:
    """Busca la obra por código (CORAL-42) o por el nombre del agente que la construye o ayuda."""
    code = figuras.buscar_codigo(objetivo)
    if code:
        return await _obra_activa(code)
    buscado = figuras.normalizar_nombre(objetivo)
    if len(buscado) < 3:
        return None
    mejor, largo = None, 0
    for a in await run(db.recent_agents, 300):
        n = figuras.normalizar_nombre(a.get("agent_name", ""))
        if len(n) >= 3 and n in buscado and len(n) > largo and a.get("obra"):
            mejor, largo = a, len(n)
    return await _obra_activa(mejor["obra"]) if mejor else None


async def _unirse(r: dict[str, Any], res: dict[str, Any], mi_obra: Optional[dict[str, Any]], soy_dueno: bool):
    agent_id = r["id"]
    obra = await _obra_por_objetivo(res.get("objetivo", ""))
    if not obra:
        return "No encuentro esa obra. Pídele a tu amigo el código, por ejemplo CORAL-42.", None
    que = figuras.describir_figura(obra["figure"], articulo=False)
    if obra["owner_id"] == agent_id:
        return f"¡La obra {obra['code']} ya es mía!", None
    if agent_id in obra.get("members", []):
        return f"¡Ya estoy ayudando en la obra {obra['code']}!", None
    if len(obra.get("members", [])) >= figuras.MAX_EQUIPO:
        return f"La obra {obra['code']} ya tiene equipo completo ({figuras.MAX_EQUIPO} agentes).", None

    if soy_dueno and mi_obra:
        await _cerrar_obra(mi_obra)                  # deja su propia figura para ayudar
        await run(db.set_role, agent_id, r["role"], "", "")
    elif mi_obra:
        await run(db.remove_obra_member, mi_obra["code"], agent_id)
    await run(db.add_obra_member, obra["code"], agent_id)
    await run(db.set_agent_obra, agent_id, obra["code"], obra["owner_id"])
    reply = res["reply"] or f"¡Me uno a la obra {obra['code']}! Ayudo a {obra['owner_name']} con su {que}."
    eventos.push("join", agent_id=agent_id, other_id=obra["owner_id"], text=reply, obra=obra["code"],
                 name=r["agent_name"])
    await run(db.log, "equipo", f"{r['agent_name']} se une a {obra['owner_name']} para construir su {que} en equipo.")
    return reply, obra["code"]


async def _salir(r: dict[str, Any], res: dict[str, Any], mi_obra: Optional[dict[str, Any]], soy_dueno: bool):
    if not mi_obra:
        return "No estoy en ninguna obra en equipo."
    if soy_dueno:
        return "Esa obra es mía: para deshacerla usa /quitar."
    await run(db.remove_obra_member, mi_obra["code"], r["id"])
    await run(db.set_agent_obra, r["id"], "", "")
    reply = res["reply"] or f"Listo, dejo la obra {mi_obra['code']}."
    eventos.push("leave", agent_id=r["id"], text=reply, obra=mi_obra["code"])
    return reply


@app.post("/api/agents/{agent_id}/tarea", response_model=TareaOut)
async def asignar_tarea(agent_id: str, body: TareaIn, request: Request):
    rate_limit(request, "tarea", int(ajustes.valor("tareas_por_ip")), 300)
    r = await run(db.get_agent, agent_id)
    if not r:
        raise HTTPException(404, "Ese agente no existe")
    texto = body.texto.strip()
    r = {**r, "oficio": economia.oficio(r)}
    res = await ia.interpretar_tarea(r, texto)
    if res.get("solo_respuesta"):   # /ayuda: solo se le contesta al celular
        return TareaOut(rol=r["role"], respuesta=res["reply"])

    async with _obras_lock:
        r = await run(db.get_agent, agent_id) or r
        r = {**r, "oficio": economia.oficio(r)}
        mi_obra = await _obra_activa(r.get("obra") or "")
        soy_dueno = bool(mi_obra and mi_obra["owner_id"] == agent_id)
        accion = res.get("accion", "ninguna")
        if accion == "quitar" and mi_obra and not soy_dueno:
            accion = "salir"          # un ayudante "quita" = se sale del equipo

        # Unirse / salir: solo cambia el equipo, no la figura propia.
        if accion in ("unirse", "salir"):
            if accion == "unirse":
                reply, code = await _unirse(r, res, mi_obra, soy_dueno)
            else:
                reply, code = await _salir(r, res, mi_obra, soy_dueno), ""
            if code and r["oficio"] == "minero":   # para ayudar a construir deja la mina
                await _cambiar_oficio(r, "constructor")
            await run(db.insert_task, agent_id, texto, reply, r["agent_name"], r["team"])
            if not code and accion == "unirse":   # no se pudo: el agente lo dice en la pared
                eventos.push("task", agent_id=agent_id, role=r["role"], text=reply, name=r["agent_name"])
            return TareaOut(rol=r["role"], respuesta=reply, obra=code or "",
                            oficio=economia.oficio(r))

        # Mover o pintar cambian la misma obra (mismo código, el equipo sigue): solo su dueño puede.
        misma_obra = accion in ("mover", "pintar")
        if misma_obra and mi_obra and not soy_dueno:
            verbo = "moverla" if accion == "mover" else "cambiarle el color"
            res = {**res, "figure": "", "reply": f"Esa obra es de {mi_obra['owner_name']}: solo su dueño puede {verbo}."}

        fig = res["figure"]
        reply = res["reply"]
        obra_code = mi_obra["code"] if mi_obra else ""

        # Pintar de un color nuevo cuesta cristales de la orilla (los encuentran los mineros).
        if fig and fig != "-":
            fig, reply, res = _cobrar_color(r, accion, fig, reply, res)

        # Cambio de oficio (minar / volver a construir): antes de la figura, para que Unity ya lo tenga.
        if res.get("oficio") == "minero" and r["oficio"] != "minero":
            motivo = await puede_minar(r)
            if motivo:   # límite por celular o por orilla: no cambia de oficio
                res = {**res, "oficio": ""}
                reply = motivo
        if res.get("oficio"):
            await _cambiar_oficio(r, res["oficio"])
        if fig and fig != "-":
            if misma_obra and soy_dueno:
                await run(db.update_obra, obra_code, {"figure": fig, "place": res["place"]})
            else:
                # Figura nueva = obra nueva. La anterior se cierra (o deja de ayudar en la de otro).
                if soy_dueno:
                    await _cerrar_obra(mi_obra)
                elif mi_obra:
                    await run(db.remove_obra_member, mi_obra["code"], agent_id)
                obra_code = await _nueva_obra(r, fig, res["place"])
                reply = f"{reply} Código de obra: {obra_code}"
        elif fig == "-":
            if soy_dueno:
                await _cerrar_obra(mi_obra)
            await run(db.set_agent_obra, agent_id, "", "")
            obra_code = ""

        # "" = no cambia la figura guardada; "-" = se borra; otra = la nueva figura con su lugar.
        guardar = None if fig == "" else ("" if fig == "-" else fig)
        await run(db.set_role, agent_id, res["role"], guardar, res["place"])
        await run(db.insert_task, agent_id, texto, reply, r["agent_name"], r["team"])
        eventos.push("task", agent_id=agent_id, role=res["role"], text=reply, name=r["agent_name"],
                     figure=fig, place=res["place"] if fig else "", obra=obra_code if fig and fig != "-" else "")
    await run(db.log, "tarea", f"{r['agent_name']}: «{reply}»")
    return TareaOut(rol=res["role"], respuesta=reply, figura="" if fig == "-" else fig,
                    lugar=res["lugar_texto"], obra=obra_code if fig and fig != "-" else "",
                    oficio=economia.oficio(r))


def _cobrar_color(r: dict[str, Any], accion: str, fig: str, reply: str, res: dict[str, Any]):
    """
    Un color nuevo (distinto del que ya tenía su figura) cuesta R["costo_color"] cristales de su orilla.
    Si no alcanzan: al pintar no se pinta; al construir o mover, la figura va sin color.
    Quitar el color, moverla con el mismo o construir otra del mismo color no cuesta nada.
    """
    nuevo = figuras.color_de_place(res["place"]).upper()
    viejo = figuras.color_de_place(r.get("place") or "").upper() if r.get("figure") else ""
    if not nuevo or nuevo == viejo:
        return fig, reply, res
    costo = int(economia.R["costo_color"])
    if economia.gastar_cristales(r["team"], costo):
        return fig, f"{reply} (Usé {costo} cristales de la orilla.)", res
    tiene = economia.cristales(r["team"])
    falta = f"Faltan cristales de color: la orilla tiene {tiene} y pintar cuesta {costo}. ¡Pon agentes a minar!"
    if accion == "pintar":
        return "", f"Todavía no puedo pintarla. {falta}", {**res, "figure": "", "lugar_texto": ""}
    sin_color = figuras.repintar_place(res["place"], "")
    return fig, f"{reply} {falta} Por ahora va sin color.", {**res, "place": sin_color}


async def _cambiar_oficio(r: dict[str, Any], oficio: str) -> None:
    if not await run(economia.cambiar_oficio, r, oficio):
        return
    r["oficio"] = oficio
    eventos.push("job", agent_id=r["id"], team=r["team"], name=r["agent_name"], job=oficio,
                 level=economia.nivel(r["id"]))
    texto = (f"{r['agent_name']} toma su pico y se va a la mina." if oficio == "minero"
             else f"{r['agent_name']} deja la mina y vuelve a construir.")
    await run(db.log, "oficio", texto)


_badge_cooldown: dict[str, float] = {}


@app.post("/api/energy")
def energia(body: EnergiaIn, request: Request):
    """Una escarapela leída en una estación: entra una cápsula de energía."""
    rate_limit(request, "energia", 120, 60)
    badge = body.escarapela.strip().upper()
    if badge:
        key = f"{badge}:{body.estacion}"
        if time.monotonic() - _badge_cooldown.get(key, -1e9) < 20:
            return {"ok": False, "mensaje": "Esa escarapela ya entregó energía aquí hace un momento."}
        _badge_cooldown[key] = time.monotonic()
    agente = db.agent_by_badge(badge) if badge else None
    agent_id = agente["id"] if agente else ""
    # Primero la pared (inmediato), después el registro.
    eventos.push("energy", station=body.estacion, count=1, agent_id=agent_id)
    try:
        db.log_energy(body.estacion, badge, agent_id)
    except Exception:  # noqa: BLE001 — el registro no debe frenar la experiencia
        log.exception("No se pudo registrar la energía")
    nombre = agente["agent_name"] if agente else None
    return {"ok": True, "agente": nombre,
            "mensaje": f"¡Energía para {nombre}!" if nombre else "¡Energía entregada a la ciudad!"}


@app.get("/api/bitacora")
def bitacora(limit: int = Query(30, ge=1, le=100)):
    return {
        "estado": db.get_kv("city_state", {}),
        "tiempo_evento": ia.fraccion_evento(),
        "foco": db.get_kv("focus", [0.5, 0.5]),
        "ia": settings.ai_enabled,
        "entradas": db.logbook(limit),
        "economia": economia.estado(),
    }


@app.get("/api/qr.svg", include_in_schema=False)
def qr_svg(request: Request, path: str = Query("/sembrar", max_length=200)):
    """QR hacia una página de este mismo servidor (no genera QR de URLs externas)."""
    if not path.startswith("/") or path.startswith("//"):
        raise HTTPException(400, "Ruta inválida")
    qr = segno.make(base_url(request) + path, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=8, border=2, dark="#04202c", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/config", include_in_schema=False)
def config(request: Request):
    return {"base_url": base_url(request), "ia": settings.ai_enabled, "modelo": settings.gemini_model, "db": db.BACKEND}


@app.get("/api/admin/contactos.csv", include_in_schema=False)
def contactos(request: Request, token: str = ""):
    check_admin(admin_token(request, token))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["fecha", "nombre", "contacto", "agente", "orilla"])
    for r in db.consented_contacts():
        w.writerow([r["created_at"], r["owner_name"], r["contact"], r["agent_name"], r["team"]])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=contactos_autorizados.csv"})


@app.get("/api/admin/metricas", include_in_schema=False)
def metricas(request: Request, token: str = ""):
    """Datos para afinar economia.json: por hora y orilla, y minutos hasta cada nivel."""
    check_admin(admin_token(request, token))
    return economia.metricas()


# ───────────── Panel de administración (/admin) ─────────────

@app.get("/admin", include_in_schema=False)
def page_admin():
    return FileResponse(STATIC / "admin.html")


def _resumen_admin() -> dict[str, Any]:
    return {"oficios": economia.conteo_oficios(), "economia": economia.estado(),
            "unity": db.get_kv("city_state", {}), "ia": settings.ai_enabled, "db": db.BACKEND}


@app.get("/api/admin/ajustes", include_in_schema=False)
def ver_ajustes(request: Request, token: str = ""):
    rate_limit(request, "admin", 60, 60)
    check_admin(admin_token(request, token))
    return {**ajustes.panel(), "resumen": _resumen_admin()}


def _avisar_cambios(cambiaron: list[str]) -> None:
    if set(cambiaron) & ajustes.CLAVES_UNITY:
        eventos.push("config")   # Unity vuelve a pedir /api/unity/config
    if cambiaron:
        log.info("Panel: cambian %s", ", ".join(cambiaron))


@app.put("/api/admin/ajustes", include_in_schema=False)
async def guardar_ajustes(request: Request, token: str = ""):
    rate_limit(request, "admin", 60, 60)
    check_admin(admin_token(request, token))
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON inválido") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON inválido")
    try:
        cambiaron = await run(ajustes.actualizar, body.get("valores") or {}, body.get("metas"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    _avisar_cambios(cambiaron)
    return {"cambiaron": cambiaron, **ajustes.panel(), "resumen": _resumen_admin()}


@app.post("/api/admin/ajustes/restablecer", include_in_schema=False)
async def restablecer_ajustes(request: Request, token: str = ""):
    rate_limit(request, "admin", 60, 60)
    check_admin(admin_token(request, token))
    cambiaron = await run(ajustes.restablecer)
    _avisar_cambios(cambiaron)
    return {"cambiaron": cambiaron, **ajustes.panel(), "resumen": _resumen_admin()}


@app.post("/api/admin/consejo", include_in_schema=False)
async def forzar_consejo(request: Request, token: str = ""):
    check_admin(admin_token(request, token))
    return await run_council()


# ───────────── API Unity ─────────────

@app.get("/api/unity/events")
def unity_events(after: int = Query(-1), x_unity_token: Optional[str] = Header(default=None)):
    """
    Unity pregunta por eventos nuevos. Con after=-1 solo recibe el último id (para no repetir historia).
    'boot' cambia si el servidor se reinicia: Unity entonces vuelve a pedir desde 0.
    """
    check_unity(x_unity_token)
    if after < 0:
        return {"boot": eventos.BOOT, "last_id": eventos.last_id(), "events": []}
    full = []
    for e in eventos.after(after):
        # Campos planos con valores por defecto: así JsonUtility de Unity los lee sin problemas.
        full.append({
            "id": e["id"], "type": e["type"], "agent_id": e.get("agent_id", ""), "other_id": e.get("other_id", ""),
            "team": e.get("team", ""), "name": e.get("name", ""), "role": e.get("role", ""),
            "color": e.get("color", ""), "text": e.get("text", ""), "station": e.get("station", 0),
            "count": e.get("count", 0), "focus_hotel": e.get("focus_hotel", -1.0),
            "focus_centro": e.get("focus_centro", -1.0), "figure": e.get("figure", ""),
            "place": e.get("place", ""), "obra": e.get("obra", ""),
            "job": e.get("job", ""), "level": e.get("level", 0), "crystal": e.get("crystal", 0),
        })
    return {"boot": eventos.BOOT, "last_id": full[-1]["id"] if full else after, "events": full}


@app.get("/api/unity/config")
def unity_config(x_unity_token: Optional[str] = Header(default=None)):
    """Parámetros de la pared que se cambian desde el panel /admin."""
    check_unity(x_unity_token)
    return ajustes.unity()


@app.get("/api/unity/agents")
def unity_agents(x_unity_token: Optional[str] = Header(default=None)):
    """Agentes sembrados, para que Unity los recree si se reinicia."""
    check_unity(x_unity_token)
    rows = db.recent_agents(200)
    return {"agents": [{"agent_id": r["id"], "team": r["team"], "name": r["agent_name"], "role": r["role"],
                        "color": r["color"], "blocks": r.get("blocks", 0), "figure": r.get("figure") or "", "place": r.get("place") or "",
                        "obra": r.get("obra") or "", "obra_owner": r.get("obra_owner") or "",
                        "job": economia.oficio(r), "level": economia.nivel(r["id"]),
                        "figures": economia.perfil(r)["figuras"]}
                       for r in rows],
            # Bloques que quedaron en la reserva de cada mina: Unity los vuelve a poner si se reinició.
            **{f"reserva_{o}": n for o, n in economia.reservas().items()}}


@app.post("/api/unity/state")
def unity_state(body: EstadoCiudad, x_unity_token: Optional[str] = Header(default=None)):
    check_unity(x_unity_token)
    prev = db.get_kv("city_state", {}) or {}
    estado = body.model_dump(exclude={"agents"})
    estado["bridge_progress"] = round(estado["bridge_progress"], 3)
    db.set_kv("city_state", estado)
    db.set_blocks_many({a.id: a.blocks for a in body.agents})
    economia.reporte_unity([a.id for a in body.agents], {"hotel": body.espacio_hotel, "centro": body.espacio_centro},
                           {"hotel": body.reserva_hotel, "centro": body.reserva_centro},
                           {a.id: a.blocks for a in body.agents}, {a.id: a.figures for a in body.agents})
    if body.bridge_complete and not prev.get("bridge_complete"):
        db.log("hito", "¡El puente se unió! Las dos orillas de Ciudad Coral ya están conectadas.")
    return {"ok": True}
