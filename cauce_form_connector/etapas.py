"""E14 · Formularios complejos: recorrido por etapas y veredicto «puede continuar / necesita persona».

No es un motor nuevo. Reutiliza lo que ya existe:
- `engine.fill_form` rellena y verifica los campos VISIBLES de cada etapa (misma escritura carácter por carácter, misma
  comprobación de foco, mismas reglas para campos aparecidos durante el relleno);
- `analizador_formularios.CONTROLES_JS` clasifica los botones (siguiente, atrás, envío…) sin pulsarlos;
- `signature.structure_signature_v2` da la firma de cada etapa;
- `envio.enviar_protegido` sigue siendo la ÚNICA función que envía, con el registro de operaciones de siempre.

Lo que añade:
- un VEREDICTO pequeño y explícito por etapa: `PUEDE_CONTINUAR` o `NECESITA_PERSONA` con un `motivo` codificado;
- `rellenar_por_etapas`: rellena una etapa, la evalúa y, solo si puede continuar, pulsa «Siguiente» (que NO es un
  envío: debe ser un botón que no envíe el formulario y no puede provocar una escritura al servidor). Nunca pulsa el
  botón de envío: al llegar a la última etapa se detiene, igual que `fill_form`.

Reglas: ante la duda, NECESITA_PERSONA. Entre dos campos que casan igual con un dato no se elige. No se reintenta ni
se reenvía nada. Un CAPTCHA o una marca de uso humano detiene el recorrido en la etapa en que aparezca. El veredicto y
la auditoría no llevan valores de los campos: solo claves técnicas, códigos y textos de la propia página (saneados).
"""
from __future__ import annotations

from typing import Any, Optional

from .audit import AuditLog, redact
from .matcher import AMBIGUO_TXT
from .models import SKIP_TYPES, FieldDescriptor, FieldResult, FillReport
from .signature import structure_signature_v2
from .validator import compare, read_state

FORMATO = "cauce.etapas.v1"
PUEDE_CONTINUAR, NECESITA_PERSONA = "PUEDE_CONTINUAR", "NECESITA_PERSONA"

# Motivos de NECESITA_PERSONA (código -> explicación para la persona)
MOTIVOS = {
    "CAMPO_AMBIGUO": "Dos o más campos casan igual de bien con el mismo dato: no se elige.",
    "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO": "Apareció un campo obligatorio que nadie revisó y para el que no hay un dato seguro.",
    "CAMPO_OBLIGATORIO_SIN_DATO": "Un campo obligatorio no tiene dato en el expediente.",
    "CAMPO_NUEVO_SIN_CORRESPONDENCIA": "Apareció un campo que nadie revisó y sin correspondencia segura.",
    "ESTRUCTURA_CAMBIO": "La etapa no tiene los campos que se aprobaron.",
    "ERROR_DE_VALIDACION": "La página muestra un error de validación.",
    "SESION_CADUCADA": "La sesión del portal caducó.",
    "VALORES_PERDIDOS_AL_VOLVER": "Valores ya escritos se perdieron o cambiaron (al volver atrás o al avanzar).",
    "LISTA_DEPENDIENTE_SIN_OPCION": "Una lista que depende de otro campo no ofrece la opción del dato (o no terminó de cargar).",
    "CAPTCHA_O_CONTROL_DE_SEGURIDAD": "La página exige una verificación humana: no se automatiza.",
    "RESULTADO_INCIERTO": "No se sabe qué ocurrió: no se repite nada.",
    "RELLENO_CON_DIFERENCIAS": "Algún campo no quedó como se esperaba.",
    "ETAPA_NO_AVANZA": "Se pulsó «Siguiente» y la página no cambió.",
    "SIGUIENTE_PODRIA_ENVIAR": "El botón para continuar podría enviar el formulario: no se pulsa.",
    "SIN_BOTON_DE_ENVIO": "No se encontró cómo continuar ni cómo enviar.",
    "DEMASIADAS_ETAPAS": "El recorrido superó el número máximo de etapas.",
    "FORMULARIO_POR_ETAPAS": "El formulario tiene varias etapas: la modalidad automática no las recorre.",
    "ERROR_TRAS_ENVIAR": "El portal respondió con un error después de enviar.",
    "ENVIO_NO_REALIZADO": "No salió ningún envío.",
    "ERROR_INESPERADO": "No se pudo leer la página.",
    "VENTANA_EMERGENTE": "Una ventana emergente tapa el formulario y no es solo informativa (pide datos, consentimiento o un inicio de sesión): la decide una persona.",
    "VENTANA_NO_SE_CIERRA": "Una ventana informativa tapa el formulario y no se cerró.",
    "ELEGIR_EN_LA_PAGINA": "La etapa no tiene campos que rellenar y no deja continuar: falta una elección en la página (p. ej. día u hora).",
    "CONTEXTO_CAMBIADO": "Las condiciones de la reservación (fecha, hora, personas…) cambiaron o dejaron de verse: no se continúa.",
}


def _contexto(session: Any) -> Optional[dict]:
    """E16: relectura de las condiciones de la reservación preparada. None si siguen igual (o no hay que comprobarlas)."""
    ctx = getattr(session, "contexto_reserva", None)
    if not ctx:
        return None
    from .contexto_reserva import comprobar
    motivo = comprobar(session.page, ctx)
    return _persona("CONTEXTO_CAMBIADO", motivo) if motivo else None

# E15 · Ventanas emergentes que tapan el formulario (solo LECTURA). Devuelve la ventana visible encima, su clase:
#  - «acceso»: pide contraseña o iniciar sesión, o hay un CAPTCHA → se detiene (no se resuelve ni se rodea);
#  - «consentimiento»: cookies, términos, privacidad → decide una persona (Cauce no acepta nada en su nombre);
#  - «informativa»: solo texto y un botón de cerrar/continuar, sin campos → se cierra con un clic;
#  - «desconocida»: lo demás → decide una persona.
# Para cerrar una informativa marca el botón con `data-cauce-cerrar` (la única marca que Cauce pone en la página).
VENTANA_JS = r"""() => {
  const vis = (e) => { if (!e) return false; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 40 && r.height > 30 && cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity !== 0; };
  const norm = (t) => (t || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();
  const visto = (e) => { if (!e) return false; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const cands = [...document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true], .modal.show, .modal.in, .modal[style*="display: block"], .swal2-popup, .ui-dialog')]
    .filter(vis);
  // genérico: algo fijo que tapa el centro de la pantalla
  const centro = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  if (!cands.length && centro) {
    for (let n = centro; n && n !== document.body; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if ((cs.position === 'fixed' || cs.position === 'sticky') && +(cs.zIndex || 0) >= 100 && vis(n)
          && n.getBoundingClientRect().width < innerWidth * 0.98) { cands.push(n); break; }
    }
  }
  if (!cands.length) return null;
  const v = cands[cands.length - 1];
  document.querySelectorAll('[data-cauce-cerrar]').forEach((e) => e.removeAttribute('data-cauce-cerrar'));
  const texto = norm(v.innerText).slice(0, 2000);
  const campos = [...v.querySelectorAll('input:not([type=hidden]), select, textarea')].filter(visto);
  const botones = [...v.querySelectorAll('button, [role=button], a.btn, input[type=button], input[type=submit], .close, .btn-close')].filter(visto);
  const titulo = norm((v.querySelector('h1,h2,h3,h4,h5,.modal-title') || {}).innerText || '').slice(0, 80);
  if (v.querySelector('input[type=password]') || v.querySelector('iframe[src*=captcha], .g-recaptcha, .h-captcha, .cf-turnstile, altcha-widget')
      || (campos.length && /(iniciar sesion|inicia sesion|log ?in|sign ?in|contrasena|password|captcha)/.test(texto)))
    return {tipo: 'acceso', titulo, detalle: 'pide iniciar sesión o una verificación'};
  if (/(cookie|consentimiento|consent|acepto los|i agree|terminos y condiciones|terms (and|&) conditions|politica de privacidad|privacy policy)/.test(texto))
    return {tipo: 'consentimiento', titulo, detalle: 'pide aceptar cookies, términos o privacidad'};
  if (campos.length) return {tipo: 'desconocida', titulo, detalle: 'la ventana tiene campos'};
  const CERRAR = /^(x|×|✕|cerrar|close|continuar|continue|entendido|de acuerdo|ok|vale|got it|dismiss|omitir|skip)$/;
  const rank = (b) => { const t = norm(b.innerText || b.value || b.getAttribute('aria-label') || b.title || '');
    if (b.matches('[data-bs-dismiss], [data-dismiss], .btn-close, .close') || /^(x|×|✕|cerrar|close)$/.test(t) || /cerrar|close/.test(norm(b.getAttribute('aria-label') || ''))) return 2;
    return CERRAR.test(t) ? 1 : 0; };
  const b = botones.map((x) => [rank(x), x]).filter(([r]) => r > 0).sort((a, c) => c[0] - a[0])[0];
  if (!b) return {tipo: 'desconocida', titulo, detalle: 'sin botón para cerrar'};
  b[1].setAttribute('data-cauce-cerrar', '1');
  return {tipo: 'informativa', titulo, boton: norm(b[1].innerText || b[1].getAttribute('aria-label') || '×').slice(0, 40)};
}"""


def ventana_emergente(session: Any) -> Optional[dict]:
    try:
        return session.page.evaluate(VENTANA_JS)
    except Exception:  # noqa: BLE001
        return None


def despejar_ventanas(session: Any, audit: Optional[AuditLog] = None, maximo: int = 3) -> tuple[Optional[dict], list[str]]:
    """Cierra hasta `maximo` ventanas INFORMATIVAS que tapen el formulario. Devuelve (veredicto o None, cerradas).
    Ante una de acceso, consentimiento o desconocida NO toca nada: NECESITA_PERSONA."""
    cerradas: list[str] = []
    for _ in range(maximo):
        v = ventana_emergente(session)
        if not v:
            return None, cerradas
        if v.get("tipo") == "acceso":
            return _persona("CAPTCHA_O_CONTROL_DE_SEGURIDAD", f"ventana «{v.get('titulo') or ''}»: {v.get('detalle')}"), cerradas
        if v.get("tipo") != "informativa":
            return _persona("VENTANA_EMERGENTE", f"«{v.get('titulo') or ''}»: {v.get('detalle')}"), cerradas
        try:
            session.page.locator("[data-cauce-cerrar]").first.click(timeout=3000)
        except Exception:  # noqa: BLE001
            return _persona("VENTANA_NO_SE_CIERRA", v.get("titulo") or ""), cerradas
        cerradas.append(v.get("titulo") or v.get("boton") or "ventana")
        if audit:
            audit.log("ventana_informativa_cerrada", codigo=(v.get("boton") or "")[:40])
        session.page.wait_for_timeout(500)              # animación de cierre
        session.settle()
    return (_persona("VENTANA_NO_SE_CIERRA") if ventana_emergente(session) else None), cerradas
# Motivos de PUEDE_CONTINUAR
ETAPA_COMPLETA, LISTO_PARA_ENVIAR, ENVIO_CONFIRMADO, ANALISIS_SIN_BLOQUEOS = (
    "ETAPA_COMPLETA", "LISTO_PARA_ENVIAR", "ENVIO_CONFIRMADO", "ANALISIS_SIN_BLOQUEOS")

MAX_ETAPAS = 12
ESPERA_LISTAS_MS = 6000
_BIEN = ("ok", "ok_normalizado")
_LISTAS = ("select", "select-multiple", "custom-select")

# Mismo conjunto de elementos, en el mismo orden, que recorre CONTROLES_JS (su `indice` apunta aquí).
CONTROLES_SELECTOR = ("button, input[type=button], input[type=submit], input[type=reset], input[type=image], "
                      "[role=button], a.btn, a.button")

# Solo LECTURA: errores visibles y sesión caducada.
ESTADO_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const norm = (t) => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  const errores = [];
  document.querySelectorAll('[role=alert], .error, .invalid-feedback, .field-error, .alert-danger, [aria-live=assertive]').forEach((e) => {
    const t = clean(e.innerText).slice(0, 160);
    if (t && vis(e) && !errores.includes(t) && errores.length < 10) errores.push(t);
  });
  // Sesión caducada: lo dice un aviso visible o un título; o lo dice el texto de una página que ya no tiene campos
  // (la redirección al inicio). Una frase suelta en una página con formulario (una nota, una ayuda) no cuenta.
  const CAD = /(sesion|session)[^.]{0,40}(caducad|expirad|ha finalizado|timed out|expired)|tiempo de (la )?sesion agotado/;
  const titulos = [document.title, ...[...document.querySelectorAll('h1, h2, h3')].filter(vis).map((e) => e.innerText)].join(' . ');
  const hayCampos = [...document.querySelectorAll('input:not([type=hidden]), select, textarea')].some(vis);
  const meta = document.querySelector('meta[name="cauce-sesion-caducada"]');
  const caducada = !!(meta && meta.getAttribute('content') === '1') || CAD.test(norm(errores.join(' . ')))
    || CAD.test(norm(titulos)) || (!hayCampos && CAD.test(norm(document.body ? document.body.innerText.slice(0, 20000) : '')));
  return {errores, caducada, ruta: location.pathname,
          invalidos: [...document.querySelectorAll('[aria-invalid=true]')].filter(vis).length,
          password: [...document.querySelectorAll('input[type=password]')].filter(vis).length};
}"""


def veredicto(valor: str, motivo: str, detalle: str = "", campos: Any = (), etapa: Optional[int] = None) -> dict:
    """Resultado pequeño y explícito. `campos` son claves técnicas, nunca valores."""
    return {"veredicto": valor, "motivo": motivo, "detalle": redact(detalle or MOTIVOS.get(motivo, ""))[:300],
            "campos": sorted({str(c) for c in campos})[:40], "etapa": etapa}


def _persona(motivo: str, detalle: str = "", campos: Any = ()) -> dict:
    return veredicto(NECESITA_PERSONA, motivo, detalle, campos)


def puede_continuar(v: Optional[dict]) -> bool:
    return bool(v) and v.get("veredicto") == PUEDE_CONTINUAR


def publico(informe: dict) -> dict:
    """Copia del informe de etapas para quien no debe ver textos de la página (que podrían repetir un valor): el
    `detalle` de cada veredicto se sustituye por la explicación fija de su motivo."""
    def limpio(v: Optional[dict]) -> Optional[dict]:
        return dict(v, detalle=MOTIVOS.get(v.get("motivo"), "")) if v else v
    out = dict(informe, veredicto=limpio(informe.get("veredicto")))
    out["etapas"] = [dict(e, veredicto=limpio(e.get("veredicto"))) for e in informe.get("etapas", [])]
    return out


# --------------------------------------------------------------------------------------------- lectura de la página
def leer_estado(session: Any) -> dict:
    """Estado de la etapa visible, sin tocar nada: paso, controles, errores, sesión caducada, listas cargando."""
    from .analizador_formularios import CONTROLES_JS
    from .page_inspector import CARGANDO_JS
    try:
        e = session.page.evaluate(ESTADO_JS) or {}
        e["cargando"] = int(session.page.evaluate(CARGANDO_JS))
        c = session.page.evaluate(CONTROLES_JS) or {}
    except Exception:  # noqa: BLE001  navegación en marcha o página cerrada
        return {"legible": False, "errores": [], "controles": [], "caducada": False, "cargando": 0, "paso": None,
                "total": None, "ruta": ""}
    et = c.get("etapas") or {}
    return dict(e, legible=True, controles=c.get("controles") or [], paso=et.get("paso"), total=et.get("total"))


def _control(estado: dict, tipo: str) -> Optional[dict]:
    return next((c for c in estado.get("controles", []) if c.get("tipo") == tipo and c.get("visible")
                 and not c.get("deshabilitado")), None)


def _visibles(analysis: Any, form_key: Optional[str]) -> list[FieldDescriptor]:
    return [f for fm in analysis.forms if form_key is None or fm.key == form_key
            for f in fm.fields if f.visible and f.type not in SKIP_TYPES]


def _huella(estado: dict, visibles: list[FieldDescriptor]) -> tuple:
    return (estado.get("ruta"), estado.get("paso"), tuple(sorted(f.key for f in visibles)))


def _vacio(session: Any, f: FieldDescriptor) -> bool:
    try:
        st = read_state(session.page, f)
    except Exception:  # noqa: BLE001
        return True
    return st.get("value") in ("", None) or (f.type == "checkbox" and st.get("value") == "false")


def _invalidos(session: Any, campos: list[FieldDescriptor]) -> list[str]:
    """E15 · Validación dinámica: claves de los campos que la página marcó como no válidos tras intentar continuar
    (aria-invalid, :invalid, .is-invalid / .error). Se anotan como obligatorios («validacion»)."""
    sels = [f.selector for f in campos]
    try:
        marcas = session.page.evaluate("""(sels) => sels.map((s) => { let e = null; try { e = document.querySelector(s); } catch (_) {}
          if (!e) return false;
          return e.getAttribute('aria-invalid') === 'true' || e.matches(':invalid') || /(^|\\s)(is-invalid|invalid|error|has-error)(\\s|$)/.test(e.className || '')
            || /(^|\\s)(is-invalid|has-error|error)(\\s|$)/.test((e.parentElement && e.parentElement.className) || ''); })""", sels)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for f, m in zip(campos, marcas):
        if m:
            if not f.required and not f.obligatorio_por:
                f.obligatorio_por = "validacion"
            out.append(f.key)
    return out


def _pulsar(session: Any, control: dict) -> bool:
    """Un clic en un control de navegación («Siguiente» / «Anterior»). Devuelve True si, pese a todo, se observó un
    envío (evento `submit` o escritura al servidor): entonces el llamador se detiene y no hace nada más."""
    session.observe_submits()
    eventos, escrituras = len(session.submit_events), len(session.escrituras_vistas)
    session.page.locator(CONTROLES_SELECTOR).nth(int(control["indice"])).click(timeout=5000)
    session.settle()
    session.esperar_cargas()
    return len(session.submit_events) > eventos or len(session.escrituras_vistas) > escrituras


# --------------------------------------------------------------------------------------------- evaluación de una etapa
def _previo(session: Any, estado: dict, analysis: Any) -> Optional[dict]:
    """Motivos para no escribir NADA en esta etapa."""
    if analysis.safety.blocked:
        return _persona("CAPTCHA_O_CONTROL_DE_SEGURIDAD", "; ".join(analysis.safety.reasons))
    if not estado.get("legible"):
        return _persona("ERROR_INESPERADO")
    if estado.get("caducada"):
        return _persona("SESION_CADUCADA", (estado.get("errores") or [""])[0])
    return None


def evaluar_etapa(session: Any, rep: FillReport, hechos: dict[str, FieldResult], mapa: dict, revisados: set,
                  row: dict, form_key: Optional[str] = None, tolerados: Any = ()) -> dict:
    """Veredicto de la etapa visible tras un `fill_form`. `revisados`: claves que una persona revisó (la
    correspondencia inicial); `tolerados`: errores que ya estaban en pantalla y que este relleno intentó corregir."""
    if rep.blocked:
        return _persona("CAPTCHA_O_CONTROL_DE_SEGURIDAD", "; ".join(rep.blocked_reasons))
    estado = leer_estado(session)
    analysis = session.inspect()
    previo = _previo(session, estado, analysis)
    if previo:
        return previo
    tipos = {f.key: f.type for f in analysis.all_fields}
    hechos_ahora = [r for r in rep.results if r.status != "omitido"]    # incluye los que fallaron al escribir
    invalidos = [r for r in hechos_ahora if r.status == "invalido"]
    if invalidos:
        return _persona("ERROR_DE_VALIDACION", invalidos[0].page_error or "la página marca el campo como no válido",
                        [r.field_key for r in invalidos])
    mal = [r for r in hechos_ahora if r.status not in _BIEN]
    listas_mal = [r for r in mal if (tipos.get(r.field_key) or r.type) in _LISTAS]
    if listas_mal:
        return _persona("LISTA_DEPENDIENTE_SIN_OPCION", "", [r.field_key for r in listas_mal])
    if mal or any(not c["match"] for c in rep.confirmations):
        return _persona("RELLENO_CON_DIFERENCIAS", "", [r.field_key for r in mal])

    ambiguos, sin_dato_nuevo, sin_dato, nuevos, listas, sin_rellenar = [], [], [], [], [], []
    for f in _visibles(analysis, form_key):
        r = hechos.get(f.key)
        if r is not None and r.status in _BIEN:
            continue
        tardio = f.key not in revisados
        col = mapa.get(f.key)
        dato = bool(col) and str(row.get(col, "")) != ""
        if r is not None and AMBIGUO_TXT in (r.detail or ""):
            ambiguos.append(f.key)
        elif not f.fillable:
            if dato and f.type in _LISTAS and not f.readonly:
                listas.append(f.key)                 # lista desactivada (depende de otro campo) con un dato esperando
        elif f.required and _vacio(session, f):
            (sin_dato_nuevo if tardio else sin_dato).append(f.key)
        elif tardio and f.key not in mapa:
            nuevos.append(f.key)
        elif dato and r is None:
            sin_rellenar.append(f.key)
    for motivo, claves in (("CAMPO_AMBIGUO", ambiguos), ("LISTA_DEPENDIENTE_SIN_OPCION", listas),
                           ("CAMPO_OBLIGATORIO_NUEVO_SIN_DATO", sin_dato_nuevo), ("CAMPO_OBLIGATORIO_SIN_DATO", sin_dato),
                           ("CAMPO_NUEVO_SIN_CORRESPONDENCIA", nuevos), ("RELLENO_CON_DIFERENCIAS", sin_rellenar)):
        if claves:
            return _persona(motivo, "", claves)
    if estado.get("cargando"):
        return _persona("LISTA_DEPENDIENTE_SIN_OPCION", "una lista sigue cargando")
    errores = [e for e in estado.get("errores", []) if e not in set(tolerados)]
    if errores:
        return _persona("ERROR_DE_VALIDACION", errores[0])
    return veredicto(PUEDE_CONTINUAR, ETAPA_COMPLETA, "La etapa quedó rellenada y verificada.")


def _esperar_listas(session: Any, mapa: dict, row: dict, hechos: dict, form_key: Optional[str], espera_ms: int) -> bool:
    """Listas dependientes SIN indicador de carga: si un desplegable visible tiene un dato esperando y está desactivado
    (o falló porque aún no tenía la opción), se espera a que cambie. True = cambió: merece otra pasada de relleno."""
    def pendientes() -> dict[str, tuple]:
        out = {}
        for f in _visibles(session.inspect(), form_key):
            col = mapa.get(f.key)
            if f.type not in _LISTAS or not col or str(row.get(col, "")) == "":
                continue
            r = hechos.get(f.key)
            if (r is None and not f.fillable) or (r is not None and r.status == "error"):
                out[f.key] = (f.fillable, tuple(o.value for o in f.options))
        return out

    antes = pendientes()
    if not antes:
        return False
    for _ in range(max(1, espera_ms // 250)):
        session.page.wait_for_timeout(250)
        ahora = pendientes()
        cambiadas = [k for k, v in antes.items() if ahora.get(k) != v]
        if cambiadas:
            session.settle()
            for k in cambiadas:                      # se vuelve a intentar UNA vez con las opciones ya cargadas
                if k in hechos and hechos[k].status == "error":
                    del hechos[k]
            return True
    return False


def _perdidos(session: Any, aplicado: dict[str, str], solo_visibles: bool) -> tuple[list[str], list[str]]:
    """Compara lo que se escribió con lo que la página conserva. Devuelve (claves con otro valor, claves que ya no
    están). Con `solo_visibles=False` lee también los campos ocultos que sigan en el documento."""
    campos = {f.key: f for f in session.inspect().all_fields}
    cambiados, ausentes = [], []
    for clave, esperado in aplicado.items():
        f = campos.get(clave)
        if f is None or (solo_visibles and not f.visible):
            ausentes.append(clave)
            continue
        try:
            actual = read_state(session.page, f)["value"]
        except Exception:  # noqa: BLE001  control que no se puede leer oculto: no se afirma nada
            continue
        if not compare(f, esperado, actual)[0].startswith("ok"):
            cambiados.append(clave)
    return cambiados, ausentes


# --------------------------------------------------------------------------------------------- recorrido
def rellenar_por_etapas(session: Any, mapping: dict[str, Optional[str]], row: dict[str, str], *,
                        delay_ms: Optional[int] = None, audit: Optional[AuditLog] = None,
                        form_key: Optional[str] = None, etapas_aprobadas: Optional[list] = None,
                        comprobar_vuelta: bool = False, max_etapas: int = MAX_ETAPAS,
                        espera_listas_ms: int = ESPERA_LISTAS_MS) -> tuple[FillReport, dict]:
    """Rellena un formulario etapa a etapa. NO envía: se detiene en la última etapa (botón de envío visible) o en
    cuanto una etapa necesita a una persona. Devuelve (informe de relleno acumulado, informe de etapas).

    - `mapping` {clave: columna}: lo que revisó una persona. Puede traer claves de etapas posteriores.
    - `etapas_aprobadas` (opcional): la `ruta` de un recorrido anterior aprobado ([{"firma", ...}, ...]). Si una etapa
      no coincide con la aprobada, no se escribe nada en ella: ESTRUCTURA_CAMBIO.
    - `comprobar_vuelta`: tras avanzar, pulsa «Anterior», comprueba que la etapa conserva lo escrito y vuelve.
    """
    from .engine import fill_form

    audit = audit or AuditLog(None)
    revisados = set(mapping)
    hechos: dict[str, FieldResult] = {}
    aplicado: dict[str, str] = {}                  # clave -> valor escrito (solo en memoria, para comparar)
    confirmaciones: dict[str, dict] = {}
    total = FillReport(ok=False, stopped_before_submit=True)
    informe: dict[str, Any] = {"formato": FORMATO, "etapas": [], "ruta": [], "lista_para_envio": False}
    session.veredicto_etapas = None
    session.relleno_ok = False
    final: Optional[dict] = None
    n_etapa, entrada, tolerados = 0, True, []
    ultimo_escrito: list[str] = []                 # claves escritas en la etapa de la que se viene

    for _pasada in range(max_etapas * 3):
        # E15: una ventana informativa que tapa el formulario se cierra; las demás detienen el recorrido
        v_ventana, cerradas = despejar_ventanas(session, audit)
        estado = leer_estado(session)
        analysis = session.inspect()
        visibles = _visibles(analysis, form_key)
        if entrada:
            n_etapa += 1
            if n_etapa > max_etapas:
                final = _persona("DEMASIADAS_ETAPAS")
                break
        info: dict[str, Any] = {"etapa": n_etapa, "paso": estado.get("paso"), "total": estado.get("total"),
                                "entrada": entrada, "firma": structure_signature_v2(visibles),
                                "campos": sorted(f.key for f in visibles), "rellenados": 0}
        informe["etapas"].append(info)
        if cerradas:
            info["ventanas_cerradas"] = cerradas
        v = v_ventana or _previo(session, estado, analysis)
        if v is None and entrada:
            informe["ruta"].append({"etapa": n_etapa, "firma": info["firma"], "campos": info["campos"]})
            if etapas_aprobadas is not None:
                esperada = etapas_aprobadas[n_etapa - 1] if n_etapa <= len(etapas_aprobadas) else None
                if esperada is None or esperada.get("firma") != info["firma"]:
                    antes_ = set((esperada or {}).get("campos") or [])
                    v = _persona("ESTRUCTURA_CAMBIO", "la etapa no coincide con la aprobada" if esperada else
                                 "etapa no prevista en el recorrido aprobado", antes_ ^ set(info["campos"]))
        if v is None:
            rep = fill_form(session, mapping, row, delay_ms=delay_ms, audit=audit, form_key=form_key,
                            omitir=set(hechos))
            session.submit_armed = False           # a mitad del recorrido no hay nada que enviar
            escritos = []
            for r in rep.results:
                hechos[r.field_key] = r
                if r.method != "omitido" and r.status in _BIEN:
                    aplicado[r.field_key] = r.expected
                    escritos.append(r.field_key)
            for c in rep.confirmations:
                confirmaciones[c["confirmacion"]] = c
            total.submit_buttons = rep.submit_buttons
            total.blocked, total.blocked_reasons = rep.blocked, rep.blocked_reasons
            info["rellenados"] = len(escritos)
            if entrada:
                ultimo_escrito = []
            ultimo_escrito += escritos
            if not rep.blocked and _esperar_listas(session, mapping, row, hechos, form_key, espera_listas_ms):
                info["veredicto"] = veredicto(PUEDE_CONTINUAR, ETAPA_COMPLETA, "Una lista dependiente terminó de "
                                              "cargar: se rellena en otra pasada.", etapa=n_etapa)
                entrada = False
                continue
            v = evaluar_etapa(session, rep, hechos, mapping, revisados, row, form_key,
                              tolerados if escritos else ())
        if puede_continuar(v):
            v = _contexto(session) or v             # E16: misma fecha, hora y personas en cada etapa
        v["etapa"] = n_etapa
        info["veredicto"] = v
        audit.log("etapa_evaluada", count=n_etapa, estado=v["veredicto"], codigo=v["motivo"])
        if not puede_continuar(v):
            final = v
            break

        estado = leer_estado(session)
        siguiente, envio = _control(estado, "siguiente"), _control(estado, "envio")
        if siguiente is None:
            final = veredicto(PUEDE_CONTINUAR, LISTO_PARA_ENVIAR, "Última etapa rellenada y verificada. El envío sigue "
                              "la modalidad activa y el registro de operaciones.", etapa=n_etapa) if envio else \
                _persona("SIN_BOTON_DE_ENVIO")
            break
        if siguiente.get("envia"):
            final = _persona("SIGUIENTE_PODRIA_ENVIAR")
            break
        v_ventana, cerradas2 = despejar_ventanas(session, audit)      # E15: nada debe tapar «Siguiente»
        if cerradas2:
            info.setdefault("ventanas_cerradas", []).extend(cerradas2)
        if v_ventana:
            final = dict(v_ventana, etapa=n_etapa)
            break
        if cerradas2:
            estado = leer_estado(session)
            siguiente = _control(estado, "siguiente") or siguiente
        visibles_antes = _visibles(session.inspect(), form_key)
        antes = _huella(estado, visibles_antes)
        try:
            envio_visto = _pulsar(session, siguiente)
        except Exception as exc:  # noqa: BLE001
            final = _persona("ERROR_INESPERADO", f"no se pudo pulsar «Siguiente»: {type(exc).__name__}")
            break
        if envio_visto:
            final = _persona("RESULTADO_INCIERTO", "al pulsar «Siguiente» la página envió datos al servidor: no se "
                             "continúa ni se repite")
            break
        # E15: etapas dinámicas (animaciones, contenido por JavaScript): se espera hasta ~5 s a que la etapa cambie
        estado2, despues = leer_estado(session), None
        for _espera in range(10):
            despues = _huella(estado2, _visibles(session.inspect(), form_key))
            if despues != antes or estado2.get("errores") or estado2.get("caducada"):
                break
            session.page.wait_for_timeout(500)
            estado2 = leer_estado(session)
        if despues == antes:                       # la misma etapa: o lo explica la página, o no se sabe por qué
            invalidos = _invalidos(session, visibles_antes)
            if estado2.get("caducada"):
                final = _persona("SESION_CADUCADA", (estado2.get("errores") or [""])[0])
            elif estado2.get("errores") or invalidos:
                # validación dinámica: los campos que la página marca como inválidos (y vacíos) son obligatorios
                final = _persona("ERROR_DE_VALIDACION", (estado2.get("errores") or ["campos marcados como no válidos"])[0],
                                 invalidos)
            elif not [f for f in visibles_antes if f.fillable]:
                final = _persona("ELEGIR_EN_LA_PAGINA")
            else:
                final = _persona("ETAPA_NO_AVANZA")
            break
        # Lo que impida escribir en la etapa nueva (CAPTCHA, sesión caducada) lo decide la siguiente vuelta, ANTES de
        # rellenar nada, y queda anotado en esa etapa.
        # ¿Etapa nueva, o la misma con campos nuevos? Cambió la ruta o el «Paso N»; si no, no queda ningún campo de antes.
        entrada = despues[:2] != antes[:2] or not (set(antes[2]) & set(despues[2]))
        tolerados = list(estado2.get("errores") or []) if not entrada else []
        if entrada and comprobar_vuelta and ultimo_escrito:
            vv = _comprobar_vuelta(session, estado2, {k: aplicado[k] for k in ultimo_escrito if k in aplicado},
                                   despues, form_key)
            info["vuelta_atras"] = vv["motivo"] if not puede_continuar(vv) else "conserva"
            if not puede_continuar(vv):
                final = vv
                break
    else:
        final = _persona("DEMASIADAS_ETAPAS")

    if puede_continuar(final):                     # los valores de etapas anteriores que sigan en el documento
        cambiados, _aus = _perdidos(session, aplicado, solo_visibles=False)
        if cambiados:
            final = _persona("VALORES_PERDIDOS_AL_VOLVER", "un valor ya escrito cambió o se borró al avanzar", cambiados)
        else:
            final = _contexto(session) or final
    final["etapa"] = final.get("etapa") or n_etapa
    informe["veredicto"] = final
    informe["lista_para_envio"] = puede_continuar(final) and final["motivo"] == LISTO_PARA_ENVIAR
    total.results = list(hechos.values())
    total.confirmations = list(confirmaciones.values())
    total.ok = informe["lista_para_envio"]
    session.observe_submits()
    session.submit_armed = True                    # un envío directo de la persona sigue quedando registrado
    session.relleno_ok = total.ok                  # ENVIAR (y la automática) solo con la última etapa verificada
    session.veredicto_etapas = final
    audit.log("etapas_fin", ok=total.ok, count=n_etapa, estado=final["veredicto"], codigo=final["motivo"],
              stopped_before_submit=True)
    return total, informe


def _comprobar_vuelta(session: Any, estado: dict, escrito: dict[str, str], huella_actual: tuple,
                      form_key: Optional[str]) -> dict:
    """«Anterior» → ¿la etapa conserva lo escrito? → «Siguiente» otra vez. Sin escribir nada."""
    atras = _control(estado, "atras")
    if atras is None or atras.get("envia"):
        return veredicto(PUEDE_CONTINUAR, ETAPA_COMPLETA, "sin botón «Anterior»: no se comprobó la vuelta atrás")
    try:
        if _pulsar(session, atras):
            return _persona("RESULTADO_INCIERTO", "al pulsar «Anterior» la página envió datos al servidor")
        cambiados, ausentes = _perdidos(session, escrito, solo_visibles=True)
        if cambiados or ausentes:
            return _persona("VALORES_PERDIDOS_AL_VOLVER", "al volver a la etapa anterior, la página no conserva lo "
                            "escrito", cambiados + ausentes)
        siguiente = _control(leer_estado(session), "siguiente")
        if siguiente is None or siguiente.get("envia") or _pulsar(session, siguiente):
            return _persona("RESULTADO_INCIERTO", "tras volver atrás no se pudo regresar a la etapa con seguridad")
    except Exception as exc:  # noqa: BLE001
        return _persona("ERROR_INESPERADO", f"comprobación de vuelta atrás: {type(exc).__name__}")
    estado2 = leer_estado(session)
    if _huella(estado2, _visibles(session.inspect(), form_key)) != huella_actual:
        return _persona("ETAPA_NO_AVANZA", "tras volver atrás, «Siguiente» no llevó a la misma etapa")
    return veredicto(PUEDE_CONTINUAR, ETAPA_COMPLETA, "la etapa anterior conserva lo escrito")


# --------------------------------------------------------------------------------------------- envío y análisis
def veredicto_de_envio(operacion: dict) -> dict:
    """Veredicto tras `enviar_protegido`, a partir de la operación cerrada (estado y motivo). Nunca propone reenviar."""
    estado, motivo = operacion.get("estado"), str(operacion.get("motivo") or "")
    if estado == "confirmada":
        return veredicto(PUEDE_CONTINUAR, ENVIO_CONFIRMADO, "El portal confirmó la recepción con un acuse verificado.")
    if estado == "rechazada":
        if "caducad" in motivo or "token_desconocido" in motivo:
            return _persona("SESION_CADUCADA", "el portal rechazó el envío: la sesión del formulario había caducado")
        if "validacion" in motivo:
            return _persona("ERROR_DE_VALIDACION", "el portal rechazó los datos tras enviar; no se reintenta")
        return _persona("ERROR_TRAS_ENVIAR", "el portal respondió que no lo recibió; no se reintenta")
    if estado == "no_enviada":
        return _persona("ENVIO_NO_REALIZADO", "no salió ningún envío (por ejemplo, la página lo bloqueó al validar)")
    return _persona("RESULTADO_INCIERTO", "no se sabe si el portal lo recibió: no se reenvía; debe revisarse")


def evaluar_analisis(inf: dict) -> tuple[dict, dict]:
    """Para el informe de solo lectura del analizador: qué complejidad se VE sin tocar la página y si la preparación
    automática de la etapa visible puede continuar. Devuelve (complejidad, veredicto)."""
    campos = inf.get("campos") or []
    pagina = inf.get("pagina") or {}
    etapas = inf.get("etapas") or {}
    ambiguos = sorted(c["clave"] for c in campos if c.get("ambiguo_con"))
    comp = {
        "varias_etapas": bool(etapas.get("varias_etapas")),
        "campos_condicionales": sorted(c["clave"] for c in campos if (c.get("dinamico") or {}).get("oculto_condicional")),
        "obligatorios_ocultos": sorted(c["clave"] for c in campos if c.get("obligatorio") and not c.get("visible")
                                       and c.get("tipo") != "hidden"),
        "listas_dependientes": sorted(c["clave"] for c in campos if c.get("tipo") in ("select", "select-multiple")
                                      and c.get("visible") and not any(o.get("valor") for o in c.get("opciones") or [])),
        "campos_ambiguos": ambiguos,
        "caducidad_de_sesion": bool(pagina.get("aviso_caducidad") or pagina.get("meta_refresh")),
        "sesion_caducada": bool(pagina.get("sesion_caducada")),
    }
    bloqueo = inf.get("bloqueo_humano") or {}
    if bloqueo.get("blocked"):
        v = _persona("CAPTCHA_O_CONTROL_DE_SEGURIDAD", "; ".join(bloqueo.get("reasons") or []))
    elif comp["sesion_caducada"]:
        v = _persona("SESION_CADUCADA")
    elif ambiguos:
        v = _persona("CAMPO_AMBIGUO", "", ambiguos)
    else:
        v = veredicto(PUEDE_CONTINUAR, ANALISIS_SIN_BLOQUEOS, "Nada de lo visible exige a una persona. Lo que solo "
                      "aparece al interactuar (etapas siguientes, campos condicionales, listas dependientes) se evalúa "
                      "al rellenar, etapa a etapa.")
    v["condiciones"] = [k.upper() for k in ("varias_etapas", "campos_condicionales", "obligatorios_ocultos",
                                            "listas_dependientes", "caducidad_de_sesion") if comp[k]]
    return comp, v
