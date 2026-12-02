"""Modalidades de trabajo de la interfaz de Forms (E12).

- ``manual``: Forms rellena y verifica; la PERSONA pulsa el botón del portal en la ventana. Forms no pulsa nada (su
  envío queda registrado como siempre: resultado desconocido hasta comprobar el acuse).
- ``supervisada`` (por defecto): Forms rellena y verifica; solo envía si la persona escribe ENVIAR para ESE expediente.
- ``automatica``: Forms rellena, verifica y envía un LOTE de filas sin confirmar cada una. Está APAGADA salvo que el
  puesto la permita (``CAUCE_FORMS_AUTOMATICA=1``) y, aun así, SOLO contra el portal propio de laboratorio
  (127.0.0.1/localhost, que declara acuse verificable e idempotencia por token). Se detiene ante cualquier diferencia
  en el relleno, resultado que no sea «confirmada» (incierto, rechazado, 403/429, error), bloqueo del registro
  (duplicado, identidad ambigua, revisión general), revisión pendiente o problema de red informado por Network Engine.
  Nunca reintenta un envío: las protecciones del registro de operaciones son las mismas que en supervisada.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit

MANUAL, SUPERVISADA, AUTOMATICA = "manual", "supervisada", "automatica"
MODALIDADES = (MANUAL, SUPERVISADA, AUTOMATICA)
FRASE_AUTOMATICA = "INICIAR AUTOMATICA"
MAX_FILAS_LOTE = 200
HOSTS_LOCALES = ("127.0.0.1", "localhost")

PORTAL_JS = """() => {
  const m = (n) => { const e = document.querySelector(`meta[name="${n}"]`); return e ? e.getAttribute('content') : null; };
  const t = document.querySelector('input[name="cauce_token_formulario"]');
  return {laboratorio: m('cauce-portal-laboratorio') === '1', api: m('cauce-acuse-api'),
          idempotente: m('cauce-portal-idempotente') === '1', token: !!(t && t.value)};
}"""


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def portal_info(page: Any) -> dict:
    """¿La página es el portal propio con acuse verificable? (se llama desde el hilo del navegador)."""
    try:
        url = page.url
        p = page.evaluate(PORTAL_JS) or {}
    except Exception:  # noqa: BLE001
        return {"acuse_verificable": False, "automatizable": False, "motivo": "pagina_no_legible"}
    local = (urlsplit(url).hostname or "") in HOSTS_LOCALES
    api = urljoin(url, p["api"]) if p.get("laboratorio") and p.get("api") else None
    api_local = bool(api) and (urlsplit(api).hostname or "") in HOSTS_LOCALES and urlsplit(api).scheme == "http"
    verificable = bool(local and api_local and p.get("token"))
    if not local:
        motivo = "no_es_portal_propio"
    elif not verificable:
        motivo = "sin_acuse_verificable"
    elif not p.get("idempotente"):
        motivo = "portal_no_declara_idempotencia"
    else:
        motivo = None
    return {"acuse_verificable": verificable, "automatizable": motivo is None, "motivo": motivo}


def resumen_relleno(report: Any, fila: int, portal: Optional[dict] = None, veredicto: Optional[dict] = None) -> dict:
    """Resumen SIN valores del último relleno, para la interfaz. `veredicto` (E14): el del recorrido por etapas."""
    filled = [r for r in report.results if r.status != "omitido"]
    dif = [r for r in report.results if r.status not in ("ok", "ok_normalizado", "omitido")]
    conf_mal = [c for c in report.confirmations if not c["match"]]
    return {"fila": fila, "ok": bool(report.ok), "campos": len(filled), "con_diferencias": len(dif),
            "campos_con_diferencias": [r.label or r.field_key for r in dif][:20],
            "confirmaciones_fallidas": len(conf_mal), "bloqueado": bool(report.blocked),
            "acuse_verificable": bool((portal or {}).get("acuse_verificable")), "en": _ahora(),
            **({"veredicto": veredicto} if veredicto else {})}


class EstadoAutomatica:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.en_marcha = False
        self.parar = threading.Event()
        self.filas: list[int] = []
        self.actual: Optional[int] = None
        self.resultados: list[dict] = []
        self.motivo_parada: Optional[str] = None
        self.detalle: Optional[str] = None
        self.inicio: Optional[str] = None
        self.fin: Optional[str] = None
        self.hilo: Optional[threading.Thread] = None

    def pedir_parada(self, motivo: str) -> None:
        if self.en_marcha:
            with self.lock:
                self.motivo_parada = self.motivo_parada or motivo
            self.parar.set()

    def publico(self) -> dict:
        with self.lock:
            return {"en_marcha": self.en_marcha, "filas": list(self.filas), "actual": self.actual,
                    "resultados": [dict(r) for r in self.resultados], "motivo_parada": self.motivo_parada,
                    "detalle": self.detalle, "inicio": self.inicio, "fin": self.fin}


def describir(ws: Any) -> dict:
    return {"modalidad": ws.modalidad, "modalidades": list(MODALIDADES),
            "automatica_permitida": bool(ws.settings.automatica_permitida),
            "automatica_motivo": None if ws.settings.automatica_permitida else
            "La modalidad automática está desactivada en este puesto (CAUCE_FORMS_AUTOMATICA).",
            "frase_automatica": FRASE_AUTOMATICA, "lote_en_marcha": ws.auto.en_marcha}


def cambiar(ws: Any, modalidad: str) -> None:
    if modalidad not in MODALIDADES:
        raise ValueError("modalidad: manual | supervisada | automatica")
    if ws.auto.en_marcha:
        raise PermissionError("Hay un lote automático en marcha: deténgalo antes de cambiar de modalidad.")
    if modalidad == AUTOMATICA and not ws.settings.automatica_permitida:
        raise PermissionError("La modalidad automática está desactivada en este puesto. Solo el administrador puede "
                              "permitirla (CAUCE_FORMS_AUTOMATICA=1) y solo funciona con el portal propio de laboratorio.")
    ws.modalidad = modalidad


def _referencia(row: dict) -> Optional[str]:
    from .operaciones import es_campo_referencia
    return next((str(v) for k, v in row.items() if es_campo_referencia(k) and v), None)


def trabajo(ws: Any) -> dict:
    fila = ws.fila_rellenada
    en_curso = None
    if fila is not None and 0 <= fila < len(ws.rows):
        en_curso = {"fila": fila + 1, "expediente": _referencia(ws.rows[fila])}
    auto = ws.auto.publico()
    if auto["en_marcha"] and auto["actual"] is not None and auto["actual"] < len(ws.rows):
        en_curso = {"fila": auto["actual"] + 1, "expediente": _referencia(ws.rows[auto["actual"]])}
    return {"modalidad": ws.modalidad, "automatica_permitida": bool(ws.settings.automatica_permitida),
            "en_curso": en_curso, "ultimo_relleno": ws.ultimo_relleno, "lote": auto,
            "expediente_preparado": getattr(ws, "expediente_actual", None)}


# ------------------------------------------------------------------ lote automático
def _motivo_parada(ws: Any) -> Optional[str]:
    """Condiciones que impiden seguir enviando sin una persona."""
    reg = ws.registro
    if reg.general is not None:
        return "revision_general_pendiente"
    if reg.pide_revision():
        return "operacion_con_resultado_desconocido"
    if reg.aclaraciones_pendientes():
        return "identidad_por_aclarar"
    from .envio import situacion
    if any(situacion(o) == "sin_determinar" for o in reg.lista(10_000)):
        return "revision_sin_resultado"
    if ws.diag_info.get("configurado"):
        e = ws.diag.estado()
        if e.get("requiere_persona"):
            return "network_engine_pide_revision"
        if e.get("motor") != "conectado":
            return "network_engine_no_disponible"
        if e.get("conectividad") in ("perdida", "desactualizada", "degradada"):
            return "conectividad_" + str(e.get("conectividad"))
    return None


def iniciar_automatica(ws: Any, mapping: dict, filas: list[int], frase: str, delay_ms: Optional[int],
                       form_key: Optional[str]) -> None:
    if ws.modalidad != AUTOMATICA:
        raise PermissionError("Seleccione primero la modalidad automática.")
    if not ws.settings.automatica_permitida:
        raise PermissionError("La modalidad automática está desactivada en este puesto.")
    if frase != FRASE_AUTOMATICA:
        raise PermissionError(f"Para iniciar el lote escriba exactamente: {FRASE_AUTOMATICA}")
    if ws.session is None or not ws.session.loaded:
        raise ValueError("Abra primero el portal de laboratorio.")
    if not filas or len(filas) > MAX_FILAS_LOTE or len(set(filas)) != len(filas) \
            or any(not 0 <= i < len(ws.rows) for i in filas):
        raise ValueError(f"Filas no válidas (de 1 a {MAX_FILAS_LOTE}, sin repetir, dentro de los datos cargados).")
    unknown = {c for c in mapping.values() if c and any(c not in ws.rows[i] for i in filas)}
    if unknown:
        raise ValueError(f"Columnas inexistentes: {sorted(unknown)}")
    def cargar():                            # formulario recién cargado (tras un lote la página es el acuse)
        ws.session.reload_source()
        return portal_info(ws.session.page)
    info = ws.worker.run(cargar)
    if not info["automatizable"]:
        raise PermissionError("La modalidad automática solo funciona con el portal propio de laboratorio con acuse "
                              f"verificable e idempotente ({info['motivo']}).")
    motivo = _motivo_parada(ws)
    if motivo:
        raise PermissionError(f"No se inicia el lote: {motivo}. Resuélvalo antes (una persona debe revisarlo).")
    a = ws.auto
    with a.lock:
        if a.en_marcha:
            raise PermissionError("Ya hay un lote automático en marcha.")
        a.en_marcha, a.filas, a.actual, a.resultados = True, list(filas), None, []
        a.motivo_parada = a.detalle = a.fin = None
        a.inicio = _ahora()
        a.parar.clear()
    ws.audit.log("auto_iniciada", count=len(filas))
    a.hilo = threading.Thread(target=_lote, args=(ws, dict(mapping), list(filas), delay_ms, form_key), daemon=True)
    a.hilo.start()


def _lote(ws: Any, mapping: dict, filas: list[int], delay_ms: Optional[int], form_key: Optional[str]) -> None:
    from .engine import fill_form
    from .envio import enviar_protegido
    from .operaciones import OperacionBloqueada
    a = ws.auto

    def parar(motivo: str, detalle: Optional[str] = None) -> None:
        with a.lock:
            a.motivo_parada = a.motivo_parada or motivo
            a.detalle = a.detalle or detalle
    try:
        for i in filas:
            if a.parar.is_set():
                break
            motivo = _motivo_parada(ws)
            if motivo:
                parar(motivo)
                break
            with a.lock:
                a.actual = i
            row = ws.rows[i]
            res: dict[str, Any] = {"fila": i + 1, "expediente": _referencia(row), "estado": None, "operacion": None,
                                   "folio": None}
            s = ws.session

            def rellenar():
                s.reload_source()                    # formulario nuevo (token nuevo) para cada expediente
                info = portal_info(s.page)
                if not info["automatizable"]:
                    return None, info, s.page.url
                mapa = dict(mapping)
                rep = fill_form(s, mapa, row, delay_ms=delay_ms, audit=ws.audit, form_key=form_key)
                return (rep, mapa), info, s.page.url
            with ws.lock:
                hecho, info, url = ws.worker.run(rellenar)
                if hecho is None:
                    res["estado"] = "no_enviada"
                    a.resultados.append(res)
                    parar("portal_no_automatizable", info["motivo"])
                    break
                rep, mapa = hecho
                ws.ultimo_relleno = resumen_relleno(rep, i, info)
                ws.fila_rellenada = i
                escrito = {r.field_key: row.get(mapa.get(r.field_key) or "", "")
                           for r in rep.results if r.method != "omitido" and mapa.get(r.field_key)}
                ws.destino_rellenado = ws.registro.destino(url, escrito)
                ws.destino_v1_rellenado = ws.registro.destino_v1(url, escrito)
                if not rep.ok:
                    res["estado"] = "no_enviada"
                    a.resultados.append(res)
                    parar("relleno_con_diferencias", ", ".join(ws.ultimo_relleno["campos_con_diferencias"])[:200])
                    s.submit_armed = False
                    break
                if a.parar.is_set():                 # parada pedida mientras se rellenaba: no se envía
                    s.submit_armed = False
                    res["estado"] = "no_enviada"
                    a.resultados.append(res)
                    break
                try:
                    r = ws.worker.run(enviar_protegido, s, "ENVIAR", ws.registro, ws.registro.huella(row), ws.audit,
                                      ws.diag, destino=ws.destino_rellenado, destino_v1=ws.destino_v1_rellenado,
                                      referencia=_referencia(row))
                except OperacionBloqueada as exc:
                    res["estado"] = "bloqueada"
                    a.resultados.append(res)
                    parar("bloqueada_" + exc.codigo, str(exc)[:300])
                    break
                except PermissionError as exc:
                    res["estado"] = "no_enviada"
                    a.resultados.append(res)
                    # E17c: sin red comprobada y estable el lote se detiene sin enviar; las filas siguen pendientes
                    from .envio import RedNoFiable
                    parar("red_no_fiable" if isinstance(exc, RedNoFiable) else "envio_rechazado", str(exc)[:300])
                    break
                finally:
                    ws.fila_rellenada = None
            op = r.get("operacion") or {}
            res.update(estado=op.get("estado"), operacion=op.get("id"), folio=op.get("folio"))
            a.resultados.append(res)
            if op.get("estado") != "confirmada":
                parar("resultado_" + str(op.get("estado")), r.get("nota"))
                break
    except Exception as exc:  # noqa: BLE001  navegador cerrado, etc.: se para; lo enviado ya está en el registro
        parar("error_" + type(exc).__name__[:40])
    finally:
        with a.lock:
            a.en_marcha, a.actual, a.fin = False, None, _ahora()
            if a.motivo_parada is None and len(a.resultados) < len(filas):
                a.motivo_parada = "detenida_por_la_persona"
        ws.audit.log("auto_terminada", count=len(a.resultados), codigo=a.motivo_parada or "completada")
