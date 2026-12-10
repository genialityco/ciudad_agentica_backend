# Servidor de Ciudad Agéntica

FastAPI + LangChain + Gemini. Recibe a la gente (QR, escarapelas), decide con IA y le manda órdenes a Unity.

```
Celular (QR) ──► /sembrar ──► POST /api/agents ──► Gemini crea el perfil ──┐
PC estación  ──► /estacion?n=1 ──► POST /api/energy ───────────────────────┤
Celular      ──► /agente/{id} ──► POST /api/agents/{id}/tarea ──► Gemini ──┤──► eventos ──► Unity (GET /api/unity/events)
Consejo (cada 45 s) ──► Gemini decide puente vs torres y disputas ─────────┘
Unity ──► POST /api/unity/state (progreso del puente, bloques por agente) ──► bitácora y página del agente
```

## Arrancar

1. Doble clic en `iniciar.bat` (la primera vez crea el entorno e instala dependencias).
2. Pega tu clave de Gemini en `.env` (`GOOGLE_API_KEY=...`, se saca en https://aistudio.google.com/apikey) y reinicia.
   Sin clave funciona igual con reglas simples: sirve para probar y como respaldo si la IA falla.
3. Abre Unity, dale Play a la escena `CiudadCoral`. En el HUD debe decir **Servidor: conectado**.

Para probar desde un celular en la misma wifi, pon en `.env` `PUBLIC_BASE_URL=http://<IP de este PC>:8000`
y abre `/qr` para ver los códigos. Puede que Windows pida permitir Python en el firewall.

## Base de datos: Firebase Firestore

Todo queda bajo `ciudad_agentica/{entorno}` (variable `FIRESTORE_ROOT`), separado de las demás colecciones del proyecto `lenovo-experiences`:

| Ruta | Contenido |
|---|---|
| `agents/{id}` | Agentes sembrados (incluye contacto solo si hubo autorización) |
| `tasks/` | Tareas que asignan los dueños y la respuesta del agente |
| `logbook/` | Bitácora: consejo, nacimientos, disputas, hitos |
| `energy/` | Cada escarapela leída (estación, código, agente) |
| `state/ciudad`, `state/foco` | Estado que reporta Unity y última decisión del consejo |

Los eventos hacia Unity viven en la memoria del servidor (corre **una sola instancia**). Si el servidor se
reinicia, Unity lo detecta y se resincroniza. Si el túnel se queda sin internet: `DB_BACKEND=sqlite`.

La clave de la cuenta de servicio (`FIREBASE_CREDENTIALS`) da acceso total al proyecto de Firebase:
guárdala en `credenciales/` (ignorada por git) y nunca la subas ni la compartas.

## Páginas

| Página | Para qué |
|---|---|
| `/sembrar?orilla=hotel` | Lo que abre el QR: el asistente siembra su agente y dice qué aporta |
| `/agente/{id}` | El agente en el celular: saludo, bloques colocados, asignarle tareas |
| `/estacion?n=1` | PC de cada estación con lector de escarapelas USB (actúa como teclado) |
| `/bitacora` | Decisiones del consejo de agentes en vivo |
| `/admin` | **Panel de administración** (pide `ADMIN_TOKEN`): parámetros en vivo, metas, métricas, contactos |
| `/qr` | Códigos QR para imprimir |
| `/docs` | Documentación de la API |
| `/api/admin/contactos.csv?token=...` | Contactos que autorizaron el uso de sus datos (también desde `/admin`) |

## Para el evento

- Publica el servidor con HTTPS (un VPS o Cloud Run) y pon ese dominio en `PUBLIC_BASE_URL` antes de imprimir los QR.
- En Unity cambia `Base Url` del objeto *Servidor* a esa dirección, y usa `UNITY_TOKEN` en ambos lados.
- Cambia `ADMIN_TOKEN`, y que el texto de autorización de datos del formulario lo revise el área legal del patrocinador (Ley 1581 de 2012).
- Ajusta `EVENT_START` / `EVENT_END`: el consejo regula el foco para que el puente se encuentre el último día.

## Figuras y estructuras por encargo

Desde la página del agente (`/agente/{id}`) la persona puede pedir una figura con sus palabras
("construye una casa en la orilla del Centro, a la izquierda") o con un comando exacto, que no pasa por la IA:

| Comando | Qué hace |
|---|---|
| `/construir casa estación 3 izquierda` | Construye una estructura del catálogo en ese lugar |
| `/construir "HOLA" estación 2 sobre` | Letras o números (máx. 10), entre comillas o como primera palabra. Las de más de ~4 letras van encima del puente, de orilla a orilla |
| `/construir faro 15%` | Lugar como porcentaje de la pared: 0% = izquierda, 100% = derecha |
| `/construir corazón rosado estación 1` | El color va en cualquier parte del lugar |
| `/mover estación 1 derecha` | Lleva su figura actual a otro lugar (conserva su color) |
| `/color azul` | Repinta su figura sin deshacerla (`/color normal` la devuelve al color de su orilla) |
| `/quitar` | Deshace su figura (los bloques vuelven a ser energía) |
| `/unirme CORAL-42` | Se une a la obra de otro agente (también: «ayuda a Burbuja-81») |
| `/salir` | Deja de ayudar en la obra de otro agente |
| `/ayuda` | Muestra los comandos |

**Obras en equipo:**
- Cada figura nueva abre una *obra* con un código corto, por ejemplo `CORAL-42`. El código aparece en la respuesta y en la página del agente.
- Hasta 4 agentes (el dueño y 3 ayudantes) construyen la misma figura a la vez.
- Solo el dueño puede moverla o quitarla. Si la cambia por otra figura o la quita, los ayudantes quedan libres.
- Las obras se guardan en la colección `obras`, y cada agente guarda su `obra` y su `obra_owner`. Así Unity rearma los equipos si se reinicia.
- Unirse por nombre de agente funciona, pero si dos agentes se llaman igual puede elegir la obra equivocada: el código es la forma segura.

- **Catálogo:** casa, torre, faro, pirámide, arco (puerta), escalera, muro, castillo, árbol, pez, columna, cubo, corazón, estrella.
- **Estaciones:** 1 = orilla Hotel, 2 = puente, 3 = orilla Centro.
- **Lado:** izquierda / centro / derecha.
- **Altura:** `sobre` (encima del puente, hasta 5 filas), `bajo` (colgando del puente, hasta 7 filas) o `suelo` (en la orilla, delante de las torres).
- **Color:** rojo, naranja, amarillo, dorado, lima, verde, turquesa, celeste, azul, morado, lila, rosado, fucsia, blanco (o un hex `#RRGGBB`). Cada bloque cambia la luz de su bolita a ese color al colocarse en la figura. Sin color, cada bloque toma el de su orilla.

Sin lugar, las letras cuelgan bajo el puente y las estructuras van al suelo de la orilla del agente.
El color viaja a Unity dentro de `place` (`pos|altura|#RRGGBB`), así que se guarda con la figura y la obra sin campos nuevos en la base de datos.
En Unity, la tecla **F** hace que un agente al azar construya una figura de prueba (a veces con color) y **P** repinta una figura de otro color.

## Panel de administración (`/admin`)

Entra con el `ADMIN_TOKEN` del servidor (si no está definido, el panel queda desactivado). El token se guarda solo
en esa pestaña del navegador y viaja en la cabecera `X-Admin-Token`. Los cambios se aplican al instante, sin
redesplegar, y se guardan en la base (`state/ajustes`, solo lo que difiere de fábrica); «Restablecer todo» vuelve
a `economia.json`.

| Grupo | Qué se configura |
|---|---|
| Agentes por celular y por tipo | Agentes por celular (3), mineros por celular (2), tope de mineros por orilla (sin tope), fracción de mineros, siembras y tareas por IP |
| Mina, cristales, experiencia y niveles, demanda | Todo `economia.json`: velocidad, probabilidad de cristal, costo del color, XP, umbrales de nivel, bono por el oficio que falta |
| Pared (Unity) | Agentes en pantalla, mineros de la ciudad por mina y su máximo y velocidad, tráfico simulado (0 = apagado) |
| Consejo | Cada cuánto se reúne (con IA, cada reunión es una consulta a Gemini) |
| Metas de la ciudad | Texto, bloques y cristales de premio; se pueden agregar y quitar |

Además muestra el estado en vivo (mineros y constructores por orilla, cristales, reservas, pared conectada) y
descarga las métricas y los contactos autorizados.

**Celulares:** al sembrar, cada navegador recibe una cookie (`ca_dispositivo`, un código al azar, sin datos
personales) con la que se cuentan sus agentes y mineros. No es infalible (modo incógnito o borrar datos la
reinician), pero frena el abuso casual sin castigar a quienes comparten el wifi del evento: por eso los límites
por IP vienen altos. En `/sembrar`, «Tus agentes» lista los que ya sembró ese celular. Unity recibe los
parámetros de la pared en `GET /api/unity/config` al arrancar y cada vez que llega el evento `config`.

## Economía: mineros, constructores, niveles y metas

Cada agente tiene un **oficio**: **minero** (va con su pico a la mina de su orilla y saca bloques de energía) o
**constructor** (coloca los bloques). Se elige al sembrar (constructor, minero o «que elija la ciudad»: llena
`fraccion_mineros` de cada orilla) y se cambia con `/minar` y `/construir` (o con palabras: «ve a la mina a picar»).
Construir una figura o unirse a una obra hace que un minero vuelva a construir.

**El servidor lleva la cuenta y Unity la anima** (`app/economia.py`):

- Cada segundo avanzan los mineros que Unity tiene en la pared, más rápido según su nivel. Al completar un bloque
  se manda el evento `mined` y en Unity ese minero lo arranca de la mina. Si la pila de la estación tiene lugar, el
  bloque vuela allí; si está llena, va a la **reserva** de la mina (un montón de bloques con el letrero «Reserva N»
  delante de la roca) y sale a la pila en cuanto hay lugar. El minero de un visitante nunca se queda quieto. Los
  mineros de la ciudad sí descansan mientras haya reserva. Solo hay producción si Unity está conectado.
- El primer bloque sale enseguida y el **primer cristal está asegurado** a más tardar en el bloque 6.
- Los **cristales de color** van a la reserva de la orilla. **Pintar una figura de un color nuevo cuesta cristales**
  (`costo_color`); si no alcanzan, `/color` no pinta y `/construir … rojo` la hace sin color. Quitar el color,
  moverla con el mismo o hacer otra del mismo color es gratis.
- **Experiencia** = bloques minados (10), cristales (15), bloques colocados (15) y figuras terminadas (60 a cada
  integrante del equipo). El **nivel** sale de ella: rápido al principio (nivel 2 en ~40 s, nivel 3 antes de irse
  de la pared) y lento después (nivel 4 y 5 para quien vuelve horas más tarde). Los niveles 1–2 no se anuncian en
  la bitácora.
- **Demanda de cada orilla:** si faltan mineros (menos de `fraccion_mineros` − margen) o constructores (sobran
  mineros, o la reserva pasa de `reserva_para_pedir_constructores` con la pila llena), ese oficio da **+50 % de
  experiencia**, el celular lo pide y «que elija la ciudad» asigna ese oficio. Cambia solo si se mantiene 20 s.
- **Metas de la ciudad**: bloques minados en total. Al cumplir una (evento `goal`) cada orilla recibe unos pocos
  cristales (3–5: el color sigue siendo especial).
- El celular muestra oficio, nivel, experiencia, cifras, cristales, lo que necesita la orilla y «mientras no mirabas…».
- Se guarda en la base cada `guardar_cada_segundos` (campos `oficio`, `minado`, `cristales`, `figuras`, `xp_bono`
  del agente; `state/economia` y `state/metricas`), no en cada bloque.

El balance está en `app/economia.json`: se puede cambiar sin tocar el código; se lee al arrancar.

**Afinar con datos reales:** `GET /api/admin/metricas?token=ADMIN_TOKEN` da, por hora y orilla, bloques minados y
colocados, figuras, mineros y constructores promedio en la pared, % del tiempo con la pila llena y reserva máxima,
y los minutos de vida que tardan los agentes en llegar a cada nivel. Recomendado: una prueba de una hora con el
equipo antes del evento y ajustar `niveles`, `segundos_por_bloque` y los `objetivo` de las metas para que la
primera meta llegue en ~30 min del primer día y la última cerca del cierre del día 3. Si `pila_llena_pct` es alto
y la reserva crece, faltan constructores (o sobra velocidad de minado).

En Unity hay una mina por orilla (Centro a la derecha, Hotel a la izquierda, en espejo). Mientras ningún visitante
mina allí, trabajan los **mineros de la ciudad** (sin dueño, color ámbar): cada minero de un visitante releva a uno.
Con las minas, el tráfico simulado de personas baja a una llegada cada `trafficIntervalWithMines` segundos.

## Despliegue en DigitalOcean App Platform

El repositorio contiene solo el servidor (el proyecto de Unity va aparte). App Platform construye el `Dockerfile`.

1. **Subir a GitHub** (repositorio **privado**) y, en DigitalOcean: *Create → App → GitHub →* este repositorio, rama `main`.
   Usa los valores de [`.do/app.yaml`](.do/app.yaml): puerto 8080, health check `/healthz`, **1 instancia, sin autoescalado**.
2. **Variables de entorno**. En *Settings → Environment Variables*, las marcadas como secreto con *Encrypt*:
   - `GOOGLE_API_KEY` (secreto).
   - `FIREBASE_CREDENTIALS_JSON` (secreto): el contenido del `.json` de la cuenta de servicio. Para evitar problemas al pegarlo, en base64:
     `[Convert]::ToBase64String([IO.File]::ReadAllBytes("ruta\al\archivo.json")) | Set-Clipboard` (PowerShell).
   - `UNITY_TOKEN` y `ADMIN_TOKEN` (secretos): cadenas largas al azar.
   - `PUBLIC_BASE_URL=https://ciudad.tudominio.com` y `FIRESTORE_ROOT=ciudad_agentica/andicom2027`.
3. **Dominio**: *Settings → Domains → Add domain* `ciudad.tudominio.com` y crea en tu DNS el CNAME que indique DigitalOcean. El HTTPS es automático.
4. **Unity**: en el objeto *Servidor* de la escena, `Base Url = https://ciudad.tudominio.com` y el mismo `Unity Token`.
5. **Probar**: `https://ciudad.tudominio.com/api/config` debe responder `"db":"firestore"` e `"ia":true`. Luego imprime los QR desde `/qr`.

Cada `git push` a `main` vuelve a desplegar. **Durante el evento apaga *Autodeploy***: un despliegue reinicia el servidor (Unity se resincroniza solo, pero se pierden los eventos en camino).
