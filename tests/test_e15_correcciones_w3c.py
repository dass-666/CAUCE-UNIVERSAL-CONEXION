"""E15 · Correcciones tras la primera evaluación externa (validator.w3.org).

- Una sola regla de análisis público (la de Monitor): https + robots.txt; con el puesto aislado lo responde el proxy.
- Rellenar, aprobar y operar siguen exigiendo el dominio registrado.
- Elegir entre todos los formularios (los ocultos, marcados) y destino de envío restringido: aviso y bloqueo al aprobar.
- Rótulos de radios sin la leyenda de un bloque ajeno; textos nuevos.
- Un fallo de red transitorio se reintenta una vez; 401/403/429 detienen sin reintentar.
- Eliminar borradores no aprobados (los aprobados, no).
Todo local (127.0.0.1) y sin datos reales.
"""
from __future__ import annotations

import base64
import http.server
import json
import threading
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from cauce_form_connector import lectura_publica as LP
from cauce_form_connector import proxy_salida as PX
from cauce_form_connector.html_analyzer import analyze_html
from cauce_form_connector.url_policy import UrlNotAllowed, UrlPolicy

T = 90

PAGINA = """<!doctype html><html><head><title>dos formularios</title>
<style>.oculta{display:none}</style></head><body>
<fieldset><legend>More Options</legend>
<form id="visible" method="post" action="/enviar">
  <label for="dir">Dirección</label><input id="dir" name="dir">
  <select name="cod"><option>a</option><option>b</option></select>
  <input type="checkbox" id="v" name="v"><label for="v">Verbose</label>
  <input type="radio" name="group" id="g0" value="0" checked><label for="g0">List Messages Sequentially</label>
  <input type="radio" name="group" id="g1" value="1"><label for="g1">Group Error Messages by Type</label>
  <input type="submit" value="Check">
</form></fieldset>
<div class="oculta"><form id="pestana" method="post" action="https://externo.example/check">
  <textarea name="fragmento"></textarea>
  <fieldset><legend>Tipo de envío</legend>
    <input type="radio" name="modo" id="m0" value="0"><label for="m0">Completo</label>
    <input type="radio" name="modo" id="m1" value="1"><label for="m1">Fragmento</label></fieldset>
  <input type="submit" value="Check">
</form></div>
<form id="externo" method="post" action="https://externo.example/check">
  <label for="e">Externo</label><input id="e" name="e"><input type="submit" value="Ir">
</form>
</body></html>"""


class _Sitio(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/prohibido"):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"<html><body>prohibido</body></html>")
            return
        cuerpo = PAGINA.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *a):
        pass


@pytest.fixture()
def sitio():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Sitio)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


# ------------------------------------------------------------------------------------- regla única de análisis
def test_analisis_publico_misma_regla_que_monitor(monkeypatch):
    pol = UrlPolicy(allowed_hosts={"registrado.example"})
    assert pol.check_analisis("http://127.0.0.1:9370/tramite")[1] == "local"
    assert pol.check_analisis("https://registrado.example/f")[1] == "registrado"
    pedidas = []
    monkeypatch.setattr(LP, "comprobar", lambda url, conceder=False: (pedidas.append((url, conceder)) or (True, "ok")))
    assert pol.check_analisis("https://validator.w3.org/") == ("https://validator.w3.org/", "lectura_publica")
    assert pedidas == [("https://validator.w3.org/", True)]           # con el puesto aislado: concede el túnel
    monkeypatch.setattr(LP, "comprobar", lambda url, conceder=False: (False, "validator.w3.org no admite lectura "
                                                                            "automática de esa dirección (robots.txt)"))
    with pytest.raises(UrlNotAllowed, match="robots.txt"):
        pol.check_analisis("https://validator.w3.org/nu/")
    # operar (rellenar, aprobar) sigue exigiendo el registro, con el texto nuevo
    with pytest.raises(UrlNotAllowed, match="Estado de Cauce → Dominios autorizados"):
        pol.check("https://validator.w3.org/", True)
    # en lectura pública, la navegación queda en el mismo host por https
    g = pol.guard_analisis("https://validator.w3.org/", "lectura_publica")
    assert g("https://validator.w3.org/x") and not g("https://otro.example/") and not g("http://validator.w3.org/")


def test_comprobar_lo_responde_el_proxy_del_puesto(monkeypatch):
    """Con el puesto aislado, Forms no sale a la red: pregunta al proxy de Monitor con su credencial."""
    vistas = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            vistas.append((self.path, self.headers.get("Proxy-Authorization")))
            q = parse_qs(urlsplit(self.path).query)
            cuerpo = json.dumps({"admite": q["url"][0].endswith("/"), "motivo": "robots.txt"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv(PX.VARIABLE_URL, f"http://127.0.0.1:{srv.server_address[1]}")
        PX._olvidar()
        PX.fijar_clave("clave-de-prueba")
        monkeypatch.setattr(LP, "_robots_directo", lambda url: pytest.fail("sin red propia en el puesto aislado"))
        assert LP.comprobar("https://validator.w3.org/", conceder=True)[0] is True
        assert LP.comprobar("https://validator.w3.org/nu")[0] is False
        assert vistas[0][0].startswith("http://cauce-lectura.invalid/comprobar?")
        assert "conceder=1" in vistas[0][0] and "conceder=0" in vistas[1][0]
        assert vistas[0][1] == "Basic " + base64.b64encode(b"cauce:clave-de-prueba").decode()
        assert LP.comprobar("http://validator.w3.org/")[0] is False          # sin https, ni se pregunta
        assert len(vistas) == 2
    finally:
        PX._olvidar()
        srv.shutdown()


def test_destino_de_envio_restringido(monkeypatch):
    registrado = lambda h: h == "registrado.example"  # noqa: E731
    assert LP.destino_restringido("http://127.0.0.1:9370/enviar", registrado) == ""
    assert "no está registrado" in LP.destino_restringido("https://validator.w3.org/check", registrado)
    monkeypatch.setattr(LP, "comprobar", lambda url, conceder=False: (False, "no admite lectura automática (robots.txt)"))
    m = LP.destino_restringido("https://registrado.example/check", registrado)
    assert "registrado.example/check" in m and "robots.txt" in m


# ------------------------------------------------------------------------------------- rótulos de radios
def test_radios_sin_la_leyenda_de_un_bloque_ajeno():
    a = analyze_html(PAGINA)
    por = {f.name: f for f in a.all_fields if f.type == "radio"}
    assert por["group"].label == "Elegir: List Messages Sequentially / Group Error Messages by Type"
    assert por["modo"].label == "Tipo de envío"          # fieldset solo con ese grupo: su leyenda sí es la pregunta


# ------------------------------------------------------------------------------------- navegador
pytestmark_browser = pytest.mark.browser


@pytest.mark.browser
def test_formularios_ocultos_destino_y_reintento(sitio, monkeypatch):
    from cauce_form_connector import page_inspector as PI
    s = PI.BrowserSession()
    try:
        s.open_url(sitio + "/", UrlPolicy().guard(False))
        a = s.inspect()
        forms = {f.key: f for f in a.forms}
        assert forms["visible"].visible is True and forms["pestana"].visible is False
        assert forms["visible"].action_url == sitio + "/enviar"
        assert forms["externo"].action_url == "https://externo.example/check"
        assert next(f for f in forms["visible"].fields if f.name == "group").label.startswith("Elegir: List Messages")
        # 403: se detiene sin reintentar
        llamadas = []
        original = s._new_context
        monkeypatch.setattr(s, "_new_context", lambda **k: (llamadas.append(1), original(**k))[1])
        with pytest.raises(PI.AccesoRestringido, match="403"):
            s.open_url(sitio + "/prohibido", UrlPolicy().guard(False))
        assert len(llamadas) == 1
        # fallo transitorio de red: un reintento y sigue
        llamadas.clear()
        fallos = ["net::ERR_NETWORK_CHANGED at " + sitio]

        def ctx(**k):
            llamadas.append(1)
            original(**k)
            if fallos:
                real = s.page.goto

                def goto(*a, **kw):
                    s.page.goto = real
                    raise RuntimeError("Page.goto: " + fallos.pop())
                s.page.goto = goto
        monkeypatch.setattr(PI, "REINTENTO_S", 0.05)
        monkeypatch.setattr(s, "_new_context", ctx)
        s.open_url(sitio + "/", UrlPolicy().guard(False))
        assert len(llamadas) == 2 and s.loaded
        # una decisión (navegación bloqueada) no se reintenta
        llamadas.clear()
        with pytest.raises(Exception):
            s.open_url(sitio + "/", lambda u: False)
        assert len(llamadas) == 1
    finally:
        s.close()


@pytest.fixture()
def puesto(tmp_path, monkeypatch):
    from servidor_app import servir
    monkeypatch.setenv("CAUCE_FORMS_DATA_DIR", str(tmp_path / "forms"))
    monkeypatch.setenv("CAUCE_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("CAUCE_PROFILES_DIR", str(tmp_path / "perfiles"))
    monkeypatch.setenv("CAUCE_FORMULARIOS_DIR", str(tmp_path / "formularios"))
    monkeypatch.setenv("CAUCE_ALLOWED_HOSTS_FILE", str(tmp_path / "allowed_hosts.json"))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    monkeypatch.delenv("CAUCE_FORMS_AUTOMATICA", raising=False)
    from cauce_form_connector.web import app as web
    app = web.create_app()
    ctx = servir(app)
    base = ctx.__enter__()
    yield app.state.ws, base
    app.state.ws.close()
    ctx.__exit__(None, None, None)


def _perfil(url, campos):
    return {"version": 1, "formulario_id": "frm_prueba_w3c", "perfil": "prueba_w3c", "nombre": "prueba", "url": url,
            "campos_formulario": campos, "campos_expediente": {k: "@vacio" for k in campos},
            "_borrador": {"estado": "pendiente_revision"}}


@pytest.mark.browser
def test_api_destino_restringido_bloquea_aprobar_y_borradores(puesto, sitio):
    ws, base = puesto
    r = httpx.post(base + "/api/analyze", json={"mode": "url", "url": sitio + "/"}, timeout=T)
    assert r.status_code == 200, r.text
    forms = {f["key"]: f for f in r.json()["analysis"]["forms"]}
    assert forms["pestana"]["visible"] is False and forms["visible"]["visible"] is True
    assert forms["visible"]["destino_restringido"] == ""
    assert "no está registrado" in forms["externo"]["destino_restringido"]
    # perfil sobre el formulario de destino externo: se guarda como borrador, pero NO se aprueba
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(sitio + "/", {"e": "externo::e"})},
                   timeout=T)
    assert r.status_code == 200, r.text
    r = httpx.post(base + "/api/perfiles-formulario/prueba_w3c/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "prueba_w3c"}, timeout=T)
    assert r.status_code == 409 and "Destino de envío restringido" in r.text
    # el borrador no aprobado se elimina desde la interfaz
    r = httpx.delete(base + "/api/perfiles-formulario/prueba_w3c", timeout=T)
    assert r.status_code == 200 and r.json() == {"eliminado": "prueba_w3c"}
    assert httpx.get(base + "/api/perfiles-formulario").json() == []
    # un perfil aprobado no se elimina
    r = httpx.post(base + "/api/perfiles-formulario/importar",
                   json={"perfil": _perfil(sitio + "/", {"dir": "visible::dir"})}, timeout=T)
    assert r.status_code == 200, r.text
    r = httpx.post(base + "/api/perfiles-formulario/prueba_w3c/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "prueba_w3c"}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado", r.text
    r = httpx.delete(base + "/api/perfiles-formulario/prueba_w3c", timeout=T)
    assert r.status_code == 409 and "aprobado" in r.text
    # 403 del sitio: detenido (409), sin reintento
    r = httpx.post(base + "/api/analyze", json={"mode": "url", "url": sitio + "/prohibido"}, timeout=T)
    assert r.status_code == 409 and "403" in r.text


@pytest.mark.browser
def test_pagina_publica_se_analiza_pero_no_se_rellena(puesto, sitio, monkeypatch):
    ws, base = puesto
    from cauce_form_connector.url_policy import UrlPolicy as UP
    # simula una página pública externa servida por el sitio local (la regla la decide check_analisis)
    monkeypatch.setattr(UP, "check_analisis", lambda self, url: (sitio + "/", "lectura_publica"))
    monkeypatch.setattr(UP, "guard_analisis", lambda self, url, modo: (lambda u: True))
    r = httpx.post(base + "/api/analyze", json={"mode": "url", "url": "https://publica.example/"}, timeout=T)
    assert r.status_code == 200, r.text
    assert any("página pública" in w for w in r.json()["analysis"]["warnings"])
    assert ws.session.solo_lectura_red is True                       # ninguna escritura sale hacia el sitio
    ws.rows = [{"dir": "x"}]
    r = httpx.post(base + "/api/fill", json={"mapping": {"visible::dir": "dir"}, "row_index": 0}, timeout=T)
    assert r.status_code == 409 and "solo lectura" in r.text
