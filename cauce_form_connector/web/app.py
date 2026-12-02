"""Interfaz de revisión: aplicación web LOCAL (FastAPI) para una sola persona.

Escucha solo en 127.0.0.1. No tiene autenticación porque no debe exponerse a
la red; ver docs/LIMITACIONES.md.
"""
from __future__ import annotations

import hmac
import os
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..audit import AuditLog
from ..config_store import ProfileStore
from ..data_adapter import DataError, columns_of, load_data
from ..engine import fill_form
from .. import etapas as ET
from . import credenciales as CR
from ..envio import RedNoFiable, _publica, enviar_protegido, situacion, verificar_operacion
from .. import modalidades as MOD
from . import perfiles as PF
from ..html_analyzer import analyze_html
from ..matcher import apply_manual, match_fields
from ..models import AnalysisResult, Mapping
from ..operaciones import OperacionBloqueada, RegistroOperaciones
from ..red.montaje import crear_diagnostico
from ..page_inspector import AccesoRestringido, BrowserSession, BrowserWorker
from ..settings import Settings, get_settings
from ..url_policy import UrlNotAllowed, UrlPolicy

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).with_name("static")
LAB_DIR = ROOT / "lab_forms"
MAX_HTML_BYTES = 2_000_000
MAX_DATA_BYTES = 10_000_000


class AnalyzeIn(BaseModel):
    mode: str                       # html | url | lab
    html: str = ""
    url: str = ""
    lab: str = ""
    authorized: bool = False        # la persona declara tener autorización sobre la URL
    engine: str = "browser"         # browser | static (solo para HTML)


class FillIn(BaseModel):
    mapping: dict[str, Optional[str]]
    row_index: int = 0
    delay_ms: Optional[int] = None
    reload_first: bool = True
    form_key: Optional[str] = None
    # E14 (opcionales): recorrer el formulario etapa a etapa; comprobar que «Anterior» conserva lo escrito; y comparar
    # cada etapa con el recorrido guardado en un perfil (`perfil_etapas` = nombre del perfil).
    por_etapas: bool = False
    comprobar_vuelta: bool = False
    perfil_etapas: Optional[str] = None


class SubmitIn(BaseModel):
    phrase: str


class EnviarExpedienteIn(BaseModel):
    referencia: str
    frase: str


class ModalidadIn(BaseModel):
    modalidad: str                  # manual | supervisada | automatica


class AutoIn(BaseModel):
    mapping: dict[str, Optional[str]]
    filas: list[int]
    frase: str                      # la persona escribe INICIAR AUTOMATICA una vez para el lote
    delay_ms: Optional[int] = None
    form_key: Optional[str] = None


class ProfileIn(BaseModel):
    name: str
    mapping: dict[str, Optional[str]]


class Workspace:
    """Estado de la sesión de trabajo (una persona, un navegador)."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.audit = AuditLog(settings.audit_path)
        self.policy = UrlPolicy.load(settings.allowed_hosts_file)
        self.profiles = ProfileStore(settings.profiles_dir)
        # En reposo, el hilo de Playwright atiende los eventos del navegador (ver BrowserWorker): sin esto, un envío de
        # la persona en la ventana se quedaba parado hasta la siguiente acción de la interfaz.
        self.worker = BrowserWorker(en_reposo=self._bombear)
        self.session: Optional[BrowserSession] = None
        self.analysis: Optional[AnalysisResult] = None
        self.rows: list[dict[str, str]] = []
        self.proposals: list[Mapping] = []
        self.fila_rellenada: Optional[int] = None   # fila del último relleno (para la huella del expediente)
        self.destino_rellenado: Optional[str] = None  # identidad común de ese relleno (formulario + campos escritos)
        self.destino_v1_rellenado: Optional[str] = None  # la misma, versión 1 (para registros anteriores)
        self.lock = threading.Lock()
        # Sesión de la interfaz (E13): solo quien abrió la interfaz con este testigo ve VALORES (informes de relleno,
        # vista previa de datos, capturas). La API sin él (otro proceso o cuenta del equipo, o Monitor) recibe estados.
        self.sesion = os.environ.get("CAUCE_FORMS_SESION") or secrets.token_urlsafe(24)
        self.modalidad = MOD.SUPERVISADA            # por defecto: Forms rellena y la persona confirma con ENVIAR
        self.ultimo_relleno: Optional[dict] = None  # resumen del último relleno (sin valores) para la interfaz
        self.ultimas_etapas: Optional[dict] = None  # E14: informe del último recorrido por etapas (sin valores)
        self.auto = MOD.EstadoAutomatica()
        self.expediente_actual: Optional[dict] = None  # expediente preparado con un perfil aprobado (sin valores)
        self.lectura_publica = False                     # E15: lo cargado se analizó como página pública (no se rellena)
        self.comparar_cita: Optional[dict] = None        # E15: qué leer de la página al enviar (perfil aprobado)
        # Bloque C: registro durable de operaciones confirmadas (antes del clic, en disco)
        self.registro = RegistroOperaciones(settings.data_dir, dueno=True)
        for ev in self.registro.eventos:
            self.audit.log(ev["event"], estado=ev.get("estado"), codigo=ev.get("codigo"))
        # Bloque B: diagnóstico de red con Network Engine (opcional)
        self.diag, self.diag_info = crear_diagnostico(
            settings, hay_inciertas=self.registro.pide_revision, al_ver_marca=self.registro.marca_vista_en,
            al_resolver=self._resuelta_en_ne, al_cambiar=self._diag_cambio)
        if self.registro.pide_revision():
            self.diag.exigir_marca()                 # tras un reinicio, el motor debe volver a saberlo
        self.diag.iniciar()

    def _bombear(self) -> None:
        if self.session is not None and self.session.loaded:
            self.session.bombear()

    def _resuelta_en_ne(self, sid: str, revision: Optional[dict] = None) -> None:
        # Solo se anota: las operaciones siguen inciertas y bloqueadas hasta la revisión en el puesto (A1 de E10)
        ids = self.registro.resuelta_por_operador_ne(sid, revision)
        self.audit.log("ne_marca_resuelta_por_operador", count=len(ids))

    def _diag_cambio(self, e: dict) -> None:
        self.audit.log("ne_estado", estado=e["motor"], status=e.get("fase"), ok=not e["requiere_persona"],
                       codigo=e.get("motivo") or e.get("codigo"))

    def browser(self) -> BrowserSession:
        if self.session is None:
            self.session = BrowserSession(self.settings)
            self.session.on_cierre_inesperado = lambda: self.diag.navegador(False, "browser_closed")
            self.session.on_abierta = lambda: self.diag.navegador(True)
            self.session.on_submit_humano = self._envio_humano
            self.diag.iniciar()
        return self.session

    def _envio_humano(self, via: str = "submit") -> Optional[bool]:
        """La persona envió desde la ventana (botón, Intro o JavaScript de la página, ``via`` = submit | escritura):
        queda en el registro durable como «incierta». Sin esto, un envío directo no dejaba rastro y la misma fila podía
        enviarse otra vez con ENVIAR. Devuelve True (registrado), None (no hay relleno pendiente que atribuir) o False
        (no se pudo escribir: la petición de escritura se corta)."""
        i = self.fila_rellenada
        armado = self.session is not None and (self.session.submit_armed or self.session.aprobacion_en_uso)
        if i is None or not 0 <= i < len(self.rows) or not armado:
            if via == "submit":
                self.audit.log("envio_humano_sin_fila")      # no hay relleno pendiente que atribuir
            return None
        ok = True
        try:
            op = self.registro.registrar_envio_humano(
                self.registro.huella(self.rows[i]), self.session.source_label if self.session else "",
                motivo="envio_humano_directo_sin_acuse" if via == "submit" else "envio_humano_por_javascript_sin_acuse",
                destino=self.destino_rellenado)
            self.audit.log("envio_humano_directo", detail=op["id"], codigo=via)
        except (OSError, ValueError):
            self.audit.log("envio_humano_no_registrado", codigo="registro_no_escribible")
            ok = False
        self.fila_rellenada = None                            # la aprobación de esa fila ya no vale
        self.destino_rellenado = None
        if self.session is not None:
            self.session.submit_armed = False
        self.diag.exigir_marca()                              # el motor y Monitor también deben verlo
        return ok

    def descartar_datos(self) -> None:
        """Datos personales de la sesión de trabajo: solo en memoria y se descartan al cerrar o cancelar."""
        self.rows = []
        self.proposals = []
        self.fila_rellenada = None
        self.destino_rellenado = self.destino_v1_rellenado = None
        self.expediente_actual = None
        self.comparar_cita = None
        if self.session is not None:
            self.session.contexto_reserva = None      # E16: las condiciones de la reservación preparada
        self.ultimo_relleno = None
        self.ultimas_etapas = None
        self.analysis = None

    def close(self, cerrar_sesion_ne: bool = True) -> None:
        if self.session is not None:
            self.worker.run(self.session.close)
            self.session = None
        if cerrar_sesion_ne:
            # Cerrar la sesión NO borra revisiones: el motor guarda la marca y el registro local también.
            self.diag.detener(cerrar=True)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or get_settings()
    ws = Workspace(settings)

    def con_valores(request: Request) -> bool:
        return hmac.compare_digest((request.headers.get("x-cauce-sesion") or "").encode(), ws.sesion.encode())

    def sin_valores(rep: dict) -> dict:
        """Informe de relleno sin valores (lo que escribió Forms y lo que quedó en la página, y los mensajes del
        navegador, que pueden repetir el valor). Quedan estados, métodos y motivos."""
        rep = dict(rep, valores_ocultos=True)
        rep["results"] = [dict(r, expected="", actual="", validation_message="", page_error="")
                          for r in rep.get("results", [])]
        return rep

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        # Al apagar el servidor: se cierra el navegador; la sesión de Network Engine se deja (el motor la verá sin
        # latidos y, si Forms vuelve, seguirá con el mismo id). El registro de operaciones ya está en disco.
        ws.close(cerrar_sesion_ne=False)
        ws.descartar_datos()
        ws.diag.detener(cerrar=False)
        ws.worker.shutdown()
        ws.registro.soltar()

    app = FastAPI(title="Cauce Universal Form Connector", version="0.2.0rc2", lifespan=lifespan)
    app.state.ws = ws
    # Secreto del canal de Monitor (opcional). Se lee aquí, una vez, y se retira del entorno; no va a Settings.
    secreto_monitor = CR.secreto_monitor()
    app.state.monitor_con_secreto = secreto_monitor is not None

    def _con_prueba(request: Request, resp: Any) -> Any:
        p = CR.prueba(request.headers, secreto_monitor) if request.url.path.startswith("/api/") else None
        if p:
            resp.headers[CR.CABECERA_PRUEBA] = p     # Forms demuestra a Monitor que conoce el secreto
        return resp

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        """Defensa contra CSRF y DNS rebinding: la API solo acepta peticiones cuyo
        Host sea local y, si traen Origin, que sea esta misma aplicación. Así una
        web cualquiera abierta en el navegador no puede ordenar rellenar o enviar."""
        host = (request.headers.get("host") or "").split(":")[0].strip("[]")
        if host not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"detail": "Host no permitido"}, status_code=403)
        # Los navegadores actuales envían Sec-Fetch-Site: una petición desde otra web es "cross-site"
        if request.headers.get("sec-fetch-site") in ("cross-site", "same-site") and request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Petición desde otro sitio rechazada"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and request.url.path.startswith("/api/"):
            o = urlsplit(origin)
            if o.hostname not in ("127.0.0.1", "localhost", "::1") or o.port != request.url.port:
                return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
        # Credenciales: lo que cambia estado exige el testigo de la interfaz; el secreto de Monitor solo vale para
        # sus rutas (ver credenciales.py). Estar en el mismo equipo no basta.
        codigo = CR.decidir(request.method, request.url.path, request.headers, ws.sesion, secreto_monitor)
        if codigo:
            return _con_prueba(request, JSONResponse(
                {"detail": "Falta la credencial: esta acción solo puede pedirla la interfaz de este puesto."
                 if codigo == 401 else "Credencial no válida para esta acción."}, status_code=codigo))
        return _con_prueba(request, await call_next(request))

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    if LAB_DIR.is_dir():  # los laboratorios solo existen al ejecutar desde el repositorio
        app.mount("/lab", StaticFiles(directory=LAB_DIR, html=True), name="lab")

    @app.get("/", response_class=HTMLResponse)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/diagnostico")
    def diagnostico() -> dict[str, Any]:
        e = ws.diag.estado()
        abiertas = ws.registro.abiertas()
        # A8: una «revisada» sin resultado sigue bloqueando y NO es una confirmación: cuenta como pendiente
        sin_determinar = sum(1 for o in ws.registro.lista(10_000) if situacion(o) == "sin_determinar")
        aclaraciones = len(ws.registro.aclaraciones_pendientes())
        e.update({"configurado": ws.diag_info["configurado"], "proteccion_credencial": ws.diag_info["proteccion_credencial"],
                  "operaciones_abiertas": len(abiertas),
                  # la operación viva NO es un resultado desconocido (antes la alerta la contaba como tal)
                  "operaciones_inciertas": sum(1 for o in abiertas if o["estado"] == "incierta"),
                  "operacion_viva": any(o["estado"] == "en_curso" for o in abiertas),
                  "operaciones_sin_determinar": sin_determinar,
                  "identidades_por_revisar": aclaraciones,
                  "pendientes_total": len(abiertas) + sin_determinar + aclaraciones,
                  "revision_general": ws.registro.general,
                  "registro": ws.registro.estado_carga,
                  "envio_bloqueado": ws.registro.general is not None})
        return e

    @app.get("/api/operaciones")
    def operaciones(limit: int = 20, referencia: Optional[str] = None, verificadas: bool = False) -> dict[str, Any]:
        if verificadas:     # E15: citas confirmadas por CONSULTA DE SOLO LECTURA (para Jornada de Monitor; sin datos personales)
            ops = [_publica(o) for o in ws.registro.lista(10_000)
                   if o.get("estado") == "confirmada" and o.get("motivo") == "verificado_por_consulta_lectura"]
            return {"operaciones": ops[:200], "revision_general": ws.registro.general, "aclaraciones": []}
        if referencia:      # conciliación desde Monitor: todas las operaciones de ESE expediente
            marca = ws.registro.marca_referencia(referencia)
            ops = [dict(_publica(o), referencia=referencia) for o in ws.registro.lista(10_000)
                   if marca and o.get("referencia") == marca]
            return {"operaciones": ops, "revision_general": ws.registro.general, "aclaraciones": []}
        recientes = [_publica(o) for o in ws.registro.lista(max(1, min(limit, 200)))]
        ids = {o["id"] for o in recientes}
        # A8: lo pendiente o sin determinar se muestra SIEMPRE, aunque quede fuera de las recientes
        pendientes = [o for o in (_publica(x) for x in ws.registro.lista(10_000))
                      if o["situacion"] != "cerrada" and o["id"] not in ids]
        return {"operaciones": pendientes + recientes, "revision_general": ws.registro.general,
                "aclaraciones": [{"id": a["id"], "creada": a["creada"],
                                  "previa": a["previa"] if a["previa"].startswith("op_") else "archivada"}
                                 for a in ws.registro.aclaraciones_pendientes()]}

    @app.post("/api/operaciones/{oid}/verificar")
    def verificar(oid: str) -> dict[str, Any]:
        """La persona pide comprobar el acuse en el portal propio. Nunca reenvía; «no consta» no desbloquea."""
        try:
            r = verificar_operacion(ws.registro, oid)
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        ws.audit.log("operation_verified", detail=oid, estado=r["operacion"]["estado"], codigo=r.get("motivo"))
        return r

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return {
            "loaded": ws.analysis is not None, "rows": len(ws.rows),
            "headless": settings.headless, "typing_delay_ms": settings.typing_delay_ms,
            "allowed_hosts": sorted(ws.policy.allowed_hosts),
        }

    @app.get("/api/lab")
    def lab_list() -> list[str]:
        return sorted(p.name for p in LAB_DIR.glob("*.html")) if LAB_DIR.is_dir() else []

    # ------------------------------------------------------------- análisis
    @app.post("/api/analyze")
    def analyze(body: AnalyzeIn, request: Request) -> dict[str, Any]:
        with ws.lock:
            ws.audit.new_run()
            ws.lectura_publica = False
            if body.mode == "html":
                if not body.html.strip():
                    raise HTTPException(400, "Pegue o cargue un HTML.")
                if len(body.html.encode()) > MAX_HTML_BYTES:
                    raise HTTPException(413, "HTML demasiado grande (máx. 2 MB).")
                if body.engine == "static":
                    ws.analysis = analyze_html(body.html)
                else:
                    s = ws.browser()
                    ws.analysis = ws.worker.run(lambda: (s.open_html(body.html), s.inspect())[1])
            elif body.mode in ("url", "lab"):
                modo = "local"
                if body.mode == "lab":
                    if body.lab not in lab_list():
                        raise HTTPException(404, "Formulario de laboratorio inexistente.")
                    url = str(request.base_url).rstrip("/") + "/lab/" + body.lab
                    guard = UrlPolicy(allow_file=False).guard(False)   # el laboratorio es local
                else:
                    # E15: la misma regla que Monitor para ANALIZAR (página pública + robots.txt); operar exige registro
                    try:
                        url, modo = ws.policy.check_analisis(body.url)
                        guard = ws.policy.guard_analisis(url, modo)
                    except UrlNotAllowed as exc:
                        ws.audit.log("url_rejected", detail=str(exc))
                        raise HTTPException(403, str(exc))
                s = ws.browser()
                publica = modo == "lectura_publica"
                ws.lectura_publica = publica
                s.consultas_lectura = set()        # analizar: ninguna consulta POST sale (se anotan para el asistente)
                try:
                    ws.analysis = ws.worker.run(lambda: (s.open_url(url, guard, solo_lectura=publica), s.inspect())[1])
                except AccesoRestringido as exc:
                    ws.audit.log("analyze_detenido", detail=str(exc)[:200])
                    raise HTTPException(409, str(exc))
                except Exception as exc:
                    raise HTTPException(502, f"No se pudo abrir la página: {str(exc).splitlines()[0][:200]}")
                # E15: ventana emergente encima del formulario (informativa se cerrará al preparar; las demás detienen)
                from .. import etapas as _ET
                ws.analysis.ventana = ws.worker.run(lambda: _ET.ventana_emergente(s))
                vn = ws.analysis.ventana
                if vn:
                    ws.analysis.warnings.append(
                        f"Ventana emergente «{vn.get('titulo') or ''}»: " + (
                            "informativa; Forms la cerrará al preparar (botón «" + (vn.get('boton') or '') + "»)."
                            if vn.get("tipo") == "informativa" else f"{vn.get('detalle')}; Forms se detendrá y la decide una persona."))
                if ws.analysis.escrituras_vistas:
                    ws.analysis.warnings.append(
                        "La página hace consultas POST al cargar (" + ", ".join(ws.analysis.escrituras_vistas[:4]) + "): sin "
                        "aprobarlas en el perfil como consultas de lectura, Forms las bloquea.")
                # destino de envío de cada formulario: restringido (no registrado / robots.txt) → aviso aquí, bloqueo al
                # aprobar y al preparar
                from .. import lectura_publica as LP
                cache: dict = {}
                for fd in ws.analysis.forms:
                    if fd.action_url:
                        fd.destino_restringido = LP.destino_restringido(fd.action_url, ws.policy.registrado, cache)
                if publica:
                    ws.analysis.warnings.append(
                        "Análisis de una página pública (solo lectura): se puede revisar y guardar un borrador de perfil; "
                        "para rellenar, aprobar u operar, registre el dominio en «Estado de Cauce → Dominios autorizados».")
            else:
                raise HTTPException(400, "Modo no válido.")
            a = ws.analysis
            ws.audit.log("analyze", source=a.source, source_label=a.source_label, engine=a.engine,
                         forms=len(a.forms), fields=len(a.all_fields), blocked=a.safety.blocked,
                         warnings=a.warnings)
            ws.proposals = match_fields(a.all_fields, columns_of(ws.rows)) if ws.rows else []
            return {"analysis": a.to_dict(), "proposals": [m.to_dict() for m in ws.proposals]}

    @app.post("/api/contexto/proponer")
    def contexto_proponer() -> dict[str, Any]:
        """E16 · Solo lectura: condiciones de la reservación que la página abierta MUESTRA fuera del formulario (fecha,
        hora, personas…), para que el asistente proponga comprobarlas. No pulsa ni escribe nada."""
        if ws.session is None or not ws.session.loaded:
            raise HTTPException(400, "Analice primero la página.")
        from .. import contexto_reserva as CX
        with ws.lock:
            return {"propuesta": ws.worker.run(lambda: CX.proponer(ws.session.page))}

    # ------------------------------------------------------------- datos
    @app.post("/api/data")
    async def upload_data(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
        content = await file.read()
        if len(content) > MAX_DATA_BYTES:
            raise HTTPException(413, "Archivo demasiado grande (máx. 10 MB).")
        try:
            rows = load_data(file.filename or "datos.json", content)
        except (DataError, ValueError, KeyError) as exc:
            raise HTTPException(400, f"No se pudo leer el archivo: {exc}")
        ws.rows = rows
        cols = columns_of(rows)
        ws.audit.log("data_loaded", format=Path(file.filename or "").suffix, rows=len(rows), columns=len(cols))
        if ws.analysis:
            ws.proposals = match_fields(ws.analysis.all_fields, cols)
        return {"rows": len(rows), "columns": cols, "preview": rows[:5] if con_valores(request) else [],
                "proposals": [m.to_dict() for m in ws.proposals]}

    @app.post("/api/mapping/propose")
    def propose() -> dict[str, Any]:
        if not ws.analysis or not ws.rows:
            raise HTTPException(400, "Analice un formulario y cargue datos primero.")
        ws.proposals = match_fields(ws.analysis.all_fields, columns_of(ws.rows))
        for m in ws.proposals:
            ws.audit.log("mapping_proposed", field_key=m.field_key, column=m.column,
                         confidence=m.confidence, mapping_status=m.status)
        return {"proposals": [m.to_dict() for m in ws.proposals]}

    # ------------------------------------------------------------- relleno
    @app.post("/api/fill")
    def fill(body: FillIn, request: Request) -> dict[str, Any]:
        if ws.session is None or not ws.session.loaded:
            raise HTTPException(400, "El relleno necesita el análisis con navegador (HTML con navegador, URL o laboratorio).")
        if ws.lectura_publica:
            raise HTTPException(409, "Esta página se analizó como página pública (solo lectura): no se rellena. Para operar "
                                     "con ella, registre su dominio en «Estado de Cauce → Dominios autorizados» y analícela de nuevo.")
        if not ws.rows:
            raise HTTPException(400, "Cargue datos primero.")
        if not 0 <= body.row_index < len(ws.rows):
            raise HTTPException(400, "Fila fuera de rango.")
        row = ws.rows[body.row_index]
        unknown = {c for c in body.mapping.values() if c and c not in row}
        if unknown:
            raise HTTPException(400, f"Columnas inexistentes: {sorted(unknown)}")
        final = apply_manual(ws.proposals, {k: v for k, v in body.mapping.items()})
        for m in final:
            if m.status in ("manual", "ignorado"):
                ws.audit.log("mapping_override", field_key=m.field_key, column=m.column, mapping_status=m.status)
        ws.expediente_actual = None            # relleno desde la hoja de datos, no desde un perfil
        aprobadas = None
        if body.perfil_etapas:
            try:
                aprobadas = ws.profiles.load(body.perfil_etapas).get("etapas")
            except (FileNotFoundError, ValueError) as exc:
                raise HTTPException(404, f"Perfil no encontrado o no válido: {exc}")
            if not aprobadas:
                raise HTTPException(409, "Ese perfil no tiene un recorrido por etapas guardado.")
        rep = rellenar(body.mapping, body.row_index, body.delay_ms, body.reload_first, body.form_key,
                       por_etapas=body.por_etapas or bool(aprobadas), comprobar_vuelta=body.comprobar_vuelta,
                       etapas_aprobadas=aprobadas)
        out: dict[str, Any] = {"report": rep if con_valores(request) else sin_valores(rep)}
        if ws.ultimas_etapas is not None:
            out["etapas"] = ws.ultimas_etapas if con_valores(request) else ET.publico(ws.ultimas_etapas)
        return out

    def rellenar(mapping: dict, row_index: int, delay_ms: Optional[int], reload_first: bool,
                 form_key: Optional[str] = None, *, por_etapas: bool = False, comprobar_vuelta: bool = False,
                 etapas_aprobadas: Optional[list] = None) -> dict[str, Any]:
        """Relleno + verificación de una fila (lo usan /api/fill y la preparación de un expediente con perfil).
        Con `por_etapas` (E14) recorre el formulario etapa a etapa y deja el veredicto; tampoco envía."""
        row = ws.rows[row_index]
        s = ws.session
        mapa = dict(mapping)          # fill_form le añade los campos aparecidos durante el relleno

        def job():
            if reload_first:
                s.reload_source()
            if por_etapas:
                rep, inf = ET.rellenar_por_etapas(s, mapa, row, delay_ms=delay_ms, audit=ws.audit, form_key=form_key,
                                                  etapas_aprobadas=etapas_aprobadas, comprobar_vuelta=comprobar_vuelta)
            else:
                rep, inf = fill_form(s, mapa, row, delay_ms=delay_ms, audit=ws.audit, form_key=form_key), None
            return rep, inf, s.page.url, MOD.portal_info(s.page)

        if ws.auto.en_marcha:
            raise HTTPException(409, "Hay un lote automático en marcha: deténgalo antes de rellenar a mano.")
        with ws.lock:
            report, etapas, url_rellenada, portal = ws.worker.run(job)
            ws.ultimas_etapas = etapas
            ws.ultimo_relleno = MOD.resumen_relleno(report, row_index, portal,
                                                    ET.publico(etapas)["veredicto"] if etapas else None)
            ws.fila_rellenada = row_index
            # identidad común del expediente (la misma que calcula `preparar`): formulario + campo → valor escrito
            escrito = {r.field_key: row.get(mapa.get(r.field_key) or "", "")
                       for r in report.results if r.method != "omitido" and mapa.get(r.field_key)}
            ws.destino_rellenado = ws.registro.destino(url_rellenada, escrito)
            ws.destino_v1_rellenado = ws.registro.destino_v1(url_rellenada, escrito)
        return report.to_dict()

    @app.post("/api/submit")
    def submit(body: SubmitIn) -> dict[str, Any]:
        return _enviar(body.phrase)

    @app.post("/api/expediente/enviar")
    def expediente_enviar(body: EnviarExpedienteIn) -> dict[str, Any]:
        """E15 · Confirmación supervisada desde la Cola de Monitor. La persona escribe ENVIAR en Monitor (sesión de
        Monitor con acceso a ese expediente); aquí solo se acepta si el expediente preparado y rellenado es EXACTAMENTE
        el de esa referencia. Mismas protecciones que «Confirmo el envío»: aprobación de un solo uso, relleno sin
        diferencias, registro antes de pulsar y acuse verificado. Nunca en modalidad automática ni manual."""
        prep = ws.expediente_actual or {}
        if not prep or not body.referencia or prep.get("referencia") != body.referencia:
            raise HTTPException(409, "El expediente preparado en Forms no es ese: prepárelo de nuevo antes de confirmar.")
        r = _enviar(body.frase)
        ws.audit.log("envio_confirmado_desde_monitor", codigo=prep.get("perfil"))
        return r

    def _enviar(phrase: str) -> dict[str, Any]:
        if ws.session is None or not ws.session.loaded:
            raise HTTPException(400, "No hay página cargada.")
        # El candado hace que un doble clic espere y luego encuentre la aprobación ya consumida (403).
        if not ws.lock.acquire(timeout=0.5):
            raise HTTPException(409, "Ya hay un envío en marcha: espere su resultado. No se envía otra vez.")
        try:
            if ws.modalidad == MOD.MANUAL:
                raise HTTPException(409, "Modalidad manual: Forms no pulsa el botón. Revise la ventana del navegador y "
                                         "envíe usted mismo (el envío queda registrado para comprobar el acuse).")
            if ws.modalidad == MOD.AUTOMATICA:
                raise HTTPException(409, "Modalidad automática: los envíos los hace el lote automático. Cambie a "
                                         "«supervisada» para confirmar un expediente con ENVIAR.")
            if ws.fila_rellenada is None or not 0 <= ws.fila_rellenada < len(ws.rows):
                raise HTTPException(403, "No hay un relleno revisado pendiente de envío (aprobación de un solo uso).")
            huella = ws.registro.huella(ws.rows[ws.fila_rellenada])
            prep = ws.expediente_actual or {}
            return ws.worker.run(enviar_protegido, ws.session, phrase, ws.registro, huella, ws.audit, ws.diag,
                                 destino=ws.destino_rellenado, destino_v1=ws.destino_v1_rellenado,
                                 referencia=prep.get("referencia") or MOD._referencia(ws.rows[ws.fila_rellenada]),
                                 perfil=prep.get("perfil"), comparar=ws.comparar_cita)
        except OperacionBloqueada as exc:
            raise HTTPException(409, str(exc))
        except RedNoFiable as exc:
            raise HTTPException(409, str(exc))
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except LookupError as exc:
            raise HTTPException(404, str(exc))
        finally:
            ws.lock.release()

    # ------------------------------------------------------------- modalidades
    @app.get("/api/modalidad")
    def modalidad() -> dict[str, Any]:
        return MOD.describir(ws)

    @app.post("/api/modalidad")
    def cambiar_modalidad(body: ModalidadIn) -> dict[str, Any]:
        try:
            MOD.cambiar(ws, body.modalidad)
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        ws.audit.log("modalidad_cambiada", codigo=ws.modalidad)
        return MOD.describir(ws)

    @app.get("/api/trabajo")
    def trabajo() -> dict[str, Any]:
        """Lo que la persona necesita ver sin abrir archivos: modalidad, expediente en curso, relleno y acuse."""
        return MOD.trabajo(ws)

    @app.post("/api/auto/iniciar")
    def auto_iniciar(body: AutoIn) -> dict[str, Any]:
        try:
            MOD.iniciar_automatica(ws, body.mapping, body.filas, body.frase, body.delay_ms, body.form_key)
        except PermissionError as exc:
            raise HTTPException(403, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return ws.auto.publico()

    @app.get("/api/auto/estado")
    def auto_estado() -> dict[str, Any]:
        return ws.auto.publico()

    @app.post("/api/auto/detener")
    def auto_detener() -> dict[str, Any]:
        ws.auto.pedir_parada("detenida_por_la_persona")
        return ws.auto.publico()

    # ------------------------------------------------------- perfiles de formulario (E12)
    @app.get("/api/esquema-monitor")
    def esquema_monitor() -> dict[str, Any]:
        """E15 · Para el asistente de perfiles: qué datos de Monitor se pueden asignar a un campo (sin valores)."""
        from .. import esquema_monitor as EM
        from .. import puente_monitor as PM
        return {"datos": [{"ruta": k, "descripcion": v.get("descripcion", ""), "tipo": v.get("tipo"),
                           "codigos": list(v.get("codigos") or [])}
                          for k, v in sorted(EM.ESQUEMA.items())],
                "especiales": [{"ruta": PM.MANUAL, "descripcion": "lo escribe la persona en la ventana"},
                               {"ruta": PM.VACIO, "descripcion": "revisado: se deja vacío (solo campos opcionales)"}]}

    @app.get("/api/perfiles-formulario")
    def perfiles_formulario() -> list[dict[str, Any]]:
        return PF.listar(ws.settings)

    @app.post("/api/perfiles-formulario/importar")
    def perfil_importar(body: PF.ImportarIn) -> dict[str, Any]:
        r = PF.importar(ws.settings, body)
        ws.audit.log("perfil_formulario_importado", codigo=r["perfil"])
        return r

    @app.get("/api/perfiles-formulario/{nombre}")
    def perfil_detalle(nombre: str) -> dict[str, Any]:
        return PF.detalle(ws.settings, nombre)

    @app.post("/api/perfiles-formulario/{nombre}/credencial-verificacion")
    def perfil_credencial(nombre: str, body: dict) -> dict[str, Any]:
        """E15: la persona guarda en el puesto la credencial de la consulta de SOLO LECTURA del perfil (no se devuelve)."""
        from .. import verificacion_lectura as VL
        PF._ruta(ws.settings, nombre)
        try:
            VL.guardar_credencial(ws.settings.data_dir, nombre, str((body or {}).get("token") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        ws.audit.log("credencial_verificacion_guardada", codigo=nombre)
        return {"guardada": True}

    @app.post("/api/operaciones/{oid}/conciliar")
    def conciliar(oid: str, body: PF.ConciliarIn) -> dict[str, Any]:
        """E15: concilia una operación incierta con la consulta de solo lectura del perfil. Nunca reenvía."""
        r = PF.conciliar(ws, oid, body)
        ws.audit.log("operacion_conciliada", detail=oid, estado=r["estado"], codigo=r.get("motivo") or "")
        return r

    @app.get("/api/perfiles-formulario-archivados")
    def perfiles_archivados() -> list[dict[str, Any]]:
        return PF.archivados(ws.settings)

    @app.post("/api/perfiles-formulario/{nombre}/archivar")
    def perfil_archivar(nombre: str) -> dict[str, Any]:
        r = PF.archivar(ws.settings, nombre)
        ws.audit.log("perfil_formulario_archivado", codigo=nombre, estado=r["estado_al_archivar"])
        return r

    @app.delete("/api/perfiles-formulario/{nombre}")
    def perfil_eliminar(nombre: str) -> dict[str, Any]:
        r = PF.eliminar(ws.settings, nombre)
        ws.audit.log("perfil_formulario_eliminado", codigo=nombre)
        return r

    @app.post("/api/perfiles-formulario/{nombre}/correspondencias")
    def perfil_corregir(nombre: str, body: PF.CorrespondenciasIn) -> dict[str, Any]:
        r = PF.corregir(ws.settings, nombre, body)
        ws.audit.log("perfil_formulario_corregido", codigo=r["perfil"], count=len(body.campos) + len(body.quitar))
        return r

    @app.post("/api/perfiles-formulario/{nombre}/aprobar")
    def perfil_aprobar(nombre: str, body: PF.AprobarIn) -> dict[str, Any]:
        r = PF.aprobar(ws.settings, nombre, body)
        ws.audit.log("perfil_formulario_aprobado", codigo=r["perfil"])
        return r

    @app.post("/api/expediente/preparar")
    def expediente_preparar(body: PF.PrepararIn, request: Request) -> dict[str, Any]:
        if ws.auto.en_marcha:
            raise HTTPException(409, "Hay un lote automático en marcha: deténgalo antes de preparar un expediente.")
        r = PF.preparar(ws, body, rellenar)
        ws.audit.log("expediente_preparado", codigo=r["perfil"], ok=r["envio_permitido"], count=len(r["faltan"]))
        return r if con_valores(request) else dict(r, report=sin_valores(r["report"]))

    @app.post("/api/expediente/descartar")
    def expediente_descartar() -> dict[str, Any]:
        """Cancelar: se cierra la ventana del formulario y se olvidan los datos del expediente (no envía nada)."""
        if ws.auto.en_marcha:
            ws.auto.pedir_parada("detenida_por_la_persona")
        with ws.lock:
            ws.close(cerrar_sesion_ne=False)
            ws.descartar_datos()
        ws.audit.log("expediente_descartado")
        return {"descartado": True}

    @app.get("/api/screenshot")
    def screenshot(request: Request) -> FileResponse:
        if not con_valores(request):
            raise HTTPException(403, "La captura contiene datos personales: solo para la interfaz de este puesto.")
        if ws.session is None or not ws.session.loaded:
            raise HTTPException(400, "No hay página cargada.")
        # Se devuelve en memoria: la captura contiene datos personales y no se guarda en disco
        png = ws.worker.run(lambda: ws.session.page.screenshot(full_page=True))
        return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------- perfiles
    @app.get("/api/profiles")
    def profiles() -> list[dict[str, Any]]:
        return ws.profiles.list()

    @app.post("/api/profiles")
    def save_profile(body: ProfileIn) -> dict[str, Any]:
        if not ws.analysis:
            raise HTTPException(400, "Analice un formulario primero.")
        try:
            # E14: si el último relleno recorrió el formulario por etapas y llegó verificado al final, el recorrido
            # (firma y claves de cada etapa, sin valores) se guarda con el perfil para compararlo la próxima vez.
            ruta = (ws.ultimas_etapas or {}).get("ruta") if (ws.ultimas_etapas or {}).get("lista_para_envio") else None
            path = ws.profiles.save(body.name, ws.analysis, body.mapping, etapas=ruta)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        ws.audit.log("profile_saved", profile=body.name, fields=len(ws.analysis.all_fields))
        return {"saved": path.name}

    @app.get("/api/profiles/{name}")
    def load_profile(name: str) -> dict[str, Any]:
        try:
            prof = ws.profiles.load(name)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, f"Perfil no encontrado o no válido: {exc}")
        out: dict[str, Any] = {"profile": {k: prof[k] for k in ("name", "source_label", "saved_at")}}
        if ws.analysis:
            out.update(ProfileStore.reconcile(prof, ws.analysis))
        else:
            out["mapping"] = prof["mapping"]
        ws.audit.log("profile_loaded", profile=name)
        return out

    @app.get("/api/audit")
    def audit(limit: int = 100) -> list[dict[str, Any]]:
        return ws.audit.events[-limit:]

    @app.post("/api/close")
    def close() -> dict[str, bool]:
        with ws.lock:
            ws.close()
            ws.descartar_datos()  # los datos personales solo viven en memoria: se descartan
        return {"closed": True}

    return app


def main() -> None:
    import argparse
    import webbrowser

    import uvicorn

    ap = argparse.ArgumentParser(description="Interfaz local del conector de formularios")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true", help="no abrir el navegador automáticamente")
    args = ap.parse_args()
    app = create_app()
    ws = app.state.ws
    url = f"http://127.0.0.1:{args.port}/"
    # El testigo de la sesión va en el fragmento (#): no viaja en peticiones ni queda en registros del servidor.
    url_sesion = f"{url}#sesion={ws.sesion}"
    try:      # para un lanzador que abra el navegador por su cuenta (--no-open); carpeta de datos de esta cuenta
        p = Path(ws.settings.data_dir) / "interfaz_sesion.url"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(url_sesion, encoding="utf-8")
        os.chmod(p, 0o600)
    except OSError:
        pass
    if not args.no_open:
        threading.Timer(1.5, lambda: webbrowser.open(url_sesion)).start()
    print(f"Conector de formularios en {url}  (Ctrl+C para salir)")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
