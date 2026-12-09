from typing import Literal, Optional

from pydantic import BaseModel, Field

Orilla = Literal["hotel", "centro"]
Rol = Literal["puente", "torres", "libre"]


# ───────────── Web (celulares) ─────────────

class SembrarIn(BaseModel):
    nombre_persona: str = Field(min_length=1, max_length=60)
    nombre_agente: str = Field(default="", max_length=30)
    aporte: str = Field(min_length=3, max_length=400, description="Qué le aporta su agente a la ciudad")
    orilla: Literal["hotel", "centro", "auto"] = "auto"
    escarapela: str = Field(default="", max_length=64)
    contacto: str = Field(default="", max_length=120)
    acepta_datos: bool = False


class TareaIn(BaseModel):
    texto: str = Field(min_length=3, max_length=300)


class EnergiaIn(BaseModel):
    estacion: int = Field(ge=1, le=3)
    escarapela: str = Field(default="", max_length=64)


class AgentOut(BaseModel):
    id: str
    orilla: Orilla
    nombre_agente: str
    nombre_persona: str
    rol: Rol
    color: str
    personalidad: str
    saludo: str
    bloques: int
    creado: str
    obra: str = ""                 # código de la obra en equipo en la que está (dueño o ayudante)
    obra_figura: str = ""
    obra_dueno: str = ""
    obra_es_mia: bool = False
    equipo: list[str] = []


class TareaOut(BaseModel):
    rol: Rol
    respuesta: str
    figura: str = ""
    lugar: str = ""
    obra: str = ""


# ───────────── Salidas estructuradas de Gemini ─────────────

class PerfilAgente(BaseModel):
    """Perfil de un agente recién sembrado."""
    nombre_agente: str = Field(description="Nombre corto y simpático para mostrar en la pared, máximo 14 caracteres, sin groserías")
    rol: Rol = Field(description="puente: ayuda a unir las orillas; torres: levanta torres de coral; libre: hace lo que haga falta")
    color: str = Field(description="Color hexadecimal #RRGGBB en tonos turquesa, cian, aguamarina, verde agua o naranja, luminoso")
    personalidad: str = Field(description="Personalidad del agente en una frase de máximo 15 palabras")
    saludo: str = Field(description="Lo primero que dice el agente al nacer, en primera persona, máximo 15 palabras, en español")
    apto_para_pantalla: bool = Field(description="false si el nombre o el aporte tienen contenido ofensivo, sexual, político, discriminatorio o marcas comerciales")


class InterpretacionTarea(BaseModel):
    """Cómo entiende el agente una tarea que le asigna su dueño."""
    rol: Rol = Field(description="El rol que asume el agente con esta tarea")
    accion: Literal["ninguna", "construir", "mover", "pintar", "quitar", "unirse", "salir"] = Field(default="ninguna", description=(
        "construir: hacer una figura nueva; mover: llevar su figura actual a otro lugar; "
        "pintar: solo cambiar el color de la figura que ya tiene; "
        "quitar: deshacer su figura; unirse: ayudar a otro agente con su obra (necesita código o nombre del agente); "
        "salir: dejar de ayudar en la obra de otro; ninguna: la tarea no habla de figuras ni de obras"))
    objetivo_equipo: str = Field(default="", description=(
        "Si accion=unirse: el código de obra (ej. CORAL-42) o el nombre del agente al que va a ayudar, tal como lo escribió. Vacío si no."))
    estructura: str = Field(default="", description=(
        "Si pide una estructura: exactamente uno de CASA, TORRE, FARO, PIRAMIDE, ARCO, ESCALERA, MURO, "
        "CASTILLO, ARBOL, PEZ, COLUMNA, CUBO, CORAZON, ESTRELLA. Vacío si no."))
    texto: str = Field(default="", description=(
        "Si pide letras, un número o una palabra: el texto en MAYÚSCULAS sin tildes, máximo 10 caracteres "
        "(ej. 'S', '2027', 'ANDICOM'). Vacío si no."))
    estacion: int = Field(default=0, ge=0, le=3, description=(
        "Dónde de la pared: 1 = orilla Hotel (izquierda), 2 = el puente (centro), 3 = orilla Centro (derecha). "
        "0 si no lo dice."))
    lado: Literal["", "izquierda", "centro", "derecha"] = Field(default="", description="Lado dentro de esa estación, si lo dice")
    altura: Literal["", "sobre", "bajo", "suelo"] = Field(default="", description=(
        "sobre = encima del puente, bajo = colgando bajo el puente, suelo = en el suelo de una orilla. Vacío si no lo dice."))
    color: str = Field(default="", description=(
        "Color pedido para la luz de la figura, una palabra en español: rojo, naranja, amarillo, dorado, lima, verde, "
        "turquesa, celeste, azul, morado, lila, rosado, fucsia o blanco ('normal' si pide quitarle el color). Vacío si no lo dice."))
    respuesta: str = Field(description="Respuesta corta del agente a su dueño, primera persona, máximo 20 palabras")
    apto_para_pantalla: bool


class Disputa(BaseModel):
    agente_a: str = Field(description="id de un agente")
    agente_b: str = Field(description="id de otro agente, de la orilla contraria o con rol distinto")
    motivo: str = Field(description="Por qué discuten, máximo 12 palabras")


class DecisionConsejo(BaseModel):
    """Lo que decide el consejo de agentes de las dos orillas."""
    foco_hotel: float = Field(ge=0, le=1, description="Fracción de agentes libres de la orilla Hotel que trabajan en el puente (0 a 1)")
    foco_centro: float = Field(ge=0, le=1, description="Fracción de agentes libres de la orilla Centro que trabajan en el puente (0 a 1)")
    bitacora: list[str] = Field(description="1 a 3 entradas cortas de bitácora (máximo 20 palabras cada una) explicando qué decidieron y por qué")
    disputa: Optional[Disputa] = Field(default=None, description="Una discusión entre dos agentes, solo si tiene sentido")


# ───────────── Unity ─────────────

class AgenteEstado(BaseModel):
    id: str
    blocks: int = 0


class EstadoCiudad(BaseModel):
    bridge_progress: float = 0
    bridge_complete: bool = False
    hotel_blocks: int = 0
    hotel_total: int = 0
    centro_blocks: int = 0
    centro_total: int = 0
    agents_total: int = 0
    agents: list[AgenteEstado] = []
