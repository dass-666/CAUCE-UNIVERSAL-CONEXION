"""E16 · Aplicaciones web dinámicas (lo aprendido con TastyIgniter, en general; sitio FICTICIO en 127.0.0.1):
- las condiciones de la reservación (fecha, hora, personas) viven en la sesión y la página solo las MUESTRA: se leen al
  preparar, se exigen iguales a las pedidas, se vuelven a comprobar en cada etapa y antes de ENVIAR;
- preparar sobre la página ya abierta (sesión con la fecha elegida por la persona) sin volver a abrir la dirección;
- solo el formulario del perfil: un boletín del pie no se rellena ni detiene el recorrido;
- el prefijo telefónico (código de país) no es el teléfono;
- conciliación con fecha y hora en campos SEPARADOS y número de personas (API de solo lectura, JSON:API).
"""
from __future__ import annotations

import http.server
import json
import threading
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from cauce_form_connector import contexto_reserva as CX
from cauce_form_connector import verificacion_lectura as VL
from cauce_form_connector.matcher import es_prefijo_telefonico, field_concept
from cauce_form_connector.models import FieldDescriptor, FieldOption

T = 120

PAGINA = """<!doctype html><html><head><meta charset="utf-8"><title>Reservas ficticias</title></head><body>
<main><div class="resumen">
  <div><h5 class="text-muted">Number of guests</h5><h4>3 people</h4></div>
  <div><h5 class="text-muted">Date</h5><h4 id="fecha">03 Dec 2026</h4></div>
  <div><h5 class="text-muted">Time</h5><h4>09:05 am</h4></div></div>
<form id="booking-form" action="/reservar" method="post">
  <label for="firstName">First Name</label><input id="firstName" name="first_name" required>
  <label for="lastName">Last Name</label><input id="lastName" name="last_name" required>
  <label for="email">Email Address</label><input id="email" name="email" type="text" required>
  <label for="cc">Telephone country code</label><select id="cc" name="cc"><option value="1">United States+1</option>
    <option value="52" selected>Mexico+52</option><option value="44">United Kingdom+44</option><option value="34">Spain+34</option>
    <option value="57">Colombia+57</option></select>
  <label for="tel">Telephone</label><input id="tel" name="telephone" required>
  <button type="submit">Complete Reservation</button>
</form></main>
<footer><p>Subscribe to our newsletter</p><form id="subscribeForm" action="/boletin" method="post">
  <input type="email" name="email" placeholder="Email"><button type="submit">Subscribe</button></form></footer>
</body></html>"""


class Sitio:
    def __init__(self):
        self.reservas, self.post = [], {"reservar": 0, "boletin": 0}
        yo = self

        class H(http.server.BaseHTTPRequestHandler):
            def _env(self, code, ctype, b):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):  # noqa: N802
                if self.path.startswith("/api/reservations"):
                    if self.headers.get("Authorization") != "Bearer token-lectura":
                        return self._env(401, "application/json", b"{}")
                    q = parse_qs(urlsplit(self.path).query).get("search", [""])[0]
                    d = [r for r in yo.reservas if r["attributes"]["email"] == q]
                    return self._env(200, "application/json", json.dumps({"data": d}).encode())
                return self._env(200, "text/html; charset=utf-8", PAGINA.encode("utf-8"))

            def do_POST(self):  # noqa: N802
                datos = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
                if self.path.startswith("/boletin"):
                    yo.post["boletin"] += 1
                else:
                    yo.post["reservar"] += 1
                    yo.reservas.append({"id": str(len(yo.reservas) + 1), "type": "reservations", "attributes": {
                        "email": datos.get("email", [""])[0], "first_name": datos.get("first_name", [""])[0],
                        "last_name": datos.get("last_name", [""])[0], "telephone": datos.get("telephone", [""])[0],
                        "reserve_date": "2026-12-03", "reserve_time": "09:05:00", "guest_num": 3,
                        "created_at": "2099-01-01T00:00:00.000000Z"}})
                return self._env(200, "text/html; charset=utf-8", b"<p>Gracias</p>")

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.url = self.base + "/default/reservation?step=booking"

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


CONTEXTO = {"fecha": "rotulo:Date", "hora": "rotulo:Time", "personas": "rotulo:Number of guests"}
VERIF = {"url": "/api/reservations", "parametro": "search", "dato": "correo", "campo_dato": "attributes.email",
         "campo_alta": "attributes.created_at", "prefijo_folio": "TI",
         "comparar": {"nombres": "attributes.first_name", "apellidos": "attributes.last_name",
                      "telefono": "attributes.telephone", "personas": "attributes.guest_num",
                      "cita": {"campo_fecha": "attributes.reserve_date", "campo_hora": "attributes.reserve_time"}}}
EXP = {"nombre": "Rosa Ficticia", "fecha_nacimiento": "1985-06-07", "telefono": "5550000088",
       "correo": "rosa.ficticia@example.test", "tipo_tramite": "alta", "operacion": "nueva", "region": "R1",
       "sucursal": "S1", "modo": "POR_HORARIO"}


def _perfil(url, contexto=CONTEXTO, verif=None):
    p = {"version": 1, "formulario_id": "frm_reserva_dinamica", "perfil": "reserva_dinamica", "nombre": "reserva", "url": url,
         "campos_formulario": {"nombres": "booking-form::first_name", "apellidos": "booking-form::last_name",
                               "correo": "booking-form::email", "prefijo": "booking-form::cc",
                               "telefono": "booking-form::telephone"},
         "campos_expediente": {"nombres": "nombres", "apellidos": "apellidos", "correo": "correo", "prefijo": "@vacio",
                               "telefono": "telefono"}}
    if contexto:
        p["contexto"] = contexto
    if verif:
        p["verificacion"] = verif
    return p


def _aprobar(base, perfil):
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": perfil, "reemplazar": True}, timeout=T)
    assert r.status_code == 200, r.text
    r = httpx.post(base + f"/api/perfiles-formulario/{perfil['perfil']}/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": perfil["perfil"]}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado", r.text


def _preparar(base, **extra):
    return httpx.post(base + "/api/expediente/preparar", json={"perfil": "reserva_dinamica", "expediente": EXP,
                                                              "delay_ms": 0, **extra}, timeout=T)


def _valor(ws, sel):
    return ws.worker.run(lambda: ws.session.page.eval_on_selector(sel, "e => e.value"))


# ------------------------------------------------------------------------------------- sin navegador
def test_fechas_con_mes_abreviado_y_contiguo():
    assert VL.fecha_iso("03 Dec 2026") == "2026-12-03"
    assert VL.fecha_iso("mar. 3 dic. 2026") == "2026-12-03"         # «mar» es martes: cuenta el mes junto al día
    assert VL.fecha_iso("Thursday, 3rd December 2026 at 00:00 am") == "2026-12-03"
    assert VL.fecha_iso("December 1, 2026") == "2026-12-01"
    assert VL.fecha_iso("1 de diciembre de 2026") == "2026-12-01"
    assert CX.normalizar("personas", "3 people") == "3" and CX.normalizar("hora", "09:05 am") == "09:05"


def test_prefijo_telefonico_no_es_el_telefono():
    pref = FieldDescriptor(key="f::cc", selector="#cc", tag="select", type="select", label="Telephone country code")
    lista = FieldDescriptor(key="f::x", selector="#x", tag="input", type="custom-select", label="Telephone",
                            options=[FieldOption(str(i), f"País {i}+{i}") for i in range(1, 9)])
    tel = FieldDescriptor(key="f::t", selector="#t", tag="input", type="tel", label="Telephone")
    assert es_prefijo_telefonico(pref) and es_prefijo_telefonico(lista) and not es_prefijo_telefonico(tel)
    assert field_concept(pref)[0] == "prefijo_telefono" and field_concept(tel)[0] == "telefono"


def test_conciliacion_fecha_y_hora_separadas_y_personas():
    VL.validar(VERIF)
    reg = {"attributes": {"first_name": "Rosa", "last_name": "Ficticia", "telephone": "+52 5550000088",
                          "reserve_date": "2026-12-03", "reserve_time": "09:05:00", "guest_num": 3}}
    esperado = {"nombres": "Rosa", "apellidos": "Ficticia", "telefono": "5550000088"}
    r = VL.comparar_registro(reg, VERIF["comparar"], esperado, {"fecha": "2026-12-03", "hora": "09:05", "personas": "3"})
    assert set(r["comprobado"]) == {"identidad", "telefono", "fecha", "hora", "personas"} and not r["discrepancias"]
    r = VL.comparar_registro(reg, VERIF["comparar"], esperado, {"fecha": "2026-12-04", "hora": "09:05", "personas": "2"})
    assert set(r["discrepancias"]) == {"fecha", "personas"}
    malo = json.loads(json.dumps(VERIF))
    malo["comparar"]["cita"] = {"campo_fecha": "attributes.reserve_date"}      # sin la hora: no se admite
    with pytest.raises(VL.VerificacionInvalida):
        VL.validar(malo)
    with pytest.raises(CX.ContextoInvalido):
        CX.validar({"color": "rotulo:Color"})


# ------------------------------------------------------------------------------------- navegador
@pytest.mark.browser
def test_asistente_propone_condiciones_de_la_reservacion(puesto, sitio):
    ws, base = puesto
    assert httpx.post(base + "/api/analyze", json={"mode": "url", "url": sitio.url}, timeout=T).status_code == 200
    p = httpx.post(base + "/api/contexto/proponer", timeout=T).json()["propuesta"]
    assert p["fecha"]["spec"] == "rotulo:Date" and p["hora"]["spec"] == "rotulo:Time"
    assert p["personas"]["spec"] == "rotulo:Number of guests"


@pytest.mark.browser
def test_prepara_solo_el_formulario_del_perfil_y_lee_el_contexto(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url))
    r = _preparar(base, solo_verificar=True, por_etapas=True)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["contexto"] == {"fecha": "2026-12-03", "hora": "09:05", "personas": "3"}
    assert d["formulario"] == "booking-form"
    assert d["etapas"]["veredicto"]["motivo"] == "LISTO_PARA_ENVIAR", d["etapas"]["veredicto"]
    assert all(c.startswith("booking-form::") for e in d["etapas"]["etapas"] for c in e["campos"])
    assert _valor(ws, "#subscribeForm input") == "" and _valor(ws, "#cc") == "52"
    assert sitio.post == {"reservar": 0, "boletin": 0}


@pytest.mark.browser
def test_fecha_distinta_de_la_pedida_no_rellena(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url))
    r = _preparar(base, contexto_esperado={"fecha": "2026-12-07", "personas": 3})
    assert r.status_code == 409, r.text
    det = json.loads(r.json()["detail"])
    assert det["motivo"] == "CONTEXTO_DISTINTO" and det["dimensiones"] == ["fecha"]
    assert _valor(ws, "#firstName") == ""
    # la fecha_solicitada del expediente también cuenta
    r = _preparar(base, expediente=dict(EXP, fecha_solicitada="2026-12-09"))
    assert r.status_code == 409 and "CONTEXTO_DISTINTO" in r.text


@pytest.mark.browser
def test_continuar_en_la_pagina_abierta_conserva_la_sesion(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url))
    # la persona abre la página y elige otra fecha en la ventana (la sesión la guarda; la dirección no)
    httpx.post(base + "/api/analyze", json={"mode": "url", "url": sitio.url}, timeout=T)
    ws.worker.run(lambda: ws.session.page.evaluate("document.getElementById('fecha').textContent = '04 Dec 2026'"))
    r = _preparar(base, continuar_en_pagina=True, contexto_esperado={"fecha": "2026-12-04"}, solo_verificar=True)
    assert r.status_code == 200, r.text
    assert r.json()["contexto"]["fecha"] == "2026-12-04" and _valor(ws, "#firstName") == "Rosa"
    # abrir otra vez la dirección perdería la elección: la fecha ya no es la pedida y no se rellena
    r = _preparar(base, contexto_esperado={"fecha": "2026-12-04"}, solo_verificar=True)
    assert r.status_code == 409 and "CONTEXTO_DISTINTO" in r.text


@pytest.mark.browser
def test_contexto_cambiado_antes_de_enviar_no_envia_y_luego_concilia(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, verif=VERIF))
    r = _preparar(base, por_etapas=True)
    assert r.status_code == 200 and r.json()["envio_permitido"] is True, r.text
    ws.worker.run(lambda: ws.session.page.evaluate("document.getElementById('fecha').textContent = '05 Dec 2026'"))
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert r.status_code == 403 and "cambió" in r.text and sitio.post["reservar"] == 0
    # preparado de nuevo y sin cambios: un envío, con las condiciones guardadas para conciliar
    r = _preparar(base, por_etapas=True)
    assert r.status_code == 200 and r.json()["envio_permitido"] is True, r.text
    op = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).json()["operacion"]
    assert sitio.post == {"reservar": 1, "boletin": 0}
    assert op["estado"] == "incierta"
    assert ws.registro.get(op["id"])["cita"] == {"fecha": "2026-12-03", "hora": "09:05", "personas": "3"}
    httpx.post(base + "/api/perfiles-formulario/reserva_dinamica/credencial-verificacion", json={"token": "token-lectura"},
               timeout=T).raise_for_status()
    c = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "reserva_dinamica", "expediente": EXP},
                   timeout=T).json()
    assert c["estado"] == "confirmada" and c["folio"] == "TI-1", c
    assert {"fecha", "hora", "personas", "identidad"} <= set(c["comprobado"])


# ------------------------------------------------------------------------------------- pendientes E16
TEL = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<form id="f" action="/x" method="post">
  <label for="nom">First Name</label><input id="nom" name="first_name">
  <label for="tel">Telephone</label>
  <div class="iti"><div class="iti__selected-dial-code">+52</div>
    <input id="tel" type="text" data-hidden-input-id="tel-oculto" autocomplete="off"></div>
  <input type="hidden" id="tel-oculto"><div class="text-danger" id="aviso"></div>
  <button type="submit">Complete</button></form>
<script>
const VALIDO = __VALIDO__;
document.getElementById("tel").addEventListener("keyup", (e) => {
  const v = e.target.value.replace(/\\D/g, "");
  if (VALIDO && v.length === 10) { document.getElementById("tel-oculto").value = "+52" + v; document.getElementById("aviso").textContent = ""; }
  else document.getElementById("aviso").textContent = "Invalid number";
});
</script></body></html>"""


class SitioTel:
    def __init__(self, valido: bool):
        html = TEL.replace("__VALIDO__", "true" if valido else "false").encode()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/reserva"

    def cerrar(self):
        self.srv.shutdown()


@pytest.mark.browser
@pytest.mark.parametrize("valido", [True, False])
def test_telefono_internacional_visible_y_valor_que_recibe_el_portal(puesto, valido):
    ws, base = puesto
    s = SitioTel(valido)
    try:
        p = {"version": 1, "formulario_id": "frm_tel", "perfil": "tel", "nombre": "tel", "url": s.url,
             "campos_formulario": {"nombres": "f::first_name", "telefono": "f::tel"},
             "campos_expediente": {"nombres": "nombres", "telefono": "telefono"}}
        _aprobar(base, p)
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tel", "expediente": EXP, "delay_ms": 0}, timeout=T)
        assert r.status_code == 200, r.text
        d = r.json()
        tel = next(x for x in d["report"]["results"] if x["field_key"] == "f::tel")
        assert _valor(ws, "#tel") == "5550000088"                      # el campo visible quedó bien en los dos casos
        if valido:
            assert tel["status"] == "ok" and d["envio_permitido"] is True
        else:
            # el componente no lo aceptó: el portal recibiría el teléfono vacío → diferencia y sin envío
            assert tel["status"] == "diferente" and "Invalid number" in tel["detail"], tel
            assert d["envio_permitido"] is False
            assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).status_code == 403
    finally:
        s.cerrar()


def test_dato_enviado_que_no_consta_en_el_servidor_no_verifica_del_todo():
    reg = {"attributes": {"first_name": "Rosa", "last_name": "Ficticia", "telephone": "",
                          "reserve_date": "2026-12-03", "reserve_time": "09:05:00", "guest_num": 3}}
    r = VL.comparar_registro(reg, VERIF["comparar"], {"nombres": "Rosa", "apellidos": "Ficticia", "telefono": "5550000088"},
                             {"fecha": "2026-12-03", "hora": "09:05", "personas": "3"})
    assert r["ausentes"] == ["telefono"] and not r["discrepancias"]
    # sin dato de nuestro lado no es un dato ausente: no confirma ni contradice
    r = VL.comparar_registro(reg, VERIF["comparar"], {"nombres": "Rosa", "apellidos": "Ficticia"},
                             {"fecha": "2026-12-03", "hora": "09:05", "personas": "3"})
    assert r["ausentes"] == [] and "telefono" in r["no_disponible"]


@pytest.mark.browser
def test_conciliacion_con_dato_ausente_sigue_incierta(puesto, sitio):
    ws, base = puesto
    _aprobar(base, _perfil(sitio.url, verif=VERIF))
    r = _preparar(base, por_etapas=True)
    assert r.status_code == 200 and r.json()["envio_permitido"] is True, r.text
    op = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).json()["operacion"]
    sitio.reservas[-1]["attributes"]["telephone"] = ""                 # el servidor no guardó el teléfono
    httpx.post(base + "/api/perfiles-formulario/reserva_dinamica/credencial-verificacion", json={"token": "token-lectura"},
               timeout=T).raise_for_status()
    c = httpx.post(base + f"/api/operaciones/{op['id']}/conciliar", json={"perfil": "reserva_dinamica", "expediente": EXP},
                   timeout=T).json()
    assert c["estado"] == "incierta" and c["motivo"] == "dato_ausente_en_servidor" and c["ausentes"] == ["telefono"], c
    assert c["folio_candidato"] == "TI-1"
    assert ws.registro.get(op["id"])["conciliacion"]["ausentes"] == ["telefono"]
    # el duplicado sigue bloqueado
    _preparar(base, por_etapas=True)
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).status_code == 409
