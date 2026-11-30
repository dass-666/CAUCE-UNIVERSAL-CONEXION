"""Revisión de seguridad · credenciales de la API local de Forms y URL del perfil dentro de la aprobación.

A) Reimportar un perfil aprobado cambiando SOLO la URL lo deja sin aprobar y `preparar` se niega (antes abría la
   dirección nueva con los datos del expediente).
B) Lo que cambia estado exige el testigo de la interfaz; el secreto de Monitor vale solo para sus rutas; Forms
   demuestra su identidad a Monitor con un reto.
Portal propio de laboratorio (127.0.0.1) y datos ficticios."""
from __future__ import annotations

import hashlib
import hmac
import json
import os

import httpx
import pytest

from cauce_form_connector.web import credenciales as CR
from lab_portal.servidor import ServidorPortal
from test_perfiles_e12 import _expediente, _importar_corregir_aprobar, _perfil, portal, puesto  # noqa: F401  (fixtures)

T = 90
SECRETO = "secreto-de-laboratorio-0123456789"
CAMBIAN_ESTADO = [
    ("/api/perfiles-formulario/importar", {"perfil": {}}),
    ("/api/perfiles-formulario/tramite_lab/aprobar", {"aprobado_por": "rev_nadie", "confirmar": "tramite_lab"}),
    ("/api/perfiles-formulario/tramite_lab/correspondencias", {"campos": {}}),
    ("/api/submit", {"phrase": "ENVIAR"}),
    ("/api/modalidad", {"modalidad": "manual"}),
    ("/api/auto/iniciar", {"mapping": {}, "filas": [0], "frase": "INICIAR AUTOMATICA"}),
    ("/api/auto/detener", {}),
    ("/api/analyze", {"mode": "html", "html": "<form></form>", "engine": "static"}),
    ("/api/fill", {"mapping": {}}),
    ("/api/mapping/propose", {}),
    ("/api/profiles", {"name": "x", "mapping": {}}),
    ("/api/operaciones/op_x/verificar", {}),
    ("/api/expediente/descartar", {}),
    ("/api/close", {}),
]


@pytest.fixture(autouse=True)
def _sin_secreto_previo(monkeypatch):
    monkeypatch.delenv(CR.VARIABLE, raising=False)
    monkeypatch.delenv(CR.VARIABLE_ARCHIVO, raising=False)
    CR._olvidar()
    yield
    CR._olvidar()


@pytest.fixture()
def api(tmp_path, monkeypatch):
    """Devuelve una función que arranca la API real (uvicorn en 127.0.0.1), opcionalmente con el secreto de Monitor."""
    from servidor_app import servir
    for k, v in (("CAUCE_FORMS_DATA_DIR", "forms"), ("CAUCE_AUDIT_PATH", "audit.jsonl"), ("CAUCE_PROFILES_DIR", "perfiles"),
                 ("CAUCE_FORMULARIOS_DIR", "formularios"), ("CAUCE_ALLOWED_HOSTS_FILE", "allowed_hosts.json")):
        monkeypatch.setenv(k, str(tmp_path / v))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    abiertos = []

    def crear(secreto=None, archivo=False):
        if secreto and archivo:
            (tmp_path / "secreto.txt").write_text(secreto + "\n", "utf-8")
            monkeypatch.setenv(CR.VARIABLE_ARCHIVO, str(tmp_path / "secreto.txt"))
        elif secreto:
            monkeypatch.setenv(CR.VARIABLE, secreto)
        from cauce_form_connector.web import app as web
        app = web.create_app()
        ctx = servir(app)
        abiertos.append((app, ctx))
        return app.state.ws, ctx.__enter__()
    yield crear
    for app, ctx in abiertos:
        app.state.ws.close()
        ctx.__exit__(None, None, None)


# ------------------------------------------------------------------ B · testigo de la interfaz
def test_lo_que_cambia_estado_exige_el_testigo_de_la_interfaz(api, sin_testigo, tmp_path):
    ws, base = api()
    with sin_testigo():                                   # otro proceso del mismo equipo, sin credencial
        for ruta, cuerpo in CAMBIAN_ESTADO:
            r = httpx.post(base + ruta, json=cuerpo)
            assert r.status_code == 401, (ruta, r.status_code, r.text)
            assert httpx.post(base + ruta, json=cuerpo, headers={"X-Cauce-Sesion": "otro"}).status_code == 403, ruta
        r = httpx.post(base + "/api/data", files={"file": ("f.json", b"[]", "application/json")})
        assert r.status_code == 401
        assert httpx.get(base + "/api/audit").status_code == 401
        assert httpx.get(base + "/api/screenshot").status_code == 403
        for ruta in ("/api/status", "/api/diagnostico", "/api/trabajo", "/api/modalidad", "/api/perfiles-formulario",
                     "/api/operaciones"):                 # lecturas de estado, sin valores: como hasta ahora
            assert httpx.get(base + ruta).status_code == 200, ruta
    assert ws.modalidad == "supervisada" and ws.rows == [] and ws.analysis is None      # nada cambió
    assert not list((tmp_path / "formularios").glob("*.json"))
    # con el testigo (la interfaz) sí
    h = {"X-Cauce-Sesion": ws.sesion}
    assert httpx.post(base + "/api/modalidad", json={"modalidad": "manual"}, headers=h).status_code == 200
    assert httpx.get(base + "/api/audit", headers=h).status_code == 200
    r = httpx.post(base + "/api/analyze", json={"mode": "html", "html": "<form><input name=a></form>", "engine": "static"},
                   headers=h)
    assert r.status_code == 200, r.text


def test_la_interfaz_web_envia_el_testigo_en_todas_sus_llamadas():
    """`static/app.js` solo habla con la API por `api()` (que añade X-Cauce-Sesion) o pidiendo la captura con él."""
    import re
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "cauce_form_connector" / "web" / "static" / "app.js").read_text("utf-8")
    llamadas = re.findall(r"fetch\(([^)]*)\)", js)
    assert llamadas and all("X-Cauce-Sesion" in c or c.strip() == "path, opts" for c in llamadas), llamadas
    assert 'opts.headers = Object.assign({}, opts.headers || {}, { "X-Cauce-Sesion": SESION })' in js
    html = (Path(__file__).resolve().parents[1] / "cauce_form_connector" / "web" / "static" / "index.html").read_text("utf-8")
    assert "fetch(" not in html and "XMLHttpRequest" not in html + js         # no hay otra vía hacia la API


# ------------------------------------------------------------------ B · canal de Monitor
def test_sin_secreto_las_rutas_de_monitor_siguen_como_en_e13(api, sin_testigo):
    ws, base = api()
    assert ws is not None
    with sin_testigo():
        assert httpx.get(base + "/api/modalidad").status_code == 200
        assert httpx.get(base + "/api/operaciones?referencia=EXP-0001").status_code == 200
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "no_existe", "expediente": {}})
        assert r.status_code == 404                        # pasa la puerta (y no encuentra el perfil)
        r = httpx.get(base + "/api/modalidad", headers={"X-Cauce-Reto": "n" * 32})
        assert "x-cauce-prueba" not in r.headers           # sin secreto no hay prueba de identidad


@pytest.mark.parametrize("archivo", [False, True])
def test_secreto_de_monitor_solo_abre_sus_rutas(api, sin_testigo, tmp_path, archivo):
    ws, base = api(SECRETO, archivo=archivo)
    assert CR.VARIABLE not in os.environ and CR.VARIABLE_ARCHIVO not in os.environ     # retirado del entorno
    m, s = {"X-Cauce-Monitor": SECRETO}, {"X-Cauce-Sesion": ws.sesion}
    lecturas = ("/api/perfiles-formulario", "/api/perfiles-formulario/no_existe", "/api/modalidad",
                "/api/operaciones?referencia=EXP-0001")
    with sin_testigo():
        for ruta in lecturas:
            assert httpx.get(base + ruta).status_code == 401, ruta
            assert httpx.get(base + ruta, headers={"X-Cauce-Monitor": SECRETO + "x"}).status_code == 403, ruta
            assert httpx.get(base + ruta, headers=m).status_code in (200, 404), ruta
            assert httpx.get(base + ruta, headers=s).status_code in (200, 404), ruta
        cuerpo = {"perfil": "no_existe", "expediente": {}}
        assert httpx.post(base + "/api/expediente/preparar", json=cuerpo).status_code == 401
        assert httpx.post(base + "/api/expediente/preparar", json=cuerpo, headers={"X-Cauce-Monitor": "malo"}).status_code == 403
        assert httpx.post(base + "/api/expediente/preparar", json=cuerpo, headers=m).status_code == 404
        assert httpx.post(base + "/api/expediente/preparar", json=cuerpo, headers=s).status_code == 404
        # E15: confirmar desde la Cola de Monitor, solo el expediente preparado (aquí no hay ninguno: 409, nunca envía)
        env = {"referencia": "EXP-0001", "frase": "ENVIAR"}
        assert httpx.post(base + "/api/expediente/enviar", json=env).status_code == 401
        assert httpx.post(base + "/api/expediente/enviar", json=env, headers={"X-Cauce-Monitor": "malo"}).status_code == 403
        assert httpx.post(base + "/api/expediente/enviar", json=env, headers=m).status_code == 409
        # el secreto de Monitor NO autoriza nada más
        for ruta, cuerpo in CAMBIAN_ESTADO:
            assert httpx.post(base + ruta, json=cuerpo, headers=m).status_code == 403, ruta
        assert httpx.get(base + "/api/audit", headers=m).status_code == 403
        assert httpx.get(base + "/api/screenshot", headers=m).status_code == 403
        # prueba de identidad de Forms hacia Monitor
        reto = "Reto_de-Monitor_0123456789abcdef"
        esperada = hmac.new(SECRETO.encode(), reto.encode(), hashlib.sha256).hexdigest()
        r = httpx.get(base + "/api/modalidad", headers={**m, "X-Cauce-Reto": reto})
        assert r.status_code == 200 and r.headers["x-cauce-prueba"] == esperada
        r = httpx.post(base + "/api/expediente/preparar", json=cuerpo, headers={"X-Cauce-Reto": reto})
        assert r.status_code == 401 and r.headers["x-cauce-prueba"] == esperada     # también al rechazar
        for malo in ("corto", "con espacios en el reto 0123456789", "ñ" * 20, "a" * 129):
            r = httpx.get(base + "/api/modalidad", headers={**m, "X-Cauce-Reto": malo.encode("utf-8")})
            assert "x-cauce-prueba" not in r.headers, malo
        assert "x-cauce-prueba" not in httpx.get(base + "/", headers={"X-Cauce-Reto": reto}).headers
    assert ws.modalidad == "supervisada"
    assert httpx.post(base + "/api/modalidad", json={"modalidad": "manual"}, headers=s).status_code == 200   # deja auditoría
    assert (tmp_path / "audit.jsonl").exists()
    # el secreto no queda en Settings, ni en la auditoría, ni en lo que devuelve la API
    from cauce_form_connector.settings import Settings
    assert SECRETO not in repr(Settings()) and SECRETO not in repr(ws.settings)
    visibles = "".join(httpx.get(base + r, headers=s).text for r in ("/api/audit", "/api/status", "/api/diagnostico",
                                                                    "/api/trabajo", "/api/modalidad"))
    assert SECRETO not in visibles
    def leer(p):
        try:
            return p.read_text("utf-8", "replace")
        except OSError:                                    # archivo de bloqueo del registro, en uso por la API
            return ""
    en_disco = "".join(leer(p) for p in tmp_path.rglob("*") if p.is_file() and p.name != "secreto.txt")
    assert SECRETO not in en_disco


def test_secreto_mal_configurado_no_arranca_la_api(monkeypatch, tmp_path):
    monkeypatch.setenv(CR.VARIABLE, "corto")
    with pytest.raises(CR.SecretoNoValido):
        CR.secreto_monitor()
    assert CR.VARIABLE not in os.environ
    monkeypatch.setenv(CR.VARIABLE_ARCHIVO, str(tmp_path / "no_existe.txt"))
    with pytest.raises(CR.SecretoNoValido):
        CR.secreto_monitor()
    assert CR.secreto_monitor() is None


def test_decidir_tabla_de_rutas():
    s, m = "sesion-de-la-interfaz-000000", SECRETO.encode()
    d = lambda metodo, ruta, cab, secreto=m: CR.decidir(metodo, ruta, cab, s, secreto)   # noqa: E731
    assert d("GET", "/", {}) is None and d("GET", "/static/app.js", {}) is None
    assert d("GET", "/api/status", {}) is None
    assert d("POST", "/api/submit", {}) == 401 and d("POST", "/api/submit", {"x-cauce-monitor": SECRETO}) == 403
    assert d("POST", "/api/submit", {"x-cauce-sesion": s}) is None
    assert d("DELETE", "/api/lo-que-sea", {}) == 401 and d("PUT", "/api/lo-que-sea", {}) == 401
    assert d("POST", "/api/perfiles-formulario/importar", {"x-cauce-monitor": SECRETO}) == 403
    assert d("POST", "/api/perfiles-formulario/p/aprobar", {"x-cauce-monitor": SECRETO}) == 403
    assert d("GET", "/api/perfiles-formulario/p", {"x-cauce-monitor": SECRETO}) is None
    assert d("GET", "/api/perfiles-formulario/p/aprobar", {"x-cauce-monitor": SECRETO}) is None   # GET: no es de Monitor ni cambia estado
    assert d("POST", "/api/expediente/preparar", {}, None) is None            # sin secreto: compatibilidad E13
    assert d("POST", "/api/expediente/preparar", {"x-cauce-monitor": SECRETO}, None) is None
    assert d("POST", "/api/submit", {}, None) == 401                          # el testigo, en todo caso


# ------------------------------------------------------------------ A · la URL del perfil dentro de la aprobación
@pytest.mark.browser
def test_reimportar_con_otra_url_deja_el_perfil_sin_aprobar_y_no_se_prepara(puesto, portal, tmp_path):   # noqa: F811
    ws, base = puesto
    ajeno = ServidorPortal().iniciar()                    # «otra dirección»: otro puerto local, mismo formulario
    try:
        _importar_corregir_aprobar(base, portal.url + "/tramite")
        aprobado = json.loads((tmp_path / "formularios" / "tramite_lab.json").read_text("utf-8"))
        assert aprobado["campos_expediente"]["correo"] == "correo"
        # el MISMO perfil, cambiando solo la URL
        r = httpx.post(base + "/api/perfiles-formulario/importar",
                       json={"perfil": dict(aprobado, url=ajeno.url + "/tramite"), "reemplazar": True}, timeout=T)
        assert r.status_code == 200, r.text
        assert r.json()["estado"] == "requiere_nueva_aprobacion" and r.json()["url"] == ajeno.url + "/tramite"
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(41),
                                                                "delay_ms": 0}, timeout=T)
        assert r.status_code == 409 and "no está aprobado" in r.text
        assert ajeno.portal.tokens == set()               # la dirección nueva ni se abrió
        # lo mismo cambiando solo el formulario_id
        r = httpx.post(base + "/api/perfiles-formulario/importar",
                       json={"perfil": dict(aprobado, formulario_id="frm_otro"), "reemplazar": True}, timeout=T)
        assert r.json()["estado"] == "requiere_nueva_aprobacion"
        # devolver el archivo a lo aprobado lo deja aprobado otra vez, y se prepara contra la dirección aprobada
        r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": aprobado, "reemplazar": True}, timeout=T)
        assert r.json()["estado"] == "aprobado"
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(41),
                                                                "delay_ms": 0}, timeout=T)
        assert r.status_code == 200 and r.json()["envio_permitido"], r.text
        assert ajeno.portal.tokens == set() and len(portal.portal.tokens) >= 1
    finally:
        ajeno.detener()


@pytest.mark.browser
def test_aprobacion_con_la_huella_antigua_exige_aprobar_de_nuevo(puesto, portal, tmp_path):   # noqa: F811
    """Un perfil aprobado antes de este cambio (huella `c_`, sin URL) falla cerrado: sin excepción, sin preparar."""
    ws, base = puesto
    _importar_corregir_aprobar(base, portal.url + "/tramite")
    cfg = json.loads((tmp_path / "formularios" / "tramite_lab.json").read_text("utf-8"))
    canon = json.dumps({k: cfg.get(k) or {} for k in ("campos_formulario", "campos_expediente", "equivalencias",
                                                       "formatos_fecha")}, ensure_ascii=False, sort_keys=True)
    ruta = tmp_path / "formularios" / ".aprobaciones" / "tramite_lab.json"
    nueva = json.loads(ruta.read_text("utf-8"))
    assert nueva["huella"].startswith("c2_") and nueva["url"] == portal.url + "/tramite"
    ruta.write_text(json.dumps({"huella": "c_" + hashlib.sha256(canon.encode("utf-8")).hexdigest(),
                                "perfil_sha256": nueva["perfil_sha256"], "aprobado_por": "rev_lab"}), "utf-8")
    r = httpx.get(base + "/api/perfiles-formulario")
    assert r.status_code == 200 and r.json()[0]["estado"] == "requiere_nueva_aprobacion"
    assert httpx.get(base + "/api/perfiles-formulario/tramite_lab").json()["estado"] == "requiere_nueva_aprobacion"
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(42)}, timeout=T)
    assert r.status_code == 409
    # aprobar de nuevo en la interfaz lo resuelve
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "tramite_lab"}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado"
