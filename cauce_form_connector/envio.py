"""Envío PROTEGIDO de una acción confirmada por una persona (bloque C).

Orden estricto (``enviar_protegido``), cada paso con prueba:

1. Comprobaciones previas de ``submit_with_human_confirmation`` (frase exacta, relleno armado de un solo uso, sin
   CAPTCHA, botón presente) y del registro (marca general, mismo expediente abierto o ya confirmado).
2. La aprobación se CONSUME y la operación se guarda en disco como ``en_curso`` ANTES del clic. Si el registro no se
   puede escribir, no se pulsa nada.
3. Aviso «en curso» a Network Engine (si está configurado), esperando como mucho 3 s. Si no llega, se envía igual
   (el motor solo observa) y queda anotado.
4. UN clic. Nunca otro. Ni si falla, ni si el portal tarda, ni si vuelve la red.
5. Resultado:
   - ``confirmada`` solo si el PORTAL PROPIO DE LABORATORIO confirma por su API (``/api/acuse/<token>``) el folio que
     mostró la página de acuse. Un clic o un evento ``submit`` observados NO son una recepción.
   - ``no_enviada`` solo si consta que no salió nada: sin evento ``submit``, sin petición POST/PUT/PATCH y sin navegar.
   - ``rechazada`` si el portal propio respondió explícitamente que no lo recibió (página ``cauce-rechazo``) y su API
     lo corrobora.
   - ``incierta`` en cualquier otro caso: excepción, navegador cerrado, corte, tiempo agotado, portal ajeno sin acuse
     verificable, verificación fallida.
6. Aviso final a Network Engine: ``idle`` si el resultado es seguro; si no, ``error`` + ``in_progress`` (el motor lo
   marca ``requires_human``) hasta que lo confirme.

La verificación HTTP del acuse solo se hace contra 127.0.0.1/localhost (el portal propio). Nunca contra terceros.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import quote, urljoin, urlsplit

from .audit import AuditLog
from .operaciones import (CONFIRMADA, EN_CURSO, INCIERTA, NO_ENVIADA, RECHAZADA, REVISADA, OperacionBloqueada,
                          RegistroOperaciones)
from .page_inspector import BrowserSession

ACUSE_ESPERA_S = 15.0
VERIFICACION_TIMEOUT_S = 5.0
_LOCAL = ("127.0.0.1", "localhost")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_FOLIO_RE = re.compile(r"^[A-Z0-9-]{4,32}$")

LEER_PORTAL_JS = """() => {
  const m = (n) => { const e = document.querySelector(`meta[name="${n}"]`); return e ? e.getAttribute('content') : null; };
  const t = document.querySelector('input[name="cauce_token_formulario"]');
  return {laboratorio: m('cauce-portal-laboratorio') === '1', api: m('cauce-acuse-api'), token: t ? t.value : null};
}"""
LEER_ACUSE_JS = """() => {
  const m = (n) => { const e = document.querySelector(`meta[name="${n}"]`); return e ? e.getAttribute('content') : null; };
  return {folio: m('cauce-acuse'), token: m('cauce-acuse-token'), rechazo: m('cauce-rechazo')};
}"""


class RedNoFiable(PermissionError):
    """E17c: envío a un portal externo sin conectividad comprobada y estable. No se consume la aprobación."""

    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo = codigo


def depende_de_internet(url: str) -> bool:
    """Un portal en este equipo (127.0.0.1, ::1, localhost) o una página sin red (file:, about:) no depende de internet."""
    u = urlsplit(url or "")
    if u.scheme not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    return not (host in ("localhost", "::1") or host.startswith("127."))


def exigir_red(url: str, diagnostico: Any, audit: AuditLog) -> None:
    """E17c: para cualquier pantalla (Forms, Cola de Monitor, lote automático): un envío externo solo EMPIEZA con la
    conectividad comprobada y estable que confirma Network Engine en ese momento. Si no, no se toca nada."""
    if not depende_de_internet(url):
        return
    if diagnostico is not None and hasattr(diagnostico, "puerta_envio_externo"):
        ok, codigo, texto = diagnostico.puerta_envio_externo()
    else:
        ok, codigo, texto = False, "sin_network_engine", ("Network Engine no está configurado: sin conectividad comprobada "
                                                          "no se envía a portales externos.")
    if not ok:
        audit.log("envio_bloqueado_red", codigo=codigo)
        raise RedNoFiable(codigo, texto + " No se ha enviado nada: el expediente sigue preparado y la aprobación vigente.")


def _es_local(url: str) -> bool:
    u = urlsplit(url)
    return u.scheme == "http" and u.hostname in _LOCAL


def verificar_acuse(api_base: str, token: str, timeout: float = VERIFICACION_TIMEOUT_S) -> dict[str, Any]:
    """Consulta de SOLO LECTURA al portal propio. Devuelve {"recibido": bool|None, "folio": str|None, "error": str|None}."""
    if not _es_local(api_base) or not _TOKEN_RE.match(token or ""):
        return {"recibido": None, "folio": None, "error": "verificacion_no_permitida"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(api_base.rstrip("/") + "/" + quote(token), timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError) as e:
        return {"recibido": None, "folio": None, "error": type(e).__name__}
    folio = d.get("folio") if isinstance(d.get("folio"), str) and _FOLIO_RE.match(d.get("folio") or "") else None
    if d.get("recibido") is True and folio:
        return {"recibido": True, "folio": folio, "error": None}
    if d.get("recibido") is False:
        return {"recibido": False, "folio": None, "error": None}
    return {"recibido": None, "folio": None, "error": "respuesta_no_valida"}


def _esperar_acuse(session: BrowserSession, limite_s: float, documentos: list) -> dict[str, Any]:
    """Espera la página de resultado SIN bloquearse: ``page.evaluate`` se queda esperando mientras una navegación está
    pendiente (medido: 14 s con el portal lento), así que solo se lee la página cuando ya llegó la respuesta del
    documento principal. Mientras, se espera con ``wait_for_timeout`` (que sí atiende los eventos del navegador)."""
    t0 = time.monotonic()
    ultimo: dict[str, Any] = {}
    while time.monotonic() - t0 < limite_s:
        if session.page is None or session.page.is_closed():
            return {"cerrada": True}
        if documentos:
            try:
                ultimo = session.page.evaluate(LEER_ACUSE_JS) or {}
            except Exception:  # noqa: BLE001  navegación en marcha o página cerrada
                if session.page is None or session.page.is_closed():
                    return {"cerrada": True}
                ultimo = {}
            if ultimo.get("folio") or ultimo.get("rechazo"):
                return ultimo
        try:
            session.page.wait_for_timeout(250)
        except Exception:  # noqa: BLE001
            return {"cerrada": True}
    return ultimo or {}


def enviar_protegido(session: BrowserSession, confirmation_phrase: str, registro: RegistroOperaciones,
                     huella: str, audit: Optional[AuditLog] = None, diagnostico: Any = None,
                     button_text: str = "", acuse_espera_s: float = ACUSE_ESPERA_S,
                     destino: Optional[str] = None, destino_v1: Optional[str] = None,
                     referencia: Optional[str] = None, perfil: Optional[str] = None,
                     comparar: Optional[dict] = None) -> dict[str, Any]:
    audit = audit or AuditLog(None)
    humanos_antes = session.envios_humanos           # envíos de la persona atendidos hasta ahora (ver paso 4)
    # 1. comprobaciones previas (mismas reglas H1 que submit_with_human_confirmation)
    if confirmation_phrase != "ENVIAR":
        raise PermissionError("Para enviar, una persona debe escribir exactamente ENVIAR.")
    if session.integration_mode:
        raise PermissionError("Modo de integración: el conector no envía formularios.")
    if not session.submit_armed:
        raise PermissionError("No hay un relleno revisado pendiente de envío (aprobación de un solo uso).")
    from .engine import _exigir_veredicto
    _exigir_veredicto(session)                       # E14: un recorrido por etapas que necesita a una persona no se envía
    if not getattr(session, "relleno_ok", False):
        raise PermissionError("El formulario no quedó como se esperaba (algún campo tiene diferencias o quedó sin rellenar): no se envía. Revise los campos marcados y vuelva a rellenar.")
    # E16: la fecha, la hora y las demás condiciones de la reservación deben ser las de la preparación (la sesión de la
    # página pudo cambiar entre tanto). Si cambiaron o ya no se ven, no se consume la aprobación ni se pulsa nada.
    ctx = getattr(session, "contexto_reserva", None)
    if ctx:
        from .contexto_reserva import comprobar as _comprobar_ctx
        motivo_ctx = _comprobar_ctx(session.page, ctx)
        if motivo_ctx:
            audit.log("envio_rechazado_contexto", codigo="contexto_cambiado")
            raise PermissionError(f"Las condiciones de la reservación {motivo_ctx}: no se envía. Prepare el expediente de nuevo.")
    registro.comprobar(huella, destino, destino_v1)  # lanza OperacionBloqueada (subclase de PermissionError)
    analysis = session.inspect()
    if analysis.safety.blocked:
        raise PermissionError("La página requiere intervención humana directa: envíe desde el navegador.")
    loc = session.page.locator("button[type=submit], input[type=submit], form button:not([type])")
    if button_text:
        loc = loc.filter(has_text=button_text)
    if loc.count() == 0 or not loc.first.is_visible():
        # E15: formularios de JavaScript (p. ej. citas): el envío es un botón normal («Confirm», «Confirmar»…) fuera de
        # <form>. Se acepta SOLO si hay exactamente UN control visible y habilitado clasificado como envío.
        from .analizador_formularios import CONTROLES_JS
        from .etapas import CONTROLES_SELECTOR
        try:
            ctl = session.page.evaluate(CONTROLES_JS) or {}
        except Exception:  # noqa: BLE001
            ctl = {}
        envios = [c for c in ctl.get("controles") or [] if c.get("tipo") == "envio" and c.get("visible")
                  and not c.get("deshabilitado") and (not button_text or button_text.lower() in (c.get("texto") or "").lower())]
        if len(envios) == 1:
            loc = session.page.locator(CONTROLES_SELECTOR).nth(int(envios[0]["indice"]))
        elif len(envios) > 1:
            raise LookupError("Hay más de un botón que podría enviar: no se elige. Envíe desde la ventana.")
    if loc.count() == 0:
        raise LookupError("No se encontró un botón de envío.")
    if not loc.first.is_visible():
        # E14: en un formulario por etapas el botón de envío solo aparece en la última. Sin él a la vista no se abre
        # ninguna operación ni se pulsa nada (antes el clic agotaba su espera y quedaba como resultado desconocido).
        raise LookupError("El botón de envío no está a la vista (¿formulario por etapas sin terminar?): no se envía.")
    portal = session.page.evaluate(LEER_PORTAL_JS) or {}
    url_form = session.page.url
    api_base = urljoin(url_form, portal["api"]) if portal.get("laboratorio") and portal.get("api") else None
    if api_base and not _es_local(api_base):
        api_base = None                              # nunca se verifica contra un tercero
    token = portal.get("token") if api_base and _TOKEN_RE.match(portal.get("token") or "") else None
    exigir_red(url_form, diagnostico, audit)          # E17c: antes de consumir la aprobación ni abrir operación

    # 2. consumir la aprobación y guardar «en curso» ANTES del clic
    session.observe_submits()
    session.submit_armed = False
    session.aprobacion_en_uso = True                 # hasta el clic, un envío de la persona sigue siendo atribuible
    sesion_ne = getattr(getattr(diagnostico, "c", None), "session_id", None) if diagnostico else None
    try:
        from .verificacion_lectura import leer_cita          # E15: qué cita se está pidiendo (antes del clic)
        cita = leer_cita(session.page, comparar) or {}
        for k in ("fecha", "hora", "personas"):              # E16: y las condiciones comprobadas de la reservación
            if ctx and (ctx.get("inicial") or {}).get(k) and k not in cita:
                cita[k] = ctx["inicial"][k]
        op = registro.iniciar(huella, analysis.source_label, token, sesion_ne, api_base if token else None,
                              destino=destino, destino_v1=destino_v1, referencia=referencia, perfil=perfil,
                              cita=cita or None)
    except BaseException as exc:
        session.aprobacion_en_uso = False
        # OperacionBloqueada es PermissionError, y PermissionError es OSError: antes un bloqueo detectado aquí se
        # presentaba como «no se pudo guardar el registro» (403 en vez de 409).
        if isinstance(exc, OperacionBloqueada) or not isinstance(exc, OSError):
            raise
        audit.log("human_submit_refused", codigo="registro_no_escribible")
        raise PermissionError("No se pudo guardar el registro de la operación: por seguridad no se envía nada.")
    audit.log("operation_started", detail=op["id"], source_label=analysis.source_label)

    # 3. aviso «en curso» (como mucho 3 s; el motor solo observa)
    aviso = diagnostico.operacion_inicio() if diagnostico is not None and diagnostico.configurado else None
    registro.actualizar(op["id"], aviso_en_curso=aviso)

    # 4. UN clic
    escrituras: list[str] = []
    navego = []
    documentos: list[int] = []                       # respuestas del documento principal tras el clic

    def _req(r) -> None:
        if r.method in ("POST", "PUT", "PATCH", "DELETE"):
            escrituras.append(r.method)

    def _nav(fr) -> None:
        if fr == session.page.main_frame:
            navego.append(1)

    def _resp(r) -> None:
        try:
            if r.request.resource_type == "document" and r.frame == session.page.main_frame:
                documentos.append(r.status)
        except Exception:  # noqa: BLE001
            pass

    before = len(session.submit_events)
    estado, motivo, folio, excepcion = INCIERTA, "resultado_desconocido", None, None
    try:
        session.page.on("request", _req)
        session.page.on("framenavigated", _nav)
        session.page.on("response", _resp)
        # Último momento antes del clic: se atienden los eventos pendientes. Si la persona acaba de enviar desde la
        # ventana (su petición estaba parada en el interceptor), NO se pulsa: serían dos envíos.
        try:
            session.page.wait_for_timeout(1)
        finally:
            session.aprobacion_en_uso = False
        if session.envios_humanos != humanos_antes:
            registro.cerrar(op["id"], NO_ENVIADA, "envio_humano_simultaneo")
            audit.log("human_submit_refused", detail=op["id"], codigo="envio_humano_simultaneo")
            raise OperacionBloqueada("envio_humano_simultaneo", "No se envía: la persona acaba de enviar este "
                                     "formulario desde la ventana; ese envío quedó registrado para revisión.", op["id"])
        session.envio_programado = True          # este `submit` lo registra esta función, no el aviso de envío humano
        try:
            loc.first.click(timeout=10_000, no_wait_after=True)   # el clic no espera a la navegación: la espera es nuestra
            # pausa corta que atiende eventos (submit, request); NO se usa settle(): evaluate se bloquea si hay navegación
            session.page.wait_for_timeout(400)
        finally:
            session.envio_programado = False
        observed = len(session.submit_events) > before
        registro.actualizar(op["id"], envio_observado=observed)
        # 5. resultado
        if not observed and not escrituras and not navego:
            estado, motivo = NO_ENVIADA, "sin_envio_observado"   # p. ej. la validación del navegador lo bloqueó
        elif api_base and token:
            pagina = _esperar_acuse(session, acuse_espera_s, documentos)
            if pagina.get("cerrada"):
                motivo = "navegador_cerrado_durante_envio"
            else:
                v = verificar_acuse(api_base, token)
                if v["recibido"] is True and (not pagina.get("folio") or pagina["folio"] == v["folio"]):
                    estado, motivo, folio = CONFIRMADA, "acuse_verificado", v["folio"]
                elif v["recibido"] is False and pagina.get("rechazo"):
                    estado, motivo = RECHAZADA, "portal_rechazo_" + re.sub(r"[^a-z_]", "", pagina["rechazo"])[:30]
                elif v["recibido"] is False:
                    motivo = "portal_sin_constancia"      # puede llegar tarde: no se da por no recibido
                else:
                    motivo = "verificacion_fallida_" + str(v["error"])[:30]
        else:
            motivo = "envio_observado_sin_acuse_verificable" if observed else "peticion_sin_acuse_verificable"
    except Exception as e:  # noqa: BLE001  navegador cerrado, página colgada, tiempo agotado: resultado desconocido
        excepcion = e
        motivo = "interrumpida_" + type(e).__name__[:40]
    finally:
        for ev, fn in (("request", _req), ("framenavigated", _nav), ("response", _resp)):
            try:
                session.page.remove_listener(ev, fn)
            except Exception:  # noqa: BLE001
                pass
    registro.actualizar(op["id"], posts_vistos=len(escrituras))
    cerrada = registro.cerrar(op["id"], estado, motivo, folio)
    seguro = estado in (CONFIRMADA, NO_ENVIADA, RECHAZADA)
    # 6. aviso final al motor (nunca bloquea más de 3 s)
    if diagnostico is not None and diagnostico.configurado:
        diagnostico.operacion_fin(resultado_seguro=seguro)
    audit.log("human_submit", ok=estado == CONFIRMADA, submit_observed=bool(cerrada.get("envio_observado")),
              estado=estado, codigo=motivo, detail=op["id"], source_label=analysis.source_label)
    out = {"clic_solicitado": True, "envio_observado": bool(cerrada.get("envio_observado")),
           "confirmado_recepcion": estado == CONFIRMADA, "submitted": bool(cerrada.get("envio_observado")),
           "operacion": _publica(cerrada), "url_after": _url_segura(session),
           "nota": {CONFIRMADA: "Recepción confirmada por el acuse verificado del portal de laboratorio.",
                    NO_ENVIADA: "No salió ningún envío (p. ej. la página lo bloqueó). Puede volver a rellenar.",
                    RECHAZADA: "El portal respondió que no lo recibió. No se reintenta solo.",
                    INCIERTA: "Resultado desconocido: NO se reintenta. Debe revisarse (acuse del portal o un operador)."}[estado]}
    if excepcion is not None:
        out["error"] = type(excepcion).__name__
    from .etapas import veredicto_de_envio
    out["veredicto"] = veredicto_de_envio(cerrada)   # E14: ¿puede seguir el trabajo o hace falta una persona?
    return out


def _url_segura(session: BrowserSession) -> str:
    try:
        return session.page.url.split("?")[0]
    except Exception:  # noqa: BLE001
        return ""


def situacion(o: dict) -> str:
    """Cómo debe presentarse una operación (A8): ``pendiente`` (en curso o resultado desconocido), ``sin_determinar``
    (un operador la revisó sin dejar el resultado: sigue bloqueando y NO es una confirmación) o ``cerrada``."""
    if o.get("estado") in (EN_CURSO, INCIERTA):
        return "pendiente"
    if o.get("estado") == REVISADA and ((o.get("revision") or {}).get("resultado") or "sin_determinar") == "sin_determinar":
        return "sin_determinar"
    return "cerrada"


def _publica(o: dict) -> dict:
    """Vista de una operación para la interfaz (sin huella ni token)."""
    return {k: o.get(k) for k in ("id", "creada", "actualizada", "estado", "motivo", "origen", "folio", "sesion_ne",
                                  "aviso_en_curso", "envio_observado", "posts_vistos", "revision",
                                  "ref_solicitud", "revision_red", "perfil", "cita", "conciliacion")} | \
           {"verificable": bool(o.get("token_portal")), "situacion": situacion(o),
            "resultado_revision": ((o.get("revision") or {}).get("resultado") or "sin_determinar")
            if o.get("estado") == REVISADA else None}


def verificar_operacion(registro: RegistroOperaciones, oid: str) -> dict[str, Any]:
    """Acción EXPLÍCITA de la persona: comprobar en el portal propio si una operación incierta llegó.

    Solo puede llevarla a ``confirmada`` (con folio). «No consta» la deja ``incierta``: un envío puede llegar tarde y la
    ausencia de constancia no autoriza a repetir. Nunca reenvía nada."""
    o = registro.get(oid)
    if o is None:
        raise LookupError("Operación inexistente.")
    if o["estado"] != INCIERTA:
        return {"operacion": _publica(o), "cambio": False}
    if not o.get("token_portal") or not o.get("api_acuse"):
        return {"operacion": _publica(o), "cambio": False, "motivo": "no_verificable"}
    v = verificar_acuse(o["api_acuse"], o["token_portal"])
    if v["recibido"] is True:
        return {"operacion": _publica(registro.confirmar_por_acuse(oid, v["folio"])), "cambio": True}
    return {"operacion": _publica(o), "cambio": False,
            "motivo": "portal_sin_constancia" if v["recibido"] is False else f"verificacion_fallida_{v['error']}"}


__all__ = ["RedNoFiable", "depende_de_internet", "exigir_red", "enviar_protegido", "verificar_acuse", "verificar_operacion", "OperacionBloqueada"]
