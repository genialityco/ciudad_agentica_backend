"""
Figuras que los agentes construyen por encargo: letras/números o estructuras del catálogo,
y el lugar de la pared donde van.

Formato que recibe Unity:
  figure  "S", "HOLA", "ANDICOM" → letras (máx. 10; las largas van encima del puente)
          "#CASA", "#FARO"…    → estructura del catálogo (ver FigureFont.cs)
          "-"                  → quitar la figura del agente
          ""                   → no cambia nada
  place   "pos|altura|color"   pos 0–100 a lo largo de la pared (vacío = el agente elige)
                               altura: sobre | bajo | suelo | "" (automático)
                               color: "#RRGGBB" de la bolita de sus bloques ("" = el de su orilla).
                               La misma figura en el mismo lugar con otro color = Unity la repinta sin rehacerla.

La pared: estación 1 = orilla Hotel (izquierda), estación 2 = puente (centro), estación 3 = orilla Centro (derecha).
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass
from typing import Optional

MAX_LETRAS = 10   # las de más de ~4 letras solo caben encima del puente, de orilla a orilla

# Nombre en el catálogo de Unity → (cómo se dice, sinónimos sin tildes)
ESTRUCTURAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "CASA": ("una casa", ("casa", "casita", "hogar", "vivienda")),
    "TORRE": ("una torre", ("torre", "torreon", "edificio", "rascacielos")),
    "FARO": ("un faro", ("faro",)),
    "PIRAMIDE": ("una pirámide", ("piramide",)),
    "ARCO": ("un arco", ("arco", "portal", "puerta")),
    "ESCALERA": ("una escalera", ("escalera", "escalinata", "gradas")),
    "MURO": ("un muro", ("muro", "muralla", "pared")),
    "CASTILLO": ("un castillo", ("castillo", "fortaleza", "palacio")),
    "ARBOL": ("un árbol", ("arbol", "palmera")),
    "PEZ": ("un pez", ("pez", "pececito", "pescado")),
    "COLUMNA": ("una columna", ("columna", "pilar")),
    "CUBO": ("un cubo", ("cubo",)),
    "CORAZON": ("un corazón", ("corazon",)),
    "ESTRELLA": ("una estrella", ("estrella",)),
}
SINONIMOS = {s: nombre for nombre, (_, sins) in ESTRUCTURAS.items() for s in sins}

ALTURAS = ("sobre", "bajo", "suelo")
LADOS = {"izquierda": 1 / 6, "centro": 0.5, "derecha": 5 / 6}


def sin_tildes(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


# Ancho de cada carácter en bloques (igual que FigureFont.cs en Unity) y ancho máximo de la pared:
# encima del puente de orilla a orilla caben 42 columnas.
ANCHO_LETRA = {"M": 5, "W": 5, "N": 4, " ": 1}
MAX_ANCHO = 42


def ancho_texto(s: str) -> int:
    """Columnas de bloques que ocupa el texto: letras + una columna de aire entre ellas."""
    return sum(ANCHO_LETRA.get(c, 3) for c in s) + max(0, len(s) - 1)


def normalizar_texto(s: str) -> str:
    """Letras y números que Unity sabe dibujar (A-Z, 0-9, espacios): máximo 10 y que quepan en la pared."""
    s = re.sub(r"\s+", " ", sin_tildes(s).upper()).strip()
    s = re.sub(r"[^A-Z0-9 ]", "", s)[:MAX_LETRAS].strip()
    while s and ancho_texto(s) > MAX_ANCHO:
        s = s[:-1].rstrip()
    return s


def estructura(nombre_o_sinonimo: str) -> str:
    """'casita' → 'CASA'; '' si no está en el catálogo."""
    k = sin_tildes(nombre_o_sinonimo or "").strip().lower()
    if k.upper() in ESTRUCTURAS:
        return k.upper()
    return SINONIMOS.get(k, "") or SINONIMOS.get(k.rstrip("s"), "")


def figura_unity(estructura_: str = "", texto: str = "") -> str:
    e = estructura(estructura_)
    if e:
        return "#" + e
    return normalizar_texto(texto)


# ───────────── Color ─────────────

# Colores que se pueden pedir: nombre → (hex de la bolita, sinónimos sin tildes). Todos con un canal al
# máximo para que brillen; "coral" no está porque es el nombre de la ciudad y de los códigos de obra.
COLORES: dict[str, tuple[str, tuple[str, ...]]] = {
    "rojo": ("#FF2E2E", ("rojo", "roja", "rojos", "rojas", "carmesi", "escarlata")),
    "naranja": ("#FF8A1F", ("naranja", "naranjas", "anaranjado", "anaranjada")),
    "amarillo": ("#FFE23D", ("amarillo", "amarilla", "amarillos", "amarillas")),
    "dorado": ("#FFC233", ("dorado", "dorada", "dorados", "doradas", "oro")),
    "lima": ("#B8FF3D", ("lima", "limon")),
    "verde": ("#2EFF6A", ("verde", "verdes")),
    "turquesa": ("#26F2E6", ("turquesa", "aguamarina", "cian", "cyan")),
    "celeste": ("#5CD0FF", ("celeste", "celestes")),
    "azul": ("#2E6BFF", ("azul", "azules")),
    "morado": ("#9B4DFF", ("morado", "morada", "morados", "moradas", "violeta", "purpura", "purpura")),
    "lila": ("#C79BFF", ("lila", "lavanda")),
    "rosado": ("#FF6EC7", ("rosado", "rosada", "rosa", "rosados", "rosadas")),
    "fucsia": ("#FF2EB0", ("fucsia", "magenta")),
    "blanco": ("#F2FBFF", ("blanco", "blanca", "blancos", "blancas", "plateado", "plateada", "plata")),
}
_COLOR_POR_SINONIMO = {s: nombre for nombre, (_, sins) in COLORES.items() for s in sins}
_HEX_A_NOMBRE = {hx: nombre for nombre, (hx, _) in COLORES.items()}
SIN_COLOR = "-"   # pidió quitar el color: vuelve al de su orilla
_RE_SIN_COLOR = re.compile(r"\b(?:sin color|color normal|normal|original|de siempre|por defecto|como antes)\b")


def color_por_palabras(texto: str) -> str:
    """'una casa roja' → '#FF2E2E'; 'color normal' → '-'; '#3a7' o '#33AA77' tal cual; '' si no pide color."""
    t = sin_tildes(texto).lower()
    m = re.search(r"#([0-9a-f]{6}|[0-9a-f]{3})\b", t)
    if m:
        h = m.group(1)
        return "#" + (h if len(h) == 6 else "".join(c * 2 for c in h)).upper()
    for palabra in re.findall(r"[a-z]+", t):
        if palabra in _COLOR_POR_SINONIMO:
            return COLORES[_COLOR_POR_SINONIMO[palabra]][0]
    if _RE_SIN_COLOR.search(t):
        return SIN_COLOR
    return ""


def nombre_color(hx: str) -> str:
    """'#FF2E2E' → 'rojo'; un hex propio se dice tal cual."""
    return _HEX_A_NOMBRE.get((hx or "").upper(), hx)


def describir_figura(f: str, articulo: bool = True) -> str:
    """'#CASA' → 'una casa' (o 'casa' sin artículo); 'HOLA' → '«HOLA»'."""
    if f.startswith("#") and f[1:] in ESTRUCTURAS:
        nombre = ESTRUCTURAS[f[1:]][0]
        return nombre if articulo else nombre.split(" ", 1)[1]
    return f"«{f}»"


# ───────────── Lugar ─────────────

@dataclass
class Lugar:
    estacion: int = 0          # 0 = sin preferencia
    lado: str = ""             # izquierda | centro | derecha
    altura: str = ""           # sobre | bajo | suelo
    porcentaje: Optional[float] = None
    color: str = ""            # "#RRGGBB"; "" = sin pedir; SIN_COLOR = quitar el color pedido antes

    @property
    def vacio(self) -> bool:
        """Sin lugar en la pared (el color no cuenta: no mueve nada)."""
        return not (self.estacion or self.lado or self.altura or self.porcentaje is not None)

    @property
    def hex(self) -> str:
        return "" if self.color == SIN_COLOR else self.color


    def pos(self) -> Optional[float]:
        if self.porcentaje is not None:
            return max(0.0, min(100.0, self.porcentaje))
        est = self.estacion
        if not est and self.lado:   # solo "a la izquierda": la estación de ese lado
            est = {"izquierda": 1, "centro": 2, "derecha": 3}[self.lado]
        if not est and self.altura in ("sobre", "bajo"):
            est = 2                 # sobre/bajo el puente sin más datos: el puente
        if not est:
            return None
        frac = LADOS.get(self.lado, 0.5)
        return round(((est - 1) + frac) / 3 * 100, 1)

    def place(self) -> str:
        p = self.pos()
        if p is None and not self.altura and not self.hex:
            return ""
        s = f"{'' if p is None else f'{p:g}'}|{self.altura}"
        return f"{s}|{self.hex}" if self.hex else s

    def texto_color(self) -> str:
        return f"de color {nombre_color(self.hex)}" if self.hex else ""

    def texto(self, con_color: bool = True) -> str:
        partes = []
        p = self.pos()
        if self.porcentaje is not None:
            partes.append(f"al {p:g}% de la pared")
        elif p is not None:
            est = int(p // (100 / 3)) + 1 if p < 100 else 3
            nombre = {1: "orilla Hotel", 2: "puente", 3: "orilla Centro"}[est]
            partes.append(f"estación {est} ({nombre}" + (f", {self.lado}" if self.lado else "") + ")")
        if self.altura:
            partes.append({"sobre": "sobre el puente", "bajo": "bajo el puente", "suelo": "en el suelo"}[self.altura])
        if con_color and self.hex:
            partes.append(self.texto_color())
        return ", ".join(partes)


def lugar_por_palabras(texto: str) -> Lugar:
    t = " " + sin_tildes(texto).lower() + " "
    l = Lugar()
    m = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", t)
    if m:
        l.porcentaje = float(m.group(1).replace(",", "."))
    m = re.search(r"\b(?:estacion|est\.?|e)\s*([123])\b", t)
    if m:
        l.estacion = int(m.group(1))
    # "orilla (del) hotel/centro" antes que el lado "centro".
    m = re.search(r"\borilla\s+(?:del?\s+|de\s+la\s+)?(hotel|centro)\b", t)
    if m:
        l.estacion = l.estacion or (1 if m.group(1) == "hotel" else 3)
        t = t.replace(m.group(0), " ")
    elif re.search(r"\bhotel\b", t):
        l.estacion = l.estacion or 1
    if re.search(r"\bizquierd[ao]\b", t):
        l.lado = "izquierda"
    elif re.search(r"\bderech[ao]\b", t):
        l.lado = "derecha"
    elif re.search(r"\b(?:al centro|en el centro|en medio|al medio|centro|medio)\b", t):
        l.lado = "centro"
    if re.search(r"\b(?:sobre|encima|arriba)\b", t):
        l.altura = "sobre"
    elif re.search(r"\b(?:bajo|debajo|abajo|colgad[ao]|colgando|colgar)\b", t):
        l.altura = "bajo"
    elif re.search(r"\b(?:suelo|piso|lecho|arena|en tierra)\b", t):
        l.altura = "suelo"
    if re.search(r"\bpuente\b", t) and not l.estacion and l.porcentaje is None and l.altura in ("sobre", "bajo"):
        l.estacion = 2
    l.color = color_por_palabras(texto)
    return l


def color_de_place(place: str) -> str:
    """El color guardado en 'pos|altura|color' ('' si no tiene)."""
    partes = (place or "").split("|")
    return partes[2] if len(partes) > 2 else ""


def repintar_place(place: str, hx: str) -> str:
    """Mismo lugar exacto con otro color (Unity lo reconoce y repinta sin rehacer la figura)."""
    partes = ((place or "").split("|") + ["", ""])[:2]
    base = "|".join(partes)
    if hx:
        return f"{base}|{hx}"
    return "" if base == "|" else base


def figura_por_palabras(texto: str) -> str:
    """Busca una figura en lenguaje natural (modo sin IA). '' si no hay."""
    t = sin_tildes(texto).lower()
    comilla = r"[\"'«“]?"
    n = MAX_LETRAS
    # Que el artículo de "escribe la palabra X" nunca se tome como la palabra.
    no_articulo = r"(?!(?:la|el|una?|mi|en|sobre|bajo|palabra)\b)"
    patrones = (
        rf"\bletra\s+{comilla}([a-z0-9])\b",
        rf"\bnumero\s+{comilla}([0-9]{{1,{n}}})\b",
        rf"\b(?:palabra|escrib\w*|deletre\w*)\s+(?:la palabra\s+)?{comilla}{no_articulo}([a-z0-9]{{1,{n}}})\b",
    )
    for p in patrones:
        m = re.search(p, t)
        if m:
            return normalizar_texto(m.group(1))
    # "una casa", "un faro", "el castillo"… (con artículo, para no confundir "las torres" del rol)
    for m in re.finditer(r"\b(?:una?|el|la|mi)\s+([a-z]+)(?:\s+([a-z]+))?", t):
        for palabra in (m.group(1), m.group(2)):   # "una casa" o "un gran castillo"
            e = estructura(palabra or "")
            if e:
                return "#" + e
    for sin in ("corazon", "estrella"):
        if sin in t:
            return "#" + SINONIMOS[sin]
    return ""


# ───────────── Comandos ─────────────

AYUDA = ("Comandos: /construir <qué> [lugar] [color] · /mover <lugar> · /color <color> · /quitar · "
         "/unirme <código o agente> · /salir · /minar (a la mina con pico) · /construir (deja la mina). "
         "Qué: una letra o palabra (máx. 10; las largas van sobre el puente) o casa, torre, faro, pirámide, arco, escalera, muro, "
         "castillo, árbol, pez, columna, cubo, corazón, estrella. "
         "Lugar: estación 1|2|3, izquierda|centro|derecha, sobre|bajo|suelo o un porcentaje (ej. 40%). "
         "Color: " + ", ".join(COLORES) + " (/color normal lo devuelve al de tu orilla). "
         "Pintar cuesta cristales de color de tu orilla: los encuentran los mineros. "
         "Al construir recibes un código de obra: compártelo para que otro agente te ayude con /unirme.")

# ───────────── Obras en equipo ─────────────

MAX_EQUIPO = 4   # dueño + 3 ayudantes
PALABRAS_OBRA = ("CORAL", "PERLA", "MAREA", "FARO", "ALGA", "ONDA", "BRISA", "NACAR", "OLA", "ARRECIFE", "CONCHA", "BURBUJA")
RE_CODIGO = re.compile(r"\b([A-Za-z]{3,9})\s*-\s*(\d{2})\b")


def nuevo_codigo() -> str:
    """Código corto para compartir de viva voz: CORAL-42."""
    return f"{secrets.choice(PALABRAS_OBRA)}-{secrets.randbelow(90) + 10}"


def buscar_codigo(texto: str) -> str:
    """'únete a coral-42' → 'CORAL-42' (o '' si no hay código)."""
    for m in RE_CODIGO.finditer(sin_tildes(texto)):
        if m.group(1).upper() in PALABRAS_OBRA:
            return f"{m.group(1).upper()}-{m.group(2)}"
    return ""


def normalizar_nombre(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", sin_tildes(s).lower())


@dataclass
class Comando:
    accion: str                 # construir | mover | pintar | quitar | unirse | salir | minar | ayuda | desconocido
    figura: str = ""
    lugar: Lugar | None = None
    objetivo: str = ""          # unirse: código de obra o nombre del agente
    error: str = ""


def parsear_comando(texto: str) -> Comando:
    t = texto.strip()
    m = re.match(r"/(\w+)\s*(.*)$", sin_tildes(t), re.S)
    if not m:
        return Comando("desconocido", error=AYUDA)
    cmd, resto = m.group(1).lower(), m.group(2).strip()
    if cmd in ("ayuda", "help", "comandos"):
        return Comando("ayuda")
    if cmd in ("minar", "mina", "minero", "minera", "picar", "excavar"):
        return Comando("minar")
    if cmd in ("quitar", "borrar", "deshacer"):
        return Comando("quitar")
    if cmd in ("salir", "dejar", "abandonar"):
        return Comando("salir")
    if cmd in ("unirme", "unir", "unirse", "ayudar", "equipo"):
        objetivo = buscar_codigo(resto) or re.sub(r"^(?:a|al|con)\s+", "", resto.strip(), flags=re.I).strip()
        if not objetivo:
            return Comando("unirse", error="Dime a qué obra: por ejemplo /unirme CORAL-42 (o el nombre del agente)")
        return Comando("unirse", objetivo=objetivo)
    if cmd in ("color", "pintar", "pinta", "colorear", "colorea"):
        color = color_por_palabras(resto)
        if not color:
            return Comando("pintar", error="¿De qué color? Ej.: /color rojo, azul, verde, dorado, morado, rosado… "
                                           "(/color normal lo quita)")
        return Comando("pintar", lugar=Lugar(color=color))
    if cmd in ("mover", "mueve", "ubicar"):
        lugar = lugar_por_palabras(resto)
        if lugar.vacio:
            return Comando("mover", error="Dime a dónde: por ejemplo /mover estación 1 derecha")
        return Comando("mover", lugar=lugar)
    if cmd in ("construir", "construye", "crear", "crea", "hacer"):
        # Lo que va entre comillas es texto literal; si no, la primera palabra.
        q = re.match(r"[\"'«“]([^\"'»”]+)[\"'»”]\s*(.*)$", resto, re.S)
        if q:
            que, resto_lugar = q.group(1), q.group(2)
            figura = normalizar_texto(que)
        else:
            partes = resto.split(maxsplit=1)
            que = partes[0] if partes else ""
            resto_lugar = partes[1] if len(partes) > 1 else ""
            e = estructura(que)
            figura = "#" + e if e else normalizar_texto(que)
        if not figura and resto:
            return Comando("construir", error="¿Qué construyo? Por ejemplo /construir casa estación 3 izquierda")
        # Sin nada: un minero deja la mina y vuelve a construir (ver ia._accion).
        return Comando("construir", figura=figura, lugar=lugar_por_palabras(resto_lugar))
    return Comando("desconocido", error=AYUDA)
