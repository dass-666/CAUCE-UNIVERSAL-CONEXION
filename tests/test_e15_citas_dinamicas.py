"""E15 · Lo aprendido con Easy!Appointments, en general (sitio de citas FICTICIO servido en 127.0.0.1):
- ventana informativa que tapa el formulario: se cierra; una que pide contraseña: se detiene;
- etapas dinámicas (la siguiente aparece con retraso) y una etapa sin campos que exige elegir en la página;
- consultas POST de lectura (horas disponibles) aprobadas en el perfil: salen; el envío final nunca;
- obligatorios por asterisco, clase y aria-required, y por validación dinámica;
- nombre y apellidos separados (sin dividir si es ambiguo);
- archivar un perfil aprobado conservando su historial.
"""
from __future__ import annotations

import http.server
import json
import threading

import httpx
import pytest

from cauce_form_connector import esquema_monitor as EM
from cauce_form_connector import puente_monitor as P
from cauce_form_connector.html_analyzer import analyze_html

T = 120

PAGINA = """<!doctype html><html><head><meta charset="utf-8"><title>Citas ficticias</title>
<style>.paso{padding:10px} .modal{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:1000}
.caja{background:#fff;margin:80px auto;width:420px;padding:20px}</style></head><body>
__AVISO__
<div id="paso1" class="paso"><h2>Fecha y hora</h2>
  <select id="servicio" style="display:none"><option value="7" selected>Alta</option></select><select id="zona" style="display:none"><option value="Europe/Madrid" selected>Madrid</option></select>
  <div id="dias"><span class="dia sel" aria-label="1 de diciembre de 2026">1</span><span class="dia off" aria-label="2 de diciembre de 2026">2</span></div>
  <div id="horas"></div><button type="button" id="sig1">Siguiente</button></div>
<div id="paso2" class="paso" style="display:none"><h2>Sus datos</h2>
  <label for="nom">Nombre *</label><input id="nom" class="form-control required">
  <label for="ape">Apellidos *</label><input id="ape" class="form-control required">
  <label for="mail">Correo electrónico <span class="text-danger">*</span></label><input id="mail">
  <label for="tel">Teléfono</label><input id="tel" aria-required="true">
  <label for="notas">Notas</label><textarea id="notas"></textarea>
  <button type="button" id="sig2">Siguiente</button></div>
<div id="paso3" class="paso" style="display:none"><h2>Confirmación</h2><p id="resumen"></p>
  <button type="button" id="confirmar">Confirmar</button></div>
<script>
let hora = null;
const $ = (i) => document.getElementById(i);
const aviso = $("aviso"); if (aviso) $("cerrar").onclick = () => { aviso.classList.remove("show"); aviso.style.display = "none"; };
fetch("/consulta/horas", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"})
  .then((r) => r.json()).then((h) => { h.forEach((x) => { const b = document.createElement("button"); b.type = "button";
    b.textContent = x; if (x === h[0]) b.className = "hora-elegida"; b.onclick = () => { hora = x; }; $("horas").appendChild(b); }); hora = h[0]; }).catch(() => {});
$("sig1").onclick = () => { if (!hora) return; $("paso1").style.display = "none"; setTimeout(() => { $("paso2").style.display = "block"; }, 400); };
$("sig2").onclick = () => {
  let mal = false;
  for (const i of ["nom", "ape", "mail", "tel"]) { const e = $(i); if (!e.value) { e.setAttribute("aria-invalid", "true"); e.classList.add("is-invalid"); mal = true; } }
  if (mal) return;
  $("paso2").style.display = "none"; $("resumen").textContent = hora; $("paso3").style.display = "block"; };
$("confirmar").onclick = () => fetch("/registrar", {method: "POST", body: "{}"});
</script></body></html>"""

AVISOS = {
    "informativa": '<div id="aviso" class="modal show" role="dialog"><div class="caja"><h3>Demostración</h3>'
                   '<p>Instalación pública de prueba. Usuario: demo · Password: demo</p>'
                   '<button type="button" id="cerrar">Continuar</button></div></div>',
    "acceso": '<div id="aviso" class="modal show" role="dialog"><div class="caja"><h3>Iniciar sesión</h3>'
              '<input id="u" placeholder="usuario"><input id="pw" type="password"><button type="button" id="cerrar">Entrar</button></div></div>',
    "ninguna": "",
}


class Sitio:
    def __init__(self, aviso="informativa", horas=("09:00", "09:30"), boton="Confirmar"):
        self.boton = boton
        self.citas, self.consultas_api, self.registrar_crea = [], [], True
        self.registro = None
        self.contador = {"horas": 0, "registrar": 0, "otra": 0}
        self.horas = list(horas)
        yo = self

        class H(http.server.BaseHTTPRequestHandler):
            def _json(self, d):
                b = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):  # noqa: N802
                if self.path.startswith("/api/citas"):
                    yo.consultas_api.append((self.command, self.headers.get("Authorization")))
                    if self.headers.get("Authorization") != "Bearer token-lectura":
                        self.send_response(401)
                        self.end_headers()
                        return
                    from urllib.parse import parse_qs, urlsplit
                    q = parse_qs(urlsplit(self.path).query).get("q", [""])[0]
                    return self._json([c for c in yo.citas if c["customer"]["email"] == q])
                b = PAGINA.replace("__AVISO__", AVISOS[yo.aviso]).replace(">Confirmar<", f">{yo.boton}<").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path.startswith("/consulta/horas"):
                    yo.contador["horas"] += 1
                    return self._json(yo.horas)
                if self.path.startswith("/otra"):
                    yo.contador["otra"] += 1
                    return self._json({"ok": True})
                yo.contador["registrar"] += 1
                if yo.registrar_crea:
                    yo.citas.append(dict(yo.registro) if yo.registro else {"id": 41 + len(yo.citas), "book": "2099-01-01 10:00:00",
                                     "customer": {"email": "ana@example.test"}})
                return self._json({"ok": True})

            def log_message(self, *a):
                pass

        self.aviso = aviso
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/"

    def cerrar(self):
        self.srv.shutdown()


@pytest.fixture()
def sitio():
    s = Sitio()
    yield s
    s.cerrar()


@pytest.fixture()
def puesto(tmp_path, monkeypatch):
    from servidor_app import servir
    for k, v in (("CAUCE_FORMS_DATA_DIR", "forms"), ("CAUCE_AUDIT_PATH", "audit.jsonl"), ("CAUCE_PROFILES_DIR", "perfiles"),
                 ("CAUCE_FORMULARIOS_DIR", "formularios"), ("CAUCE_ALLOWED_HOSTS_FILE", "allowed_hosts.json")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    monkeypatch.delenv("CAUCE_FORMS_AUTOMATICA", raising=False)
    from cauce_form_connector.web import app as web
    app = web.create_app()
    ctx = servir(app)
    base = ctx.__enter__()
    yield app.state.ws, base
    app.state.ws.close()
    ctx.__exit__(None, None, None)


def _perfil(url, consultas=None, nombre="citas_ficticias"):
    p = {"version": 1, "formulario_id": "frm_" + nombre, "perfil": nombre, "nombre": "citas", "url": url,
         "campos_formulario": {"nombres": "sin_form::nom", "apellidos": "sin_form::ape", "correo": "sin_form::mail",
                               "telefono": "sin_form::tel", "notas": "sin_form::notas"},
         "campos_expediente": {"nombres": "nombres", "apellidos": "apellidos", "correo": "correo", "telefono": "telefono",
                               "notas": "@vacio"},
         "_borrador": {"estado": "pendiente_revision"}}
    if consultas is not None:
        p["consultas_lectura"] = consultas
    return p


EXP = {"nombre": "Ana García", "fecha_nacimiento": "1990-01-01", "telefono": "5500000001", "correo": "ana@example.test",
       "tipo_tramite": "alta", "operacion": "nueva", "region": "R1", "sucursal": "S1", "modo": "POR_HORARIO"}


def _aprobar(base, perfil):
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": perfil, "reemplazar": True}, timeout=T)
    assert r.status_code == 200, r.text
    r = httpx.post(base + f"/api/perfiles-formulario/{perfil['perfil']}/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": perfil["perfil"]}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado", r.text


def _preparar(base, nombre="citas_ficticias", exp=EXP):
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": nombre, "expediente": exp, "por_etapas": True,
                                                           "solo_verificar": True, "delay_ms": 0}, timeout=T)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------------------------- sin navegador
def test_obligatorios_por_asterisco_clase_y_aria():
    a = analyze_html(PAGINA.replace("__AVISO__", ""))
    # el análisis estático no ejecuta el detector del navegador: se comprueba con el del navegador más abajo
    assert {f.id for f in a.all_fields} >= {"nom", "ape", "mail", "tel"}


def test_nombre_y_apellidos_sin_dividir_lo_ambiguo():
    assert EM.partir_nombre("Ana García") == ("Ana", "García")
    for ambiguo in ("María José García López", "Juan de la Cruz", "Ana", "J. Pérez", "Luis del Río"):
        assert EM.partir_nombre(ambiguo) is None, ambiguo
    cfg = {"campos_formulario": {"n": "a", "ap": "b"}, "campos_expediente": {"n": "nombres", "ap": "apellidos"}}
    assert P.extraer_campos({"nombre": "Ana García"}, cfg)[0] == {"n": "Ana", "ap": "García"}
    motivos = {}
    v, faltan = P.extraer_campos({"nombre": "María José García López"}, cfg, motivos=motivos)
    assert v == {} and faltan == ["n", "ap"] and "ambigüedad" in motivos["n"]
    # si el expediente los trae separados, se usan tal cual
    v, _ = P.extraer_campos({"nombre": "María José García López", "nombres": "María José", "apellidos": "García López"}, cfg)
    assert v == {"n": "María José", "ap": "García López"}


# ------------------------------------------------------------------------------------- navegador
@pytest.mark.browser
def test_analisis_ve_ventana_consultas_y_obligatorios(puesto, sitio):
    ws, base = puesto
    r = httpx.post(base + "/api/analyze", json={"mode": "url", "url": sitio.url}, timeout=T).json()["analysis"]
    assert r["ventana"]["tipo"] == "informativa" and r["ventana"]["boton"] == "continuar"
    assert r["escrituras_vistas"] == ["/consulta/horas"]
    campos = {f["id"]: f for form in r["forms"] for f in form["fields"]}
    assert campos["nom"]["obligatorio_por"] == "clase" and campos["mail"]["obligatorio_por"] == "asterisco"
    assert campos["tel"]["required"] is True and campos["notas"]["obligatorio_por"] == ""
    assert not campos["nom"]["required"]                       # la firma no cambia: `required` sigue siendo el atributo


@pytest.mark.browser
def test_recorrido_completo_con_ventana_y_consulta_aprobada(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, ["/consulta/horas"]))
    d = _preparar(base)
    et = d["etapas"]
    assert et["lista_para_envio"] is True, et["veredicto"]
    assert et["veredicto"]["motivo"] == "LISTO_PARA_ENVIAR" and len(et["ruta"]) == 3
    assert any(e.get("ventanas_cerradas") for e in et["etapas"])
    assert sitio.contador["horas"] >= 1 and sitio.contador["registrar"] == 0     # nunca se confirma
    assert d["envio_permitido"] is False and d["solo_verificacion"] is True
    assert ws.session.consultas_permitidas >= 1


@pytest.mark.browser
def test_sin_horas_la_etapa_pide_elegir(puesto):
    ws, base = puesto
    s = Sitio(horas=())
    try:
        _aprobar(base, _perfil(s.url, ["/consulta/horas"]))
        d = _preparar(base)
        assert d["etapas"]["veredicto"]["motivo"] == "ELEGIR_EN_LA_PAGINA"
        assert s.contador["registrar"] == 0
    finally:
        s.cerrar()


@pytest.mark.browser
def test_consulta_aprobada_no_cuenta_como_envio_con_el_envio_armado(puesto, sitio):
    """Con el envío ARMADO (modalidad supervisada), una consulta POST aprobada no se registra como envío de la persona;
    cualquier otra escritura al sitio sí (protección contra duplicados intacta)."""
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, ["/consulta/horas"]))
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP,
                                                           "por_etapas": True, "delay_ms": 0}, timeout=T)
    assert r.status_code == 200 and r.json()["envio_permitido"] is True, r.text
    antes = len(httpx.get(base + "/api/operaciones").json()["operaciones"])
    ws.worker.run(lambda: ws.session.page.evaluate("fetch(\"/consulta/horas\", {method: \"POST\", body: \"{}\"}).then((r) => r.status)"))
    assert len(httpx.get(base + "/api/operaciones").json()["operaciones"]) == antes
    ws.worker.run(lambda: ws.session.page.evaluate("fetch(\"/otra\", {method: \"POST\", body: \"{}\"}).then((r) => r.status).catch(() => 0)"))
    ops = httpx.get(base + "/api/operaciones").json()["operaciones"]
    assert len(ops) == antes + 1 and ops[0]["estado"] == "incierta"
    assert sitio.contador["registrar"] == 0


@pytest.mark.browser
def test_validacion_dinamica_marca_obligatorios(puesto, sitio):
    ws, base = puesto
    p = _perfil(sitio.url, ["/consulta/horas"])
    p["campos_expediente"]["telefono"] = "@vacio"              # el teléfono se deja vacío: la página lo exige
    _aprobar(base, p)
    d = _preparar(base)
    v = d["etapas"]["veredicto"]
    assert v["motivo"] in ("ERROR_DE_VALIDACION", "CAMPO_OBLIGATORIO_SIN_DATO"), v
    assert sitio.contador["registrar"] == 0


@pytest.mark.browser
def test_ventana_de_acceso_detiene(puesto):
    ws, base = puesto
    s = Sitio("acceso")
    try:
        _aprobar(base, _perfil(s.url, ["/consulta/horas"]))
        d = _preparar(base)
        assert d["etapas"]["veredicto"]["motivo"] == "CAPTCHA_O_CONTROL_DE_SEGURIDAD"
        assert d["etapas"]["etapas"][0]["rellenados"] == 0 and s.contador["registrar"] == 0
    finally:
        s.cerrar()


@pytest.mark.browser
def test_consulta_que_parece_envio_no_se_admite(puesto, sitio):
    ws, base = puesto
    r = httpx.post(base + "/api/perfiles-formulario/importar",
                   json={"perfil": _perfil(sitio.url, ["/index.php/booking/register"])}, timeout=T)
    assert r.status_code == 400 and "envío" in r.text


@pytest.mark.browser
def test_archivar_conserva_historial_y_exige_nueva_aprobacion(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, ["/consulta/horas"]))
    r = httpx.post(base + "/api/perfiles-formulario/citas_ficticias/archivar", timeout=T)
    assert r.status_code == 200 and r.json()["estado_al_archivar"] == "aprobado", r.text
    assert set(r.json()["conservado"]) == {"perfil", "aprobacion", "perfil_aprobado"}
    assert httpx.get(base + "/api/perfiles-formulario").json() == []
    arch = httpx.get(base + "/api/perfiles-formulario-archivados").json()
    assert arch[0]["archivo"] == "citas_ficticias" and arch[0]["aprobado_por"] == "rev_lab"
    # ya no se prepara; y volver a importarlo con el mismo nombre NO hereda la aprobación
    assert httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP},
                      timeout=T).status_code == 404
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(sitio.url, ["/consulta/horas"])},
                   timeout=T)
    assert r.json()["estado"] != "aprobado"


def test_captcha_solo_por_texto_visible():
    """Las traducciones incrustadas en un script («verify you are human») no son un CAPTCHA; el texto visible sí."""
    assert not analyze_html('<form><input name="a"></form><script>var t = {"x": "verify you are human"};</script>').safety.blocked
    assert analyze_html('<form><input name="a"></form><p>Verify you are human</p>').safety.blocked


@pytest.mark.browser
@pytest.mark.parametrize("boton", ["Confirm", "Book appointment"])
def test_boton_de_envio_en_ingles(puesto, boton):
    ws, base = puesto
    s = Sitio(boton=boton)
    try:
        _aprobar(base, _perfil(s.url, ["/consulta/horas"]))
        d = _preparar(base)
        assert d["etapas"]["veredicto"]["motivo"] == "LISTO_PARA_ENVIAR", d["etapas"]["veredicto"]
        assert s.contador["registrar"] == 0
    finally:
        s.cerrar()

@pytest.mark.browser
def test_confirmacion_supervisada_con_boton_de_javascript_y_sin_duplicado(puesto, sitio):
    """ENVIAR pulsa el ÚNICO botón de envío visible aunque no sea type=submit; el resultado queda registrado y el mismo
    expediente no se puede volver a enviar (protección contra duplicados)."""
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, ["/consulta/horas"]))
    httpx.post(base + "/api/modalidad", json={"modalidad": "supervisada"}, timeout=T)
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP,
                                                           "por_etapas": True, "delay_ms": 0}, timeout=T)
    assert r.json()["envio_permitido"] is True, r.text
    e = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert e.status_code == 200, e.text
    assert sitio.contador["registrar"] == 1
    ops = httpx.get(base + "/api/operaciones").json()["operaciones"]
    assert ops and ops[0]["estado"] in ("incierta", "confirmada")
    # el mismo expediente otra vez: no sale un segundo envío
    httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP,
                                                       "por_etapas": True, "delay_ms": 0}, timeout=T)
    e2 = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert e2.status_code in (403, 409) and sitio.contador["registrar"] == 1, e2.text


def _perfil_verificable(url):
    p = _perfil(url, ["/consulta/horas"])
    p["verificacion"] = {"url": "/api/citas", "parametro": "q", "dato": "correo", "campo_dato": "customer.email",
                         "campo_id": "id", "campo_alta": "book", "prefijo_folio": "CITA"}
    return p


def _enviar_supervisado(base):
    httpx.post(base + "/api/modalidad", json={"modalidad": "supervisada"}, timeout=T)
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP,
                                                           "por_etapas": True, "delay_ms": 0}, timeout=T)
    assert r.json()["envio_permitido"] is True, r.text
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).status_code == 200
    return next(o for o in httpx.get(base + "/api/operaciones").json()["operaciones"] if o["perfil"] == "citas_ficticias")


@pytest.mark.browser
def test_conciliar_por_consulta_de_solo_lectura_sin_reenviar(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil_verificable(sitio.url))
    op = _enviar_supervisado(base)
    assert op["estado"] == "incierta" and sitio.contador["registrar"] == 1
    # sin credencial no se consulta
    r = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "citas_ficticias", "expediente": EXP}, timeout=T)
    assert r.status_code == 409 and "credencial" in r.text
    assert httpx.post(base + "/api/perfiles-formulario/citas_ficticias/credencial-verificacion",
                      json={"token": "token-lectura"}, timeout=T).json() == {"guardada": True}
    # otro expediente: no se concilia
    otro = dict(EXP, correo="otra@example.test")
    r = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "citas_ficticias", "expediente": otro}, timeout=T)
    assert r.status_code == 409 and "no es el de la operación" in r.text
    r = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "citas_ficticias", "expediente": EXP}, timeout=T)
    assert r.status_code == 200 and r.json()["cambio"] is True and r.json()["folio"] == "CITA-41", r.text
    assert all(m == "GET" for m, _ in sitio.consultas_api)                    # solo lectura
    assert sitio.contador["registrar"] == 1                                    # nada reenviado
    # confirmada: el mismo expediente tampoco se vuelve a enviar
    httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP,
                                                       "por_etapas": True, "delay_ms": 0}, timeout=T)
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).status_code in (403, 409)
    assert sitio.contador["registrar"] == 1


@pytest.mark.browser
def test_sin_constancia_sigue_incierta(puesto, sitio):
    ws, base = puesto
    sitio.registrar_crea = False                       # el sitio «no guardó» la cita
    _aprobar(base, _perfil_verificable(sitio.url))
    op = _enviar_supervisado(base)
    httpx.post(base + "/api/perfiles-formulario/citas_ficticias/credencial-verificacion", json={"token": "token-lectura"}, timeout=T)
    r = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "citas_ficticias", "expediente": EXP}, timeout=T)
    assert r.json()["cambio"] is False and r.json()["motivo"] == "sin_constancia" and r.json()["estado"] == "incierta"

# ------------------------------------------------------------------------------------- E15 · comparación reforzada
_REG = {"id": 41, "book": "2099-01-01 10:00:00", "serviceId": 7, "start": "2026-12-01 10:00:00",
        "customer": {"email": "ana@example.test", "first_name": "Ana", "last_name": "García", "phone_number": "+52 55 0000 0001"},
        "provider": {"timezone": "Europe/Madrid"}}
_COMPARAR = {"nombres": "customer.first_name", "apellidos": "customer.last_name", "telefono": "customer.phone_number",
             "servicio": {"campo": "serviceId", "pagina": "#servicio"},
             "cita": {"campo": "start", "zona_campo": "provider.timezone", "pagina_fecha": ".dia.sel@aria-label",
                      "pagina_hora": ".hora-elegida", "pagina_zona": "#zona"}}
_ESP = {"nombres": "Ana", "apellidos": "Garcia", "telefono": "5500000001"}


def test_comparar_identidad_servicio_fecha_y_hora():
    from cauce_form_connector import verificacion_lectura as VL
    assert VL.fecha_iso("December 1, 2026") == VL.fecha_iso("1 de diciembre de 2026") == "2026-12-01"
    assert VL.hora_24("2:00 pm") == "14:00" and VL.hora_24("12:15 a.m.") == "00:15" and VL.hora_24("x") is None
    cita = {"servicio": "7", "fecha": "2026-12-01", "hora": "10:00", "zona": "Europe/Madrid"}
    r = VL.comparar_registro(_REG, _COMPARAR, _ESP, cita)
    assert r["discrepancias"] == [] and set(r["comprobado"]) == {"identidad", "telefono", "servicio", "fecha", "hora"}
    # la página en otra zona: 03:00 en Ciudad de México = 10:00 en Madrid
    r = VL.comparar_registro(_REG, _COMPARAR, _ESP, dict(cita, hora="03:00", zona="America/Mexico_City"))
    assert r["discrepancias"] == []
    for cambio, falla in ((dict(cita, servicio="9"), ["servicio"]), (dict(cita, hora="10:30"), ["hora"]),
                          (dict(cita, fecha="2026-12-02"), ["fecha"])):
        assert VL.comparar_registro(_REG, _COMPARAR, _ESP, cambio)["discrepancias"] == falla
    assert VL.comparar_registro(_REG, _COMPARAR, dict(_ESP, apellidos="Otra"), cita)["discrepancias"] == ["identidad"]
    assert VL.comparar_registro(_REG, _COMPARAR, dict(_ESP, telefono="5599999999"), cita)["discrepancias"] == ["telefono"]
    # sin dato en un lado: «no disponible», ni confirma ni contradice
    r = VL.comparar_registro({**_REG, "customer": {"email": "ana@example.test"}}, _COMPARAR, _ESP, None)
    # E16: lo que NOSOTROS enviamos (identidad, teléfono) y el registro no trae es un dato AUSENTE en el servidor
    assert r["discrepancias"] == [] and set(r["no_disponible"]) == {"servicio", "fecha", "hora"}
    assert set(r["ausentes"]) == {"identidad", "telefono"}


def _conciliar_con(puesto, sitio, cambios):
    ws, base = puesto
    p = _perfil_verificable(sitio.url)
    p["verificacion"]["comparar"] = _COMPARAR
    _aprobar(base, p)
    sitio.registro = {**_REG, **cambios}
    op = _enviar_supervisado(base)
    assert op["cita"] == {"servicio": "7", "fecha": "2026-12-01", "hora": "09:00", "zona": "Europe/Madrid"}, op
    httpx.post(base + "/api/perfiles-formulario/citas_ficticias/credencial-verificacion", json={"token": "token-lectura"}, timeout=T)
    r = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "citas_ficticias", "expediente": EXP},
                   timeout=T)
    assert r.status_code == 200, r.text
    return r.json(), base


@pytest.mark.browser
def test_conciliar_confirma_solo_si_todo_coincide(puesto, sitio):
    r, _ = _conciliar_con(puesto, sitio, {"start": "2026-12-01 09:00:00"})
    assert r["cambio"] is True and set(r["comprobado"]) >= {"identidad", "servicio", "fecha", "hora"}, r


@pytest.mark.browser
def test_conciliar_con_discrepancia_sigue_incierta(puesto, sitio):
    r, base = _conciliar_con(puesto, sitio, {"start": "2026-12-01 09:00:00", "serviceId": 9})
    assert r["cambio"] is False and r["motivo"] == "discrepancia" and r["discrepancias"] == ["servicio"], r
    op = next(o for o in httpx.get(base + "/api/operaciones").json()["operaciones"] if o["perfil"] == "citas_ficticias")
    assert op["estado"] == "incierta" and op["conciliacion"]["discrepancias"] == ["servicio"]

@pytest.mark.browser
def test_referencia_de_monitor_enlaza_sin_escribirse(puesto, sitio):
    """La referencia que manda Monitor identifica la operación (conciliación desde Monitor) y no se escribe en la página."""
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, ["/consulta/horas"]))
    httpx.post(base + "/api/modalidad", json={"modalidad": "supervisada"}, timeout=T)
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "citas_ficticias", "expediente": EXP, "referencia": "EXP-30119901",
                                                           "por_etapas": True, "delay_ms": 0}, timeout=T)
    assert r.json()["envio_permitido"] is True, r.text
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).status_code == 200
    ops = httpx.get(base + "/api/operaciones?referencia=EXP-30119901").json()["operaciones"]
    assert len(ops) == 1 and ops[0]["referencia"] == "EXP-30119901"
    assert "EXP-30119901" not in ws.worker.run(lambda: ws.session.page.content())