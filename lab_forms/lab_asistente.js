// Asistente de laboratorio (E14): muestra una etapa cada vez (<section data-etapa>) con «Anterior» / «Siguiente».
// «Siguiente» y «Anterior» son type="button": NO envían nada. El envío solo existe en la última etapa.
// Solo para los formularios ficticios de lab_forms/; no carga nada externo.
window.labAsistente = function (opciones) {
  const form = document.getElementById(opciones.form);
  const etapas = () => Array.from(form.querySelectorAll("section[data-etapa]"));
  const indicador = document.getElementById("indicador");
  const errores = document.getElementById("errores");
  const btnAnt = document.getElementById("anterior");
  const btnSig = document.getElementById("siguiente");
  const btnEnv = document.getElementById("enviar");
  let actual = 0;

  const etiqueta = (el) => {
    const l = el.id ? form.querySelector(`label[for="${el.id}"]`) : null;
    return l ? l.textContent.trim() : (el.name || el.id);
  };

  function pintar() {
    const es = etapas();
    es.forEach((s, i) => { s.hidden = i !== actual; });
    indicador.textContent = `Paso ${actual + 1} de ${es.length}`;
    btnAnt.hidden = actual === 0;
    btnSig.hidden = actual === es.length - 1;
    btnEnv.hidden = actual !== es.length - 1;
    if (opciones.alMostrar) opciones.alMostrar(actual, form);
  }

  function mostrarErrores(lista) {
    errores.innerHTML = "";
    lista.forEach((t) => {
      const p = document.createElement("p");
      p.className = "error"; p.setAttribute("role", "alert"); p.textContent = t;
      errores.append(p);
    });
  }

  function validar() {
    const out = [];
    etapas()[actual].querySelectorAll("input,select,textarea").forEach((el) => {
      if (el.disabled || el.closest("[hidden]")) return;
      if (!el.checkValidity()) {
        el.setAttribute("aria-invalid", "true");
        out.push(`${etiqueta(el)}: ${el.validity.valueMissing ? "es obligatorio" : "no tiene un formato válido"}`);
      } else if (!el.dataset.errorPropio) {
        el.removeAttribute("aria-invalid");
      }
    });
    return out.concat(opciones.validar ? (opciones.validar(actual, form) || []) : []);
  }

  btnSig.addEventListener("click", async () => {
    const e = validar();
    mostrarErrores(e);
    if (e.length) return;
    if (opciones.antesDeAvanzar && (await opciones.antesDeAvanzar(actual, form)) === false) return;
    actual++;
    pintar();
  });
  btnAnt.addEventListener("click", () => {
    mostrarErrores([]);
    actual--;
    if (opciones.alVolver) opciones.alVolver(actual, form);
    pintar();
  });
  form.addEventListener("submit", (ev) => {
    const e = validar();
    mostrarErrores(e);
    if (e.length) { ev.preventDefault(); return; }
    window.labEnviar(ev, form);
  });
  pintar();
  return { pintar, mostrarErrores, etapa: () => actual, ir: (n) => { actual = n; pintar(); } };
};

// Servido por el portal de laboratorio (ruta /lab/...): el formulario pide su testigo (GET) y se envía de verdad a
// /tramite, que responde con un acuse verificable. Servido como archivo estático: el envío se queda en la página.
window.labEnPortal = location.pathname.indexOf("/lab/") === 0;
window.labPrepararPortal = function (form) {
  if (!window.labEnPortal) return;
  fetch("/api/lab/token").then((r) => r.json()).then((d) => {
    form.querySelector('input[name="cauce_token_formulario"]').value = d.token;
  }).catch(() => {});
};
window.labEnviar = function (ev, form) {
  if (window.labEnPortal) return;            // envío real al portal ficticio
  ev.preventDefault();
  document.body.dataset.enviado = "si";
  if (!document.getElementById("ok")) {
    form.insertAdjacentHTML("afterend", '<p id="ok">Solicitud enviada (laboratorio, sin servidor).</p>');
  }
};
