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

from . import db, eventos, ia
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
        await asyncio.sleep(max(10.0, settings.council_interval))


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


@asynccontextmanager
async def lifespan(_: FastAPI):
    await run(db.init)
    destino = f"Firestore ({settings.firestore_root})" if db.BACKEND == "firestore" else f"SQLite ({settings.db_path})"
    log.info("Base de datos: %s", destino)
    log.info("IA: %s", f"Gemini ({settings.gemini_model})" if settings.ai_enabled else "desactivada (sin GOOGLE_API_KEY): se usan reglas")
    task = asyncio.create_task(council_loop())
    yield
    task.cancel()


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
    if not settings.admin_token or not secrets.compare_digest(token, settings.admin_token):
        raise HTTPException(401, "Token inválido")


def agent_out(r: dict[str, Any]) -> AgentOut:
    return AgentOut(
        id=r["id"], orilla=r["team"], nombre_agente=r["agent_name"], nombre_persona=r["owner_name"],
        rol=r["role"], color=r["color"], personalidad=r["personality"], saludo=r["greeting"],
        bloques=r.get("blocks", 0), creado=r["created_at"],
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
async def sembrar(body: SembrarIn, request: Request):
    """Se llama cuando alguien escanea el QR y siembra su agente."""
    rate_limit(request, "sembrar", 6, 600)
    if body.contacto and not body.acepta_datos:
        raise HTTPException(400, "Para guardar tu contacto necesitamos tu autorización.")

    orilla = body.orilla
    if orilla == "auto":
        c = await run(db.count_by_team)
        orilla = "hotel" if c["hotel"] <= c["centro"] else "centro"

    agent_id = secrets.token_hex(4)
    perfil = await ia.crear_perfil(orilla, body.nombre_agente.strip(), body.aporte.strip(), agent_id)

    agente = {
        "id": agent_id, "created_at": db.now(), "team": orilla,
        "agent_name": perfil["agent_name"], "owner_name": body.nombre_persona.strip(),
        "contact": body.contacto.strip() if body.acepta_datos else "", "consent": int(body.acepta_datos),
        "badge": body.escarapela.strip().upper(), "instruction": body.aporte.strip(),
        "role": perfil["role"], "color": perfil["color"],
        "personality": perfil["personality"], "greeting": perfil["greeting"], "blocks": 0,
    }
    await run(db.insert_agent, agente)
    eventos.push("agent_seeded", agent_id=agent_id, team=orilla, name=perfil["agent_name"],
                 role=perfil["role"], color=perfil["color"], text=perfil["greeting"])
    await run(db.log, "nacimiento", f"Nace {perfil['agent_name']} en la orilla {orilla.capitalize()}: «{perfil['greeting']}»")
    return agent_out(agente)


@app.get("/api/agents/{agent_id}", response_model=AgentOut)
def ver_agente(agent_id: str):
    r = db.get_agent(agent_id)
    if not r:
        raise HTTPException(404, "Ese agente no existe")
    return agent_out(r)


@app.post("/api/agents/{agent_id}/tarea", response_model=TareaOut)
async def asignar_tarea(agent_id: str, body: TareaIn, request: Request):
    rate_limit(request, "tarea", 10, 300)
    r = await run(db.get_agent, agent_id)
    if not r:
        raise HTTPException(404, "Ese agente no existe")
    res = await ia.interpretar_tarea(r, body.texto.strip())
    if res.get("solo_respuesta"):   # /ayuda: solo se le contesta al celular
        return TareaOut(rol=r["role"], respuesta=res["reply"])
    fig = res["figure"]
    # "" = no cambia la figura guardada; "-" = se borra; otra = la nueva figura con su lugar.
    guardar = None if fig == "" else ("" if fig == "-" else fig)
    await run(db.set_role, agent_id, res["role"], guardar, res["place"])
    await run(db.insert_task, agent_id, body.texto.strip(), res["reply"], r["agent_name"], r["team"])
    eventos.push("task", agent_id=agent_id, role=res["role"], text=res["reply"], name=r["agent_name"],
                 figure=fig, place=res["place"])
    await run(db.log, "tarea", f"{r['agent_name']}: «{res['reply']}»")
    return TareaOut(rol=res["role"], respuesta=res["reply"], figura="" if fig == "-" else fig,
                    lugar=res["lugar_texto"])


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
def contactos(token: str = ""):
    check_admin(token)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["fecha", "nombre", "contacto", "agente", "orilla"])
    for r in db.consented_contacts():
        w.writerow([r["created_at"], r["owner_name"], r["contact"], r["agent_name"], r["team"]])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=contactos_autorizados.csv"})


@app.post("/api/admin/consejo", include_in_schema=False)
async def forzar_consejo(token: str = ""):
    check_admin(token)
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
            "place": e.get("place", ""),
        })
    return {"boot": eventos.BOOT, "last_id": full[-1]["id"] if full else after, "events": full}


@app.get("/api/unity/agents")
def unity_agents(x_unity_token: Optional[str] = Header(default=None)):
    """Agentes sembrados, para que Unity los recree si se reinicia."""
    check_unity(x_unity_token)
    rows = db.recent_agents(200)
    return {"agents": [{"agent_id": r["id"], "team": r["team"], "name": r["agent_name"], "role": r["role"],
                        "color": r["color"], "blocks": r.get("blocks", 0), "figure": r.get("figure") or "", "place": r.get("place") or ""}
                       for r in rows]}


@app.post("/api/unity/state")
def unity_state(body: EstadoCiudad, x_unity_token: Optional[str] = Header(default=None)):
    check_unity(x_unity_token)
    prev = db.get_kv("city_state", {}) or {}
    estado = body.model_dump(exclude={"agents"})
    estado["bridge_progress"] = round(estado["bridge_progress"], 3)
    db.set_kv("city_state", estado)
    db.set_blocks_many({a.id: a.blocks for a in body.agents})
    if body.bridge_complete and not prev.get("bridge_complete"):
        db.log("hito", "¡El puente se unió! Las dos orillas de Ciudad Coral ya están conectadas.")
    return {"ok": True}
