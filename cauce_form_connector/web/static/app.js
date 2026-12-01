// Interfaz de revisión. JavaScript sin dependencias.
const $ = (s) => document.querySelector(s);
const state = { tab: "lab", analysis: null, proposals: [], columns: [], rows: 0, mapping: {} };

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function msg(el, text, kind = "info") {
  el.textContent = text;
  el.className = "msg " + kind;
}

// Testigo de la sesión (E13): llega en el fragmento al abrir la interfaz; sin él la API no devuelve valores.
const SESION = (() => {
  const m = location.hash.match(/sesion=([A-Za-z0-9_-]+)/);
  let t = m ? m[1] : null;
  try { if (t) sessionStorage.setItem("cauce_sesion", t); else t = sessionStorage.getItem("cauce_sesion"); } catch (_) { /* sin almacenamiento */ }
  if (m) history.replaceState(null, "", location.pathname + location.search);
  return t || "";
})();

// E15: abierta sin testigo (marcador, dirección escrita a mano, otra pestaña) la página no puede hacer nada que cambie
// estado y lo que muestra (p. ej. la modalidad) puede no ser el actual. Se dice claramente en lugar de fallar en cada botón.
if (!SESION) {
  document.addEventListener("DOMContentLoaded", () => {
    const aviso = document.createElement("p");
    aviso.id = "sin-sesion";
    aviso.className = "msg error";
    aviso.textContent = "Esta ventana no tiene la sesión del puesto: ábrala desde Monitor con «Abrir Forms» (o confirme los envíos " +
      "desde la Cola de Monitor). Así no puede preparar, confirmar ni cambiar nada, y algunos datos pueden no estar al día.";
    document.body.prepend(aviso);
  });
}

async function api(path, opts = {}) {
  opts.headers = Object.assign({}, opts.headers || {}, { "X-Cauce-Sesion": SESION });
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `Error ${r.status}`);
  return data;
}
// La captura contiene datos personales: se pide con el testigo de la sesión y se muestra desde memoria.
async function mostrarCaptura(alt) {
  try {
    const r = await fetch("/api/screenshot", { headers: { "X-Cauce-Sesion": SESION }, cache: "no-store" });
    if (!r.ok) throw new Error();
    const img = document.createElement("img");
    img.alt = alt; img.src = URL.createObjectURL(await r.blob());
    img.onload = () => URL.revokeObjectURL(img.src);
    $("#captura").replaceChildren(img);
  } catch (_) { $("#captura").textContent = "Captura no disponible."; }
}
const postJSON = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

// ------------------------------------------------------------ pestañas
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  state.tab = b.dataset.tab;
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("activo", t === b));
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = p.dataset.panel !== state.tab));
}));

$("#html-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (f) $("#html-in").value = await f.text();
});

// ------------------------------------------------------------ análisis
function renderFields(a) {
  const blocked = a.safety.blocked
    ? `<div class="msg error"><strong>Requiere intervención humana:</strong> ${a.safety.reasons.map(esc).join(" ")} No se rellenará.</div>` : "";
  const warns = a.warnings.map((w) => `<div class="msg aviso">${esc(w)}</div>`).join("");
  const forms = a.forms.map((f) => `
    <h3>Formulario «${esc(f.id || f.name || f.key)}» · ${f.fields.length} campos
      ${f.submit_buttons.length ? `· envío: ${f.submit_buttons.map(esc).join(", ")}` : ""}
      ${f.visible === false ? ' · <span class="aviso">oculto (pestaña o panel sin abrir)</span>' : ""}</h3>
    ${f.destino_restringido ? `<div class="msg error" data-destino-restringido><strong>Destino de envío restringido:</strong> ${esc(f.destino_restringido)}. Se puede analizar, pero no se aprobará ni preparará un perfil operativo con este formulario.</div>` : ""}
    <table><thead><tr><th>Etiqueta</th><th>Tipo</th><th>Oblig.</th><th>Validaciones</th><th>Opciones</th><th>Selector</th></tr></thead><tbody>
    ${f.fields.map((c) => `<tr class="${c.visible ? "" : "oculto"}">
      <td>${esc(c.label || c.placeholder || c.name)}${c.confirms ? ' <span class="chip">confirmación</span>' : ""}${c.visible ? "" : ' <span class="chip">oculto</span>'}</td>
      <td>${esc(c.type)}</td><td>${c.required ? "sí" : ""}</td>
      <td>${esc([c.pattern && "patrón " + c.pattern, c.minlength != null && "mín " + c.minlength, c.maxlength != null && "máx " + c.maxlength,
                 c.min && "≥ " + c.min, c.max && "≤ " + c.max, c.blocks_paste && "bloquea pegar"].filter(Boolean).join(" · "))}</td>
      <td>${esc(c.options.map((o) => o.label || o.value).join(" | "))}</td>
      <td><code>${esc(c.selector)}</code></td></tr>`).join("")}
    </tbody></table>`).join("");
  $("#campos").innerHTML = blocked + warns + forms;
}

$("#btn-analizar").addEventListener("click", async () => {
  const body = { mode: state.tab };
  if (state.tab === "lab") body.lab = $("#lab-sel").value;
  if (state.tab === "html") { body.html = $("#html-in").value; body.engine = $("#html-static").checked ? "static" : "browser"; }
  if (state.tab === "url") { body.url = $("#url-in").value; body.authorized = $("#url-auth").checked; }
  msg($("#analisis-msg"), "Analizando… (puede tardar unos segundos si la página es dinámica)");
  try {
    const r = await postJSON("/api/analyze", body);
    state.analysis = r.analysis;
    const n = r.analysis.forms.reduce((s, f) => s + f.fields.length, 0);
    msg($("#analisis-msg"), `${n} campos detectados en ${r.analysis.forms.length} formulario(s) · motor: ${r.analysis.engine === "browser" ? "navegador" : "estático"}`, "ok");
    renderFields(r.analysis);
    setProposals(r.proposals);
  } catch (e) { msg($("#analisis-msg"), e.message, "error"); }
});

// ------------------------------------------------------------ datos
$("#data-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  try {
    const r = await api("/api/data", { method: "POST", body: fd });
    state.columns = r.columns; state.rows = r.rows;
    msg($("#datos-msg"), `${r.rows} fila(s), ${r.columns.length} columnas`, "ok");
    $("#row-sel").innerHTML = Array.from({ length: r.rows }, (_, i) => `<option value="${i}">Fila ${i + 1}</option>`).join("");
    $("#datos-preview").innerHTML = `<table><thead><tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>
      ${r.preview.map((row) => `<tr>${r.columns.map((c) => `<td>${esc(row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    setProposals(r.proposals);
  } catch (err) { msg($("#datos-msg"), err.message, "error"); }
});

// ------------------------------------------------------------ correspondencias
function fieldByKey(k) {
  for (const f of state.analysis?.forms || []) for (const c of f.fields) if (c.key === k) return c;
  return null;
}

function setProposals(props) {
  state.proposals = props || [];
  state.mapping = {};
  state.proposals.forEach((p) => (state.mapping[p.field_key] = p.column));
  renderMapping();
}

function renderMapping() {
  if (!state.proposals.length) {
    $("#map-tabla").innerHTML = '<p class="ayuda">Analice un formulario y cargue datos para ver propuestas.</p>';
    return;
  }
  const opts = (sel) => ['<option value="">— no rellenar —</option>']
    .concat(state.columns.map((c) => `<option ${c === sel ? "selected" : ""}>${esc(c)}</option>`)).join("");
  $("#map-tabla").innerHTML = `<table><thead><tr><th>Campo</th><th>Columna de datos</th><th>Confianza</th><th>Estado</th><th>Motivo</th></tr></thead><tbody>
    ${state.proposals.map((p) => {
      const f = fieldByKey(p.field_key) || {};
      return `<tr><td>${esc(f.label || p.field_key)} <small>(${esc(f.type || "")})</small></td>
        <td><select data-key="${esc(p.field_key)}">${opts(state.mapping[p.field_key])}</select></td>
        <td>${Math.round(p.confidence * 100)}%</td><td><span class="estado ${esc(p.status)}">${esc(p.status.replace("_", " "))}</span></td>
        <td><small>${esc(p.reason)}</small></td></tr>`;
    }).join("")}</tbody></table>`;
  document.querySelectorAll("#map-tabla select").forEach((s) => s.addEventListener("change", () => {
    state.mapping[s.dataset.key] = s.value || null;
    s.closest("tr").querySelector(".estado").textContent = s.value ? "manual" : "ignorado";
    s.closest("tr").querySelector(".estado").className = "estado manual";
  }));
}

async function loadProfiles() {
  const list = await api("/api/profiles");
  $("#perfil-sel").innerHTML = '<option value="">— Configuraciones guardadas —</option>' +
    list.map((p) => `<option value="${esc(p.name)}">${esc(p.name)} · ${esc(p.source_label)}</option>`).join("");
}

$("#btn-guardar").addEventListener("click", async () => {
  try {
    const r = await postJSON("/api/profiles", { name: $("#perfil-nombre").value, mapping: state.mapping });
    msg($("#perfil-msg"), `Guardado en profiles/${r.saved}`, "ok");
    loadProfiles();
  } catch (e) { msg($("#perfil-msg"), e.message, "error"); }
});

$("#btn-cargar").addEventListener("click", async () => {
  const name = $("#perfil-sel").value;
  if (!name) return;
  try {
    const r = await api("/api/profiles/" + encodeURIComponent(name));
    Object.assign(state.mapping, r.mapping);
    renderMapping();
    const extra = r.same_structure === false ? ` · El formulario cambió: faltan ${r.missing_fields.length}, nuevos ${r.new_fields.length}.` : "";
    msg($("#perfil-msg"), `Configuración «${name}» aplicada${extra}`, r.same_structure === false ? "aviso" : "ok");
  } catch (e) { msg($("#perfil-msg"), e.message, "error"); }
});

// ------------------------------------------------------------ relleno
$("#btn-fill").addEventListener("click", async () => {
  msg($("#fill-msg"), "Escribiendo en el navegador… no toque esa ventana hasta que termine.");
  $("#resultados").innerHTML = "";
  try {
    const r = await postJSON("/api/fill", { mapping: state.mapping, row_index: +$("#row-sel").value || 0, delay_ms: +$("#delay").value });
    const rep = r.report;
    if (rep.blocked) { msg($("#fill-msg"), "No se rellenó: " + rep.blocked_reasons.join(" "), "error"); return; }
    msg($("#fill-msg"), rep.ok ? `Completado y verificado en ${rep.duration_ms} ms. Detenido antes del envío.`
      : "Terminado con diferencias: Forms NO enviará este relleno. Revise los campos marcados y vuelva a rellenar.", rep.ok ? "ok" : "error");
    refrescarTrabajo();
    $("#resultados").innerHTML = `<table><thead><tr><th>Campo</th><th>Método</th><th>Teclas</th><th>Esperado</th><th>Registrado</th><th>Estado</th><th>Detalle</th></tr></thead><tbody>
      ${rep.results.map((x) => `<tr><td>${esc(x.label || x.field_key)}${x.discovered_late ? ' <span class="chip">apareció al rellenar</span>' : ""}</td>
        <td>${esc(x.method)}</td><td>${x.keystrokes || ""}</td><td>${esc(x.expected)}</td><td>${esc(x.actual)}</td>
        <td><span class="estado ${esc(x.status)}">${esc(x.status)}</span></td><td><small>${esc(x.detail || x.validation_message || x.page_error)}</small></td></tr>`).join("")}
      </tbody></table>
      ${rep.confirmations.length ? `<h3>Confirmaciones</h3><ul>${rep.confirmations.map((c) => `<li class="${c.match ? "ok" : "error"}">${esc(c.label)}: ${esc(c.detail)}</li>`).join("")}</ul>` : ""}
      ${rep.submit_buttons.length ? `<p>Botón de envío detectado (no pulsado): <strong>${rep.submit_buttons.map(esc).join(", ")}</strong></p>` : ""}`;
    mostrarCaptura("Captura del formulario rellenado");
  } catch (e) { msg($("#fill-msg"), e.message, "error"); }
});

const TXT_ESTADO = { confirmada: "confirmada (acuse verificado)", incierta: "resultado desconocido", en_curso: "en curso",
  no_enviada: "no enviada", rechazada: "rechazada por el portal", revisada: "revisada por un operador" };
// A8: una «revisada» se presenta según el resultado que dejó el operador; sin resultado NO es una confirmación
const TXT_REVISADA = { sin_determinar: "revisada: resultado sin determinar (sigue bloqueada)",
  recibido: "revisada: el portal lo recibió", no_recibido: "revisada: el portal no lo recibió" };
function textoEstado(o) {
  if (o.estado === "revisada") return TXT_REVISADA[o.resultado_revision || "sin_determinar"] || TXT_ESTADO.revisada;
  return TXT_ESTADO[o.estado] || o.estado;
}
function claseEstado(o) { return o.situacion === "sin_determinar" ? "sin_determinar" : o.estado; }

$("#btn-enviar").addEventListener("click", async () => {
  const b = $("#btn-enviar");
  b.disabled = true;                       // un doble clic no envía dos veces (el servidor también lo impide)
  msg($("#envio-msg"), "Enviando… no cierre el navegador. No se repetirá automáticamente.", "info");
  try {
    const r = await postJSON("/api/submit", { phrase: $("#frase").value });
    const op = r.operacion || {};
    const kind = op.estado === "confirmada" ? "ok" : op.estado === "incierta" ? "error" : "aviso";
    msg($("#envio-msg"), `Operación ${op.id}: ${textoEstado(op)}${op.folio ? " · folio " + op.folio : ""}. ${r.nota}`, kind);
    $("#frase").value = "";
    mostrarCaptura("Captura tras el envío");
  } catch (e) { msg($("#envio-msg"), e.message, "error"); }
  finally { b.disabled = false; refrescarEstado(); refrescarOperaciones(); refrescarTrabajo(); }
});

// ------------------------------------------------------------ estado del puesto y operaciones
const TXT_MOTOR = { conectado: ["Network Engine conectado", "ok"], no_disponible: ["Network Engine no disponible", "aviso"],
  no_configurado: ["Network Engine no configurado", "neutro"], credencial_invalida: ["Credencial de Network Engine no válida", "error"],
  credencial_incorrecta: ["Credencial de Network Engine incorrecta", "error"], limitado: ["Network Engine: espaciando latidos", "aviso"],
  sesion_ocupada: ["Network Engine: sesión ocupada", "error"], configuracion_invalida: ["Configuración de Network Engine no válida", "error"] };
const TXT_RED = { verificada: ["Conectividad verificada", "ok"], degradada: ["Conectividad degradada", "aviso"],
  perdida: ["Conectividad perdida", "error"], desconocida: ["Conectividad sin mediciones", "neutro"],
  desactualizada: ["Información de conectividad desactualizada", "aviso"], sin_diagnostico: ["Sin diagnóstico de red", "neutro"] };
const TXT_FASE = { iniciada: "Sesión iniciada", activa: "Sesión activa", perdida_conectividad: "Sesión sin conectividad",
  recuperada: "Sesión recuperada", requiere_intervencion: "Sesión: revisión humana necesaria", incierta: "Sesión incierta",
  interrumpida: "Sesión interrumpida (navegador)", cerrada: "Sesión cerrada" };
const TXT_MOTIVO = { operation_interrupted: "una operación se interrumpió con el resultado sin confirmar",
  engine_restart_during_operation: "Network Engine se reinició durante una operación", session_expired: "la sesión del portal caducó",
  previous_state_unreadable: "el estado anterior de Network Engine no se pudo leer", state_recovered_from_backup: "Network Engine usó su copia de respaldo" };

function ind(el, [texto, kind]) { el.textContent = texto; el.className = "ind " + kind; }

async function refrescarEstado() {
  let d;
  try { d = await api("/api/diagnostico"); } catch (_) { return; }
  ind($("#ind-motor"), TXT_MOTOR[d.motor] || [d.motor, "neutro"]);
  ind($("#ind-red"), TXT_RED[d.conectividad] || [d.conectividad, "neutro"]);
  const fase = d.fase ? [TXT_FASE[d.fase] || d.fase, d.fase === "activa" || d.fase === "recuperada" ? "ok"
    : d.fase === "iniciada" ? "neutro" : d.fase === "requiere_intervencion" || d.fase === "interrumpida" ? "error" : "aviso"]
    : ["Sesión: sin datos del motor", "neutro"];
  ind($("#ind-sesion"), fase);
  const inciertas = d.operaciones_inciertas ?? d.operaciones_abiertas;
  const sinDeterminar = d.operaciones_sin_determinar || 0, identidades = d.identidades_por_revisar || 0;
  // «ninguna pendiente» SOLO si no hay nada abierto, sin determinar ni identidades por aclarar (A8)
  ind($("#ind-op"), d.operacion === "in_progress" || d.operacion_viva ? ["Operación en curso", "aviso"]
    : inciertas ? [`Resultado desconocido: ${inciertas}`, "error"]
    : sinDeterminar ? [`Sin resultado determinado: ${sinDeterminar}`, "error"]
    : identidades ? [`Identidad por aclarar: ${identidades}`, "error"]
    : d.revision_general ? ["Revisión general pendiente", "error"]
    : d.pendientes_total === undefined ? ["Operación: sin datos", "neutro"] : ["Operación: ninguna pendiente", "neutro"]);
  $("#estado-texto").textContent = d.motor_texto + (d.etiqueta ? ` Puesto: ${d.etiqueta}.` : "") +
    (d.ultima_respuesta_s != null && d.motor === "conectado" ? ` Última respuesta hace ${Math.round(d.ultima_respuesta_s)} s.` : "");
  // Una sola alerta de revisión, con sus motivos (sin alarmas repetidas ni contradictorias)
  const motivos = [];
  if (d.revision_general) motivos.push(`El registro de operaciones necesita revisión de un operador (${d.revision_general.motivo}). No se envía nada hasta entonces.`);
  if (inciertas) motivos.push(`${inciertas} operación(es) con resultado desconocido en este puesto: compruebe el acuse o pida la revisión.`);
  if (sinDeterminar) motivos.push(`${sinDeterminar} operación(es) revisada(s) con resultado sin determinar: siguen bloqueadas y no cuentan como confirmadas. Un operador debe dejar el resultado (recibido o no recibido).`);
  if (identidades) motivos.push(`${identidades} expediente(s) con identidad ambigua frente a un envío anterior: no se envían hasta que un operador decida si es el mismo expediente.`);
  if (d.requiere_persona) motivos.push(`Network Engine pide revisión humana: ${TXT_MOTIVO[d.motivo] || d.motivo || "motivo no indicado"}. La resuelve un operador autorizado (centro de revisiones), no este puesto.`);
  const rv = $("#revision");
  rv.hidden = !motivos.length;
  rv.innerHTML = motivos.length ? `<strong>Revisión humana necesaria</strong><ul>${motivos.map((m) => `<li>${esc(m)}</li>`).join("")}</ul>` : "";
}

async function refrescarOperaciones() {
  let r;
  try { r = await api("/api/operaciones?limit=10"); } catch (_) { return; }
  const tabla = (ops) => `<table><thead><tr><th>Operación</th><th>Estado</th><th>Motivo</th><th>Folio</th><th>Hora (UTC)</th><th></th></tr></thead><tbody>
    ${ops.map((o) => `<tr><td><code>${esc(o.id)}</code></td><td><span class="estado ${esc(claseEstado(o))}">${esc(textoEstado(o))}</span></td>
      <td><small>${esc(o.motivo || "")}</small></td><td>${esc(o.folio || "")}</td><td><small>${esc((o.actualizada || "").slice(11, 19))}</small></td>
      <td>${o.estado === "incierta" && o.verificable ? `<button class="verificar" data-op="${esc(o.id)}">Comprobar acuse</button>` : ""}</td></tr>`).join("")}
    </tbody></table>`;
  // A8: lo «sin determinar» va con lo pendiente; nunca junto a lo confirmado
  const pend = r.operaciones.filter((o) => (o.situacion || (o.estado === "incierta" || o.estado === "en_curso" ? "pendiente" : "cerrada")) !== "cerrada");
  const cerr = r.operaciones.filter((o) => !pend.includes(o));
  const acl = r.aclaraciones || [];
  $("#operaciones-pendientes").innerHTML = (pend.length ? tabla(pend) : "") +
    (acl.length ? `<p class="msg aviso">Identidad por aclarar (no se envía): ${acl.map((a) => `<code>${esc(a.id)}</code> frente a <code>${esc(a.previa)}</code>`).join(", ")}</p>` : "") +
    (pend.length || acl.length || r.revision_general ? "" : '<p class="ayuda">Ninguna operación pendiente ni sin resultado determinado.</p>');
  $("#operaciones").innerHTML = cerr.length ? tabla(cerr) : '<p class="ayuda">Sin operaciones cerradas todavía.</p>';
  document.querySelectorAll("button.verificar").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      const v = await postJSON(`/api/operaciones/${b.dataset.op}/verificar`, {});
      msg($("#envio-msg"), v.cambio ? `Acuse verificado: ${v.operacion.folio}.` : "El portal no tiene constancia todavía: sigue pendiente de revisión (no se reenvía).", v.cambio ? "ok" : "aviso");
    } catch (e) { msg($("#envio-msg"), e.message, "error"); }
    refrescarEstado(); refrescarOperaciones();
  }));
}

$("#btn-cerrar").addEventListener("click", async () => {
  try {
    await postJSON("/api/close", {});
    state.analysis = null; state.proposals = []; state.columns = []; state.mapping = {};
    ["#campos", "#datos-preview", "#resultados", "#captura"].forEach((s) => ($(s).innerHTML = ""));
    $("#row-sel").innerHTML = ""; $("#data-file").value = "";
    renderMapping();
    msg($("#cerrar-msg"), "Navegador cerrado y datos descartados de la memoria.", "ok");
  } catch (e) { msg($("#cerrar-msg"), e.message, "error"); }
});

$("#btn-audit").addEventListener("click", async () => {
  const ev = await api("/api/audit");
  $("#audit").textContent = ev.map((e) => JSON.stringify(e)).join("\n");
});

// ------------------------------------------------------------ modalidades y estado del trabajo
const TXT_PARADA = { relleno_con_diferencias: "el relleno tuvo diferencias", operacion_con_resultado_desconocido: "hay una operación con resultado desconocido",
  identidad_por_aclarar: "hay una identidad de expediente por aclarar", revision_sin_resultado: "hay una revisión sin resultado",
  revision_general_pendiente: "el registro necesita revisión general", network_engine_pide_revision: "Network Engine pide revisión",
  network_engine_no_disponible: "Network Engine no está disponible", portal_no_automatizable: "la página no es el portal de laboratorio verificable",
  detenida_por_la_persona: "la detuvo usted", envio_rechazado: "Forms se negó a enviar" };
function textoParada(m) {
  if (!m) return "completado";
  if (m.startsWith("resultado_")) return `un envío terminó como «${m.slice(10)}» (no confirmado)`;
  if (m.startsWith("bloqueada_")) return `el registro bloqueó un envío (${m.slice(10)})`;
  if (m.startsWith("conectividad_")) return `conectividad ${m.slice(13)}`;
  return TXT_PARADA[m] || m;
}
function mostrarBloques(mod) {
  $("#bloque-manual").hidden = mod !== "manual";
  $("#bloque-supervisada").hidden = mod !== "supervisada";
  $("#bloque-automatica").hidden = mod !== "automatica";
}
async function cargarModalidad() {
  let d;
  try { d = await api("/api/modalidad"); } catch (_) { return; }
  const sel = $("#modalidad-sel");
  sel.value = d.modalidad;
  sel.querySelector('option[value="automatica"]').disabled = !d.automatica_permitida;
  if (!d.automatica_permitida) sel.querySelector('option[value="automatica"]').textContent = "Automática (desactivada en este puesto)";
  mostrarBloques(d.modalidad);
}
$("#modalidad-sel").addEventListener("change", async (e) => {
  try {
    const d = await postJSON("/api/modalidad", { modalidad: e.target.value });
    mostrarBloques(d.modalidad);
    msg($("#modalidad-msg"), `Modalidad activa: ${d.modalidad}.`, "ok");
  } catch (err) { msg($("#modalidad-msg"), err.message, "error"); cargarModalidad(); }
  refrescarTrabajo();
});
function filasDe(texto) {
  const out = [];
  for (const parte of texto.split(",").map((x) => x.trim()).filter(Boolean)) {
    const m = parte.match(/^(\d+)(?:-(\d+))?$/);
    if (!m) throw new Error(`Filas no válidas: «${parte}»`);
    const a = +m[1], b = m[2] ? +m[2] : a;
    for (let i = a; i <= b; i++) out.push(i - 1);
  }
  return out;
}
$("#btn-auto").addEventListener("click", async () => {
  try {
    await postJSON("/api/auto/iniciar", { mapping: state.mapping, filas: filasDe($("#auto-filas").value),
      frase: $("#auto-frase").value, delay_ms: +$("#delay").value });
    $("#auto-frase").value = "";
    msg($("#modalidad-msg"), "Lote automático iniciado. No toque la ventana del navegador mientras trabaja.", "info");
  } catch (e) { msg($("#modalidad-msg"), e.message, "error"); }
  refrescarTrabajo();
});
$("#btn-auto-parar").addEventListener("click", async () => {
  try { await postJSON("/api/auto/detener", {}); } catch (e) { msg($("#modalidad-msg"), e.message, "error"); }
  refrescarTrabajo();
});
async function refrescarTrabajo() {
  let t;
  try { t = await api("/api/trabajo"); } catch (_) { return; }
  const r = t.ultimo_relleno, l = t.lote, partes = [];
  partes.push(`<div><strong>Modalidad activa:</strong> ${esc(t.modalidad)}</div>`);
  if (t.expediente_preparado) partes.push(`<div><strong>Perfil:</strong> ${esc(t.expediente_preparado.perfil)}${t.expediente_preparado.faltan.length ? ' · <span class="error">faltan datos: ' + t.expediente_preparado.faltan.map(esc).join(", ") + "</span>" : ""}</div>`);
  partes.push(`<div><strong>Expediente en proceso:</strong> ${t.en_curso ? `fila ${t.en_curso.fila}${t.en_curso.expediente ? " · " + esc(t.en_curso.expediente) : ""}` : "ninguno"}</div>`);
  if (r) {
    partes.push(`<div><strong>Último relleno (fila ${r.fila + 1}):</strong> ${r.ok ? '<span class="ok">correcto, todos los campos verificados</span>'
      : `<span class="error">con diferencias (${r.con_diferencias})${r.campos_con_diferencias.length ? ": " + r.campos_con_diferencias.map(esc).join(", ") : ""}. No se enviará.</span>`}</div>`);
    partes.push(`<div><strong>Acuse verificable:</strong> ${r.acuse_verificable ? '<span class="ok">sí (portal propio)</span>' : '<span class="aviso">no: el resultado de un envío quedará por revisar</span>'}</div>`);
  }
  if (l && (l.en_marcha || l.resultados.length)) {
    const conf = l.resultados.filter((x) => x.estado === "confirmada").length;
    partes.push(`<div><strong>Lote automático:</strong> ${l.en_marcha ? "en marcha" : "terminado: " + esc(textoParada(l.motivo_parada))} · ${conf} confirmada(s) de ${l.filas.length}${l.detalle ? " · " + esc(l.detalle) : ""}</div>`);
  }
  $("#trabajo").innerHTML = partes.join("");
}

// ------------------------------------------------------------ perfiles de formulario y expediente (E12)
const TXT_PERFIL = { aprobado: "aprobado", pendiente_revision: "pendiente de revisión",
  requiere_nueva_aprobacion: "cambió desde su aprobación: apruébelo de nuevo", no_valido: "archivo no válido" };
const perfilSel = { archivo: null, detalle: null };

async function cargarPerfilesFormulario() {
  let lista = [];
  try { lista = await api("/api/perfiles-formulario"); } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); return; }
  if (!lista.length) { $("#perfiles-lista").innerHTML = '<p class="ayuda">Sin perfiles todavía. Importe el que descargó de la vista previa.</p>'; return; }
  // E15: un borrador nunca aprobado («pendiente de revisión» o archivo no válido) se puede eliminar desde aquí
  const borrable = (p) => p.estado === "pendiente_revision" || p.estado === "no_valido";
  $("#perfiles-lista").innerHTML = `<table><thead><tr><th></th><th>Perfil</th><th>Formulario</th><th>Campos</th><th>Estado</th><th></th></tr></thead><tbody>
    ${lista.map((p) => `<tr><td><input type="radio" name="perfil-elegido" value="${esc(p.archivo)}" ${p.archivo === perfilSel.archivo ? "checked" : ""} ${p.estado === "no_valido" ? "disabled" : ""}></td>
      <td>${esc(p.nombre || p.perfil || p.archivo)}</td><td>${esc(p.url)}</td><td>${p.campos}</td>
      <td class="estado ${p.estado === "aprobado" ? "confirmada" : "incierta"}">${esc(TXT_PERFIL[p.estado] || p.estado)}</td>
      <td>${borrable(p) ? `<button class="pf-eliminar" data-archivo="${esc(p.archivo)}" title="Elimina este borrador (no aprobado)">Eliminar borrador</button>` : `<button class="pf-archivar" data-archivo="${esc(p.archivo)}" title="Lo retira de la lista conservando su historial (aprobación y estructura)">Archivar</button>`}</td></tr>`).join("")}</tbody></table>`;
  document.querySelectorAll('input[name="perfil-elegido"]').forEach((r) => r.addEventListener("change", () => abrirPerfil(r.value)));
  // E15: archivar un perfil aprobado que ya no se usa (dos pulsaciones); su historial queda en «Archivados»
  document.querySelectorAll("button.pf-archivar").forEach((b) => b.addEventListener("click", async () => {
    const archivo = b.dataset.archivo;
    if (b.dataset.confirmar !== "1") {
      b.dataset.confirmar = "1"; b.textContent = "Pulse otra vez para archivar";
      setTimeout(() => { if (b.isConnected) { b.dataset.confirmar = ""; b.textContent = "Archivar"; } }, 5000);
      return;
    }
    try {
      const r = await api("/api/perfiles-formulario/" + encodeURIComponent(archivo) + "/archivar", { method: "POST" });
      if (perfilSel.archivo === archivo) { perfilSel.archivo = null; perfilSel.detalle = null; $("#perfil-detalle").hidden = true; }
      msg($("#perfil-p-msg"), `Perfil «${archivo}» archivado (${r.estado_al_archivar}); se conserva: ${r.conservado.join(", ")}.`, "ok");
    } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
    cargarPerfilesFormulario();
  }));
  pintarArchivados();
  document.querySelectorAll("button.pf-eliminar").forEach((b) => b.addEventListener("click", async () => {
    const archivo = b.dataset.archivo;
    if (b.dataset.confirmar !== "1") {        // dos pulsaciones, sin ventana nativa
      b.dataset.confirmar = "1"; b.textContent = "Pulse otra vez para eliminar";
      setTimeout(() => { if (b.isConnected) { b.dataset.confirmar = ""; b.textContent = "Eliminar borrador"; } }, 5000);
      return;
    }
    try {
      await api("/api/perfiles-formulario/" + encodeURIComponent(archivo), { method: "DELETE" });
      if (perfilSel.archivo === archivo) { perfilSel.archivo = null; perfilSel.detalle = null; $("#perfil-detalle").hidden = true; }
      msg($("#perfil-p-msg"), `Borrador «${archivo}» eliminado.`, "ok");
    } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
    cargarPerfilesFormulario();
  }));
}

function pintarPerfil(d) {
  perfilSel.archivo = d.archivo; perfilSel.detalle = d;
  $("#perfil-detalle").hidden = false;
  $("#perfil-titulo").textContent = `${d.nombre || d.perfil} (${d.perfil})`;
  $("#perfil-estado").innerHTML = `Estado: <strong>${esc(TXT_PERFIL[d.estado] || d.estado)}</strong>${d.aprobado_por ? " · aprobado por " + esc(d.aprobado_por) : ""} · ${esc(d.url)}`;
  $("#perfil-confirmar").placeholder = `Escriba ${d.archivo} para aprobar`;
  const opciones = (sel) => d.rutas_expediente.map((r) => `<option ${r === sel ? "selected" : ""}>${esc(r)}</option>`).join("")
    + (d.rutas_expediente.includes(sel) ? "" : `<option selected>${esc(sel)}</option>`);
  $("#perfil-campos").innerHTML = `<table><thead><tr><th>Dato</th><th>Campo del formulario</th><th>Dato del expediente (Monitor)</th><th>Notas</th><th>Quitar</th></tr></thead><tbody>
    ${d.campos.map((c) => `<tr data-logico="${esc(c.logico)}"><td>${esc(c.logico)}</td>
      <td><input class="pf-clave" value="${esc(c.clave)}"></td><td><select class="pf-ruta">${opciones(c.ruta)}</select></td>
      <td>${c.equivalencia ? "tabla de equivalencias " : ""}${c.formato_fecha ? "fecha " + esc(c.formato_fecha) + " " : ""}${c.pendiente ? '<span class="aviso">por revisar</span>' : ""}</td>
      <td><input type="checkbox" class="pf-quitar"></td></tr>`).join("")}</tbody></table>
    ${d.pendientes_revision.length ? `<p class="ayuda">Sin correspondencia todavía: ${d.pendientes_revision.map((x) => esc(x.nombre_logico || x.clave || "")).join(", ")}</p>` : ""}`;
}

async function pintarArchivados() {
  let l = [];
  try { l = await api("/api/perfiles-formulario-archivados"); } catch (_) { return; }
  const el = $("#perfiles-archivados");
  if (!el) return;
  el.innerHTML = l.length ? `<details><summary>Archivados (${l.length})</summary><table><thead><tr><th>Perfil</th><th>Archivado</th><th>Estado al archivar</th><th>Aprobado por</th><th>Conservado</th></tr></thead><tbody>`
    + l.map((x) => `<tr><td>${esc(x.archivo)}</td><td>${esc(x.archivado_en)}</td><td>${esc(TXT_PERFIL[x.estado_al_archivar] || x.estado_al_archivar || "")}</td><td>${esc(x.aprobado_por || "—")}</td><td>${esc((x.conservado || []).join(", "))}</td></tr>`).join("")
    + "</tbody></table></details>" : "";
}

async function abrirPerfil(archivo) {
  try { pintarPerfil(await api("/api/perfiles-formulario/" + encodeURIComponent(archivo))); msg($("#perfil-p-msg"), "", "info"); }
  catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
}

$("#btn-perfil-importar").addEventListener("click", async () => {
  const f = $("#perfil-archivo").files[0];
  if (!f) return msg($("#perfil-p-msg"), "Elija el archivo del perfil.", "error");
  let perfil;
  try { perfil = JSON.parse(await f.text()); } catch (_) { return msg($("#perfil-p-msg"), "El archivo no es JSON.", "error"); }
  try {
    const d = await postJSON("/api/perfiles-formulario/importar", { perfil, reemplazar: $("#perfil-reemplazar").checked });
    pintarPerfil(d); await cargarPerfilesFormulario();
    msg($("#perfil-p-msg"), "Perfil importado. Revise las correspondencias y apruébelo.", "ok");
  } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
});

$("#btn-perfil-guardar").addEventListener("click", async () => {
  const campos = {}, quitar = [];
  document.querySelectorAll("#perfil-campos tr[data-logico]").forEach((tr) => {
    const l = tr.dataset.logico;
    if (tr.querySelector(".pf-quitar").checked) quitar.push(l);
    else campos[l] = { clave: tr.querySelector(".pf-clave").value.trim(), ruta: tr.querySelector(".pf-ruta").value };
  });
  try {
    pintarPerfil(await postJSON(`/api/perfiles-formulario/${encodeURIComponent(perfilSel.archivo)}/correspondencias`, { campos, quitar }));
    await cargarPerfilesFormulario();
    msg($("#perfil-p-msg"), "Correspondencias guardadas. El perfil necesita aprobación antes de usarse.", "ok");
  } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
});

$("#btn-perfil-aprobar").addEventListener("click", async () => {
  const b = $("#btn-perfil-aprobar"); b.disabled = true;
  msg($("#perfil-p-msg"), "Comprobando el formulario y guardando el perfil aprobado…", "info");
  try {
    const d = await postJSON(`/api/perfiles-formulario/${encodeURIComponent(perfilSel.archivo)}/aprobar`, {
      aprobado_por: $("#perfil-revisor").value.trim(), confirmar: $("#perfil-confirmar").value.trim(),
      autorizado: $("#perfil-autorizado").checked });
    pintarPerfil(d); await cargarPerfilesFormulario();
    msg($("#perfil-p-msg"), "Perfil aprobado. Ya puede preparar expedientes con él.", "ok");
  } catch (e) { msg($("#perfil-p-msg"), e.message, "error"); }
  finally { b.disabled = false; }
});

$("#btn-preparar").addEventListener("click", async () => {
  const f = $("#expediente-archivo").files[0], out = $("#preparar-msg");
  if (!perfilSel.archivo) return msg(out, "Elija un perfil.", "error");
  if (!f) return msg(out, "Elija el expediente (JSON de Monitor).", "error");
  let expediente;
  try { expediente = JSON.parse(await f.text()); } catch (_) { return msg(out, "El expediente no es JSON.", "error"); }
  const b = $("#btn-preparar"); b.disabled = true;
  msg(out, "Abriendo el formulario, rellenando y verificando…", "info");
  try {
    const d = await postJSON("/api/expediente/preparar", { perfil: perfilSel.archivo, expediente,
      autorizado: $("#perfil-autorizado").checked, delay_ms: Number($("#delay").value) || null,
      por_etapas: $("#preparar-etapas").checked, continuar_en_pagina: $("#preparar-continuar").checked });
    const partes = [];
    // E16: condiciones de la reservación leídas en la página (se vuelven a comprobar en cada etapa y antes de ENVIAR)
    if (d.contexto && Object.keys(d.contexto).length) partes.push("Reservación: " + Object.entries(d.contexto).map(([k, v]) => k + " " + v).join(" · ") + ".");
    if (d.envio_permitido) partes.push("Formulario rellenado y verificado. Revise la ventana y envíe según la modalidad (paso 5).");
    else partes.push("Forms NO enviará este expediente: " + (d.faltan.length ? "faltan datos (" + d.faltan.join(", ") + "); complételos en la ventana o corrija el expediente." : "hay campos con diferencias."));
    if (d.avisos.length) partes.push("Avisos: " + d.avisos.join(" "));
    msg(out, partes.join(" "), d.envio_permitido ? "ok" : "error");
  } catch (e) {
    let t = e.message;
    try { const j = JSON.parse(t); t = j.detalle + (j.cambios ? " Cambios: " + JSON.stringify(j.cambios) : "")
      + (j.dimensiones ? " (" + j.dimensiones.join(", ") + ")" : "") + (j.leido ? " En la página: " + Object.entries(j.leido).map(([k, v]) => k + " " + v).join(" · ") + "." : ""); } catch (_) { /* texto normal */ }
    msg(out, t, "error");
    cargarPerfilesFormulario();
  } finally { b.disabled = false; refrescarTrabajo(); }
});

// ------------------------------------------------------------ inicio
(async function init() {
  const labs = await api("/api/lab");
  $("#lab-sel").innerHTML = labs.map((l) => `<option>${esc(l)}</option>`).join("");
  const st = await api("/api/status");
  $("#delay").value = st.typing_delay_ms;
  $("#hosts-info").textContent = st.allowed_hosts.length ? "Dominios registrados: " + st.allowed_hosts.join(", ") : "Ningún dominio externo registrado: se pueden analizar páginas públicas (robots.txt), no operar con ellas.";
  renderMapping();
  loadProfiles();
  cargarPerfilesFormulario();
  asistentePerfil();
  refrescarEstado(); refrescarOperaciones(); cargarModalidad(); refrescarTrabajo();
  setInterval(refrescarTrabajo, 2000);
  setInterval(refrescarEstado, 3000);
  setInterval(refrescarOperaciones, 10000);
})();


// ---------------------------------------------------------------- E15 · asistente de perfiles (sin archivos)
// Reutiliza las API que ya existían: analizar, importar y aprobar. Lo único nuevo es la lista de datos de Monitor.
function asistentePerfil() {
  let esquema = null, campos = [], guardado = null;
  const msg = (t, error) => { $("#ap-msg").textContent = t; $("#ap-msg").className = "msg" + (error ? " error" : ""); };
  const logico = (f) => {
    const base = String(f.name || f.id || f.label || f.key).toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "")
      .replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "campo";
    return (/^[a-z]/.test(base) ? base : "c_" + base).slice(0, 40);
  };
  // E15: obligatorio también por asterisco, ARIA, clase o validación de la página
  const obligatorio = (f) => !!(f.required || f.obligatorio_por);
  const POR = { aria: "aria-required", clase: "clase «required»", asterisco: "asterisco en el rótulo", validacion: "lo exige la página al validar" };
  // E16: el prefijo telefónico (código de país) NO es el teléfono: se deja como lo pone la página
  const esPrefijo = (f) => {
    const t = [f.name, f.id, f.label, f.placeholder, f.aria_label].join(" ").replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase()
      .normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[_\-.]+/g, " ");
    if (/tel-country-code/.test(f.autocomplete || "") || /country ?code|dial ?code|calling ?code|phone ?code|codigo (de |del )?pais|prefijo|\blada\b|indicativo/.test(t)) return true;
    const ops = (f.options || []).slice(0, 300).map((o) => (o.label || "") + " " + (o.value || ""));
    return ops.length >= 5 && ops.filter((o) => /\+\s?\d{1,4}\b/.test(o)).length >= 0.6 * ops.length;
  };
  const sugerir = (f, todos) => {
    if (esPrefijo(f)) return obligatorio(f) ? "" : "@vacio";
    const t = [f.name, f.id, f.label, f.autocomplete, f.type].join(" ").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    // E15: nombre y apellidos separados (si el formulario tiene un campo de apellido)
    const esApellido = (x) => /apellido|last.?name|surname|family.?name|family-name/.test([x.name, x.id, x.label, x.autocomplete].join(" ").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, ""));
    const hayApellido = (todos || []).some(esApellido);
    const reglas = [["correo", /mail|correo/], ["telefono", /tel|phone|celular|movil/], ["fecha_nacimiento", /nacim|birth/],
      ["id_registro_previo", /expediente|registro|folio_previo/],
      ["apellidos", /apellido|last.?name|surname|family.?name/],
      [hayApellido ? "nombres" : "nombre", /nombre|name|given/], ["tipo_tramite", /tipo|tramite/],
      ["sucursal", /sucursal|oficina/], ["region", /region|estado/]];
    const r = reglas.find(([, re]) => re.test(t));
    return r && esquema.datos.some((d) => d.ruta === r[0]) ? r[0] : (obligatorio(f) ? "" : "@vacio");
  };
  // E15: se puede elegir CUALQUIER formulario detectado (los ocultos, marcados); cada propuesta dice por qué
  let analisis = null, formElegido = null;
  const RELLENABLE = (f) => !["hidden", "submit", "button", "reset", "image", "file", "password"].includes(f.type);
  const motivoDe = (f, ruta) => esPrefijo(f) && (!ruta || ruta === "@vacio")
    ? { clase: obligatorio(f) ? "falta" : "opcional", texto: "prefijo telefónico (código de país), no el número: se deja como lo pone la página" + (obligatorio(f) ? "; es OBLIGATORIO: elija «@manual» si la persona debe cambiarlo" : " («@vacio»)") }
    : ruta && ruta !== "@vacio"
    ? { clase: "con", texto: `propuesto: su rótulo o nombre se parece a «${ruta}»` }
    : obligatorio(f) ? { clase: "falta", texto: "sin equivalencia en Monitor y OBLIGATORIO" + (f.obligatorio_por ? ` (${POR[f.obligatorio_por] || f.obligatorio_por})` : "") + ": elija un dato o «@manual» (lo escribe la persona)" }
      : { clase: "opcional", texto: "sin equivalencia en Monitor; es opcional y se deja vacío («@vacio»)" };
  // E15: consultas POST que la página hizo al cargar (p. ej. horas disponibles). Sin aprobarlas, Forms las bloquea.
  const ENVIO = /(register|regist|submit|confirm|save|create|insert|update|delete|cancel|enviar|guardar|reserv|crear|borrar|eliminar|pagar|pay|checkout|login|signin)/i;
  const consultasHtml = () => {
    const rutas = (analisis && analisis.escrituras_vistas) || [];
    if (!rutas.length) return "";
    return `<div id="ap-consultas"><h3>Consultas de la página</h3><p class="ayuda">Al cargar, la página pidió estos datos con POST. Marque solo las que <b>consultan</b> (p. ej. horas disponibles): con el perfil aprobado podrán salir; el envío final nunca.</p>`
      + rutas.map((r, i) => ENVIO.test(r) ? `<div class="ayuda">${esc(r)} · parece un envío: no se ofrece</div>`
        : `<label><input type="checkbox" data-consulta="${esc(r)}"> ${esc(r)}</label>`).join("<br>") + "</div>";
  };
  // E16: condiciones de la reservación que la página MUESTRA fuera del formulario (fecha, hora, personas…). Con el perfil
  // aprobado, Forms las lee al preparar, en cada etapa y antes de ENVIAR; si cambian, se detiene.
  const proponerContexto = async () => {
    const caja = $("#ap-contexto"); if (!caja) return;
    try {
      const r = await api("/api/contexto/proponer", { method: "POST" });
      const p = Object.entries(r.propuesta || {});
      caja.innerHTML = !p.length ? "" : `<h3>Condiciones de la reservación</h3><p class="ayuda">La página muestra estas condiciones fuera del formulario. Marque las que Forms debe comprobar al preparar, en cada etapa y antes de ENVIAR (si cambian, se detiene).</p>`
        + p.map(([k, v]) => `<label><input type="checkbox" checked data-contexto="${esc(k)}" data-spec="${esc(v.spec)}"> ${esc(k)}: «${esc(v.ejemplo)}» <span class="ayuda">(${esc(v.spec)})</span></label>`).join("<br>");
    } catch (_) { caja.innerHTML = ""; }
  };
  const pintarFormulario = (idx) => {
    const form = analisis.forms[idx] || { fields: [] };
    formElegido = form;
    campos = form.fields.filter(RELLENABLE);
    const usados = new Set();
    campos.forEach((f) => { let l = logico(f); while (usados.has(l)) l = (l + "_2").slice(0, 40); usados.add(l); f._logico = l; });
    const opciones = (sel) => ['<option value="">— elija —</option>'].concat(
      esquema.datos.map((d) => `<option value="${esc(d.ruta)}"${d.ruta === sel ? " selected" : ""}>${esc(d.ruta)} · ${esc(d.descripcion)}</option>`),
      esquema.especiales.map((d) => `<option value="${esc(d.ruta)}"${d.ruta === sel ? " selected" : ""}>${esc(d.ruta)} · ${esc(d.descripcion)}</option>`)).join("");
    const props = campos.map((f) => sugerir(f, campos));
    const mot = campos.map((f, i) => motivoDe(f, props[i]));
    const n = { con: mot.filter((m) => m.clase === "con").length, opcional: mot.filter((m) => m.clase === "opcional").length,
      falta: mot.filter((m) => m.clase === "falta").length };
    const resumen = !campos.length ? "Este formulario no tiene campos rellenables."
      : `${n.con} con dato de Monitor propuesto · ${n.opcional} opcional(es) sin equivalencia (se dejan vacíos) · ${n.falta} obligatorio(s) sin equivalencia.`
        + (n.con === 0 ? " Ningún campo corresponde a datos de un expediente de Monitor: este formulario no parece un trámite de Cauce." : "");
    $("#ap-campos").innerHTML =
      (form.destino_restringido ? `<div class="msg error" id="ap-restringido"><strong>Destino de envío restringido:</strong> ${esc(form.destino_restringido)}. Puede guardar un borrador, pero no se aprobará ni se usará para operar.</div>` : "")
      + `<h3>2 · Revise qué dato va en cada campo</h3><p class="ayuda" id="ap-resumen">${esc(resumen)}</p>`
      + (campos.length ? `<table><thead><tr><th>Campo del formulario</th><th>Tipo</th><th>Obligatorio</th><th>Dato de Monitor</th><th>Por qué</th></tr></thead><tbody>` +
        campos.map((f, i) => `<tr data-motivo="${mot[i].clase}"><td><b>${esc(f.label || f.name || f.key)}</b><br><span class="ayuda">${esc(f.key)}</span></td><td>${esc(f.type)}</td>
          <td>${obligatorio(f) ? "sí" + (f.obligatorio_por ? ` <span class="ayuda">(${esc(POR[f.obligatorio_por] || f.obligatorio_por)})</span>` : "") : "no"}</td><td><select data-ap="${i}">${opciones(props[i])}</select></td><td class="ayuda">${esc(mot[i].texto)}</td></tr>`).join("") + "</tbody></table>" : "")
      + consultasHtml() + '<div id="ap-contexto"></div>';
    proponerContexto();
    $("#ap-acciones").hidden = !campos.length; $("#ap-aprobar").disabled = true; guardado = null;
    $("#ap-aprobar").title = form.destino_restringido ? "Destino de envío restringido: no se puede aprobar" : "";
  };
  $("#ap-analizar").addEventListener("click", async () => {
    const url = $("#ap-url").value.trim(), nombre = $("#ap-nombre").value.trim();
    if (!/^[a-z][a-z0-9_]{0,39}$/.test(nombre)) return msg("El nombre del perfil: minúsculas, dígitos y guion bajo (empieza por letra).", true);
    if (!url) return msg("Escriba la dirección del formulario.", true);
    msg("Analizando el formulario (se abre sin rellenar nada)…");
    $("#ap-formularios").innerHTML = ""; $("#ap-campos").innerHTML = ""; $("#ap-acciones").hidden = true;
    try {
      esquema = esquema || await api("/api/esquema-monitor");
      const r = await api("/api/analyze", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "url", url, authorized: $("#ap-autorizado").checked }) });
      analisis = r.analysis;
      if (analisis.safety && analisis.safety.blocked) return msg("La página exige intervención humana (CAPTCHA o similar): no se puede automatizar.", true);
      const conCampos = analisis.forms.map((f, i) => ({ f, i, n: f.fields.filter(RELLENABLE).length })).filter((x) => x.n);
      if (!conCampos.length) return msg("No se encontraron campos rellenables en esa página.", true);
      const primero = (conCampos.find((x) => x.f.visible !== false) || conCampos[0]).i;
      $("#ap-formularios").innerHTML = `<label for="ap-form-sel">Formulario (${conCampos.length} con campos)</label> <select id="ap-form-sel">` +
        conCampos.map(({ f, i, n }) => `<option value="${i}"${i === primero ? " selected" : ""}>«${esc(f.id || f.name || f.key)}» · ${n} campo(s)${f.submit_buttons.length ? " · envío: " + esc(f.submit_buttons.join(", ")) : ""}${f.visible === false ? " · OCULTO" : ""}${f.destino_restringido ? " · destino restringido" : ""}</option>`).join("") + "</select>"
        + (conCampos.some((x) => x.f.visible === false) ? ' <span class="ayuda">«OCULTO»: está en una pestaña o panel que la persona tiene que abrir antes de usarlo.</span>' : "");
      $("#ap-form-sel").addEventListener("change", (ev) => pintarFormulario(+ev.target.value));
      pintarFormulario(primero);
      msg(`${conCampos.length} formulario(s) con campos en ${analisis.source_label}. Elija el formulario y revise las sugerencias: ningún campo obligatorio puede quedar sin dato.`
        + (analisis.warnings || []).filter((w) => /página pública/.test(w)).map((w) => " " + w).join(""));
    } catch (e) { msg(e.message, true); }
  });
  $("#ap-guardar").addEventListener("click", async () => {
    const nombre = $("#ap-nombre").value.trim(), cf = {}, ce = {}, eq = {}, notas = [];
    for (const s of document.querySelectorAll("#ap-campos select[data-ap]")) {
      const f = campos[+s.dataset.ap];
      if (!s.value) return msg(`Elija un dato para «${f.label || f.name || f.key}» (o «@vacio» si es opcional).`, true);
      if (s.value === "@vacio" && obligatorio(f)) return msg(`«${f.label || f.name}» es obligatorio: no puede quedar vacío.`, true);
      cf[f._logico] = f.key; ce[f._logico] = s.value;
      // Un código de Monitor (p. ej. el tipo de trámite) necesita su tabla de equivalencias con las opciones de la
      // página. Se propone emparejando por texto; un código sin opción equivalente no viaja (lo completa la persona).
      const d = esquema.datos.find((x) => x.ruta === s.value);
      if (d && d.tipo === "codigo") {
        const ops = (f.options || []).filter((o) => o.value);
        const norm = (x) => String(x || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
        const valores = {};
        for (const c of d.codigos) {
          const o = ops.find((o) => norm(o.value) === norm(c) || norm(o.text || o.label) === norm(c))
            || ops.find((o) => norm(o.text || o.label).startsWith(norm(c)) || norm(c).startsWith(norm(o.value)));
          if (o) valores[c] = o.value;
        }
        if (!Object.keys(valores).length) return msg(`«${f.label || f.name}»: ninguna opción de la página corresponde a los códigos de Monitor. Elija otro dato.`, true);
        eq[f._logico] = { campo_monitor: s.value, valores };
        notas.push(`${f.label || f.name}: ${Object.entries(valores).map(([k, v]) => k + "→" + v).join(", ")}`);
      }
    }
    const perfil = { version: 1, formulario_id: "frm_" + nombre, perfil: nombre, nombre: nombre.replace(/_/g, " "),
      url: $("#ap-url").value.trim(), campos_formulario: cf, campos_expediente: ce, equivalencias: eq,
      consultas_lectura: [...document.querySelectorAll("#ap-consultas input[data-consulta]:checked")].map((x) => x.dataset.consulta),
      ...(document.querySelector("#ap-contexto input[data-contexto]:checked") ? { contexto: Object.fromEntries([...document.querySelectorAll("#ap-contexto input[data-contexto]:checked")].map((x) => [x.dataset.contexto, x.dataset.spec])) } : {}),
      _borrador: { estado: "pendiente_revision", formulario: formElegido ? formElegido.key : null,
        destino_envio: formElegido ? formElegido.action_url || null : null,
        destino_restringido: formElegido ? formElegido.destino_restringido || null : null } };
    try {
      const d = await api("/api/perfiles-formulario/importar", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ perfil, reemplazar: $("#ap-reemplazar").checked }) });
      guardado = nombre;
      const bloqueado = !!(formElegido && formElegido.destino_restringido) || d.solo_borrador;
      $("#ap-aprobar").disabled = bloqueado;
      msg(`Perfil «${nombre}» guardado como borrador (pendiente de aprobación).` + (notas.length ? ` Equivalencias propuestas: ${notas.join(" · ")}.` : "") +
        (bloqueado ? " No se puede aprobar: " + (formElegido && formElegido.destino_restringido ? "su destino de envío está restringido." : d.aviso || "el dominio no está registrado.")
          + " Si no lo necesita, elimínelo en la lista de perfiles (P)." : " Paso 4: escriba quién lo revisó y apruébelo."));
      cargarPerfilesFormulario();
    } catch (e) { msg(e.message, true); }
  });
  $("#ap-aprobar").addEventListener("click", async () => {
    if (!guardado) return;
    try {
      const r = await api(`/api/perfiles-formulario/${guardado}/aprobar`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ aprobado_por: $("#ap-revisor").value.trim(), confirmar: guardado, autorizado: $("#ap-autorizado").checked }) });
      msg(`Perfil «${guardado}» ${r.estado === "aprobado" ? "APROBADO: ya se puede usar desde Monitor" : r.estado}.`);
      $("#ap-aprobar").disabled = r.estado === "aprobado";
      cargarPerfilesFormulario();
    } catch (e) { msg(e.message, true); }
  });
}

// ---------------------------------------------------------------- E15 · verificación por consulta de solo lectura
$("#btn-verif-token").addEventListener("click", async () => {
  if (!perfilSel.archivo) return msg($("#conciliar-msg"), "Elija un perfil.", "error");
  try {
    await postJSON(`/api/perfiles-formulario/${encodeURIComponent(perfilSel.archivo)}/credencial-verificacion`, { token: $("#verif-token").value });
    $("#verif-token").value = "";
    msg($("#conciliar-msg"), "Credencial guardada en este puesto.", "ok");
  } catch (e) { msg($("#conciliar-msg"), e.message, "error"); }
});
$("#btn-conciliar").addEventListener("click", async () => {
  const f = $("#expediente-archivo").files[0], out = $("#conciliar-msg");
  if (!perfilSel.archivo || !f) return msg(out, "Elija el perfil y el expediente.", "error");
  let expediente;
  try { expediente = JSON.parse(await f.text()); } catch (_) { return msg(out, "El expediente no es JSON.", "error"); }
  const ops = ((await api("/api/operaciones")).operaciones || []).filter((o) => o.estado === "incierta" && o.perfil === (perfilSel.detalle || {}).perfil);
  if (!ops.length) return msg(out, "No hay envíos inciertos de este perfil.", "info");
  const res = [];
  for (const o of ops) {
    try { const r = await postJSON(`/api/operaciones/${o.id}/conciliar`, { perfil: perfilSel.archivo, expediente });
      const extra = (r.comprobado || []).length ? ` · coincide: ${r.comprobado.join(", ")}` : "";
      const mal = (r.discrepancias || []).length ? ` · NO coincide: ${r.discrepancias.join(", ")}` : "";
      const nd = (r.no_disponible || []).length ? ` · sin dato: ${r.no_disponible.join(", ")}` : "";
      res.push((r.cambio ? `${o.id}: confirmada (${r.folio})` : `${o.id}: sigue incierta (${r.motivo})`) + extra + mal + nd); }
    catch (e) { res.push(`${o.id}: ${e.message}`); }
  }
  msg(out, res.join(" · "), "info"); refrescarOperaciones();
});