// Dibuja al agente (SVG) con su color. Uso: dibujarCriatura(contenedor, "#26F2E6", {nace: true})
function dibujarCriatura(contenedor, color, opciones = {}) {
  contenedor.innerHTML = `
  <svg class="criatura ${opciones.nace ? "nace" : ""}" viewBox="0 0 200 200" style="--color:${color}" aria-hidden="true">
    <g class="flota">
      <circle class="halo" cx="100" cy="110" r="78"/>
      <path class="brazo" d="M54 112 Q34 128 40 148"/>
      <circle class="mano" cx="40" cy="152" r="9"/>
      <g class="saluda">
        <path class="brazo" d="M146 104 Q168 88 166 62"/>
        <circle class="mano" cx="166" cy="56" r="9"/>
      </g>
      <path class="brazo" style="stroke-width:3" d="M100 66 c4 -14 8 -20 4 -30"/>
      <circle cx="104" cy="34" r="6" fill="#ff9a3d" style="filter:drop-shadow(0 0 6px #ff9a3d)"/>
      <ellipse class="cuerpo" cx="100" cy="110" rx="54" ry="50"/>
      <circle class="nucleo" cx="100" cy="114" r="17"/>
      <circle class="ojo" cx="82" cy="96" r="14"/><circle class="pupila" cx="85" cy="98" r="7"/>
      <circle class="ojo" cx="118" cy="96" r="14"/><circle class="pupila" cx="115" cy="98" r="7"/>
    </g>
  </svg>`;
}

async function api(url, opciones = {}) {
  const r = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opciones,
  });
  let datos = null;
  try { datos = await r.json(); } catch (_) {}
  if (!r.ok) {
    const det = datos && datos.detail;
    const msg = typeof det === "string" ? det : Array.isArray(det) ? "Revisa los datos del formulario." : "Algo falló, intenta de nuevo.";
    throw new Error(msg);
  }
  return datos;
}

const ROLES = { puente: "Constructor de puente", torres: "Constructor de torres", libre: "Ayuda donde haga falta" };
const ORILLAS = { hotel: "Orilla del Hotel", centro: "Orilla del Centro" };
