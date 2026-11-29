"""E13 · Aislamiento de Forms (lado de Forms): temporales y perfil de Chromium propios y borrados (también tras un
cierre inesperado), valores solo para la interfaz que tiene el testigo de sesión, ninguna fuga entre expedientes
consecutivos, nada personal en disco tras el trabajo, y comprobación de la cuenta del sistema.

Portal propio de laboratorio y datos FICTICIOS. No prueba: otra cuenta real de Windows ni sus ACL (eso lo verifica la
sonda de Monitor en la MSI; aquí `comprobar-cuenta` se prueba con permisos POSIX).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from cauce_form_connector import temporales
from cauce_form_connector.settings import Settings

from test_perfiles_e12 import _expediente, _importar_corregir_aprobar, portal, puesto  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
T = 90


def _settings(tmp_path) -> Settings:
    s = Settings()
    s.data_dir = str(tmp_path / "forms")
    s.profiles_dir = str(tmp_path / "perfiles")
    s.formularios_dir = str(tmp_path / "formularios")
    s.audit_path = str(tmp_path / "logs" / "audit.jsonl")
    return s


def _matar_arbol(p: subprocess.Popen) -> None:
    """Terminación forzada del proceso y de todos sus hijos (Chromium), sin cierre ordenado."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    else:
        os.killpg(p.pid, signal.SIGKILL)
    p.wait(15)


# ------------------------------------------------------------------ temporales y cierre inesperado
@pytest.mark.browser
def test_chromium_usa_su_carpeta_propia_y_se_borra_al_cerrar(tmp_path):
    from cauce_form_connector.page_inspector import BrowserSession
    s = _settings(tmp_path)
    s.headless = True
    with BrowserSession(s, headless=True) as b:
        d = b._tmp
        assert d is not None and d.is_dir() and temporales.actual() in d.parents
        b.page.set_content("<input id=x>")
        assert any(x.name.startswith("playwright") for x in d.iterdir()), list(d.iterdir())   # perfil de Chromium aquí
    assert not d.exists()
    # Python sigue usando la carpeta del PROCESO, no la del navegador ya borrada (hallazgo de la CI de Windows:
    # openpyxl fallaba después de cerrar un navegador)
    import tempfile
    assert Path(tempfile.gettempdir()) == temporales.actual()
    with tempfile.NamedTemporaryFile() as f:
        f.write(b"x")


@pytest.mark.browser
def test_tras_un_cierre_inesperado_el_siguiente_arranque_borra_los_temporales(tmp_path):
    """kill -9 del proceso de Forms con el navegador abierto: su carpeta queda; el siguiente arranque la barre."""
    datos = tmp_path / "forms"
    hijo = r'''
import sys, time
from cauce_form_connector.settings import Settings
from cauce_form_connector.page_inspector import BrowserSession
s = Settings(); s.data_dir = sys.argv[1]; s.headless = True
b = BrowserSession(s, headless=True).start()
b.page.set_content("<input id=x value='Persona Ficticia Huerfana'>")
print(b._tmp, flush=True)
time.sleep(120)
'''
    grupo = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32"
             else {"start_new_session": True})
    p = subprocess.Popen([sys.executable, "-c", hijo, str(datos)], cwd=ROOT, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=dict(os.environ), **grupo)
    try:
        linea = p.stdout.readline().strip()
        assert linea, p.stderr.read()[-2000:] if p.poll() is not None else "sin salida"
        d = Path(linea)
        assert d.is_dir() and d.parent.parent == temporales.raiz(_settings(tmp_path))
    finally:
        _matar_arbol(p)                             # el proceso y su Chromium, como un corte de luz
    assert d.parent.exists()                         # el cierre inesperado la dejó
    # otra carpeta de un proceso que sigue vivo no se toca
    vivo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        ajena = datos / "tmp" / f"run_{vivo.pid}_abcd1234"
        ajena.mkdir(parents=True)
        (ajena / "dueno.json").write_text(json.dumps({"pid": vivo.pid}), "utf-8")
        # Windows libera los archivos de Chromium unos instantes después de matar sus procesos: se reintenta
        for _ in range(40):
            temporales.barrer_huerfanas(_settings(tmp_path))
            if not d.parent.exists():
                break
            time.sleep(0.5)
        assert not d.parent.exists() and ajena.exists()
    finally:
        vivo.kill()
        vivo.wait(5)


# ------------------------------------------------------------------ API: valores solo para la interfaz
@pytest.mark.browser
def test_la_api_sin_testigo_no_devuelve_valores(puesto, portal):          # noqa: F811
    ws, base = puesto
    _importar_corregir_aprobar(base, portal.url + "/tramite")
    exp = _expediente(21)
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": exp, "delay_ms": 0},
                   timeout=T)
    assert r.status_code == 200, r.text
    assert exp["nombre"] not in r.text and exp["correo"] not in r.text and exp["telefono"] not in r.text
    d = r.json()
    assert d["report"]["valores_ocultos"] and d["report"]["ok"] and d["envio_permitido"]   # el estado sí llega
    assert httpx.get(base + "/api/screenshot").status_code == 403
    for ruta in ("/api/trabajo", "/api/operaciones", "/api/audit", "/api/status", "/api/diagnostico"):
        assert exp["nombre"] not in httpx.get(base + ruta).text, ruta
    # la interfaz (con su testigo) sí ve lo que escribió Forms, para revisarlo con la persona
    h = {"X-Cauce-Sesion": ws.sesion}
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": exp, "delay_ms": 0},
                   headers=h, timeout=T)
    assert exp["nombre"] in r.text and not r.json()["report"].get("valores_ocultos")
    assert httpx.get(base + "/api/screenshot", headers=h).headers["content-type"] == "image/png"
    assert httpx.get(base + "/api/screenshot", headers={"X-Cauce-Sesion": "otro"}).status_code == 403


# ------------------------------------------------------------------ expedientes consecutivos y disco
@pytest.mark.browser
def test_sin_fuga_entre_expedientes_y_nada_personal_en_disco(puesto, portal, tmp_path):   # noqa: F811
    ws, base = puesto
    h = {"X-Cauce-Sesion": ws.sesion}
    _importar_corregir_aprobar(base, portal.url + "/tramite")
    a, b = _expediente(31), _expediente(32)
    del b["correo"]
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": a, "delay_ms": 0},
                   headers=h, timeout=T)
    assert r.json()["envio_permitido"]
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).json()["confirmado_recepcion"]
    # B no trae correo: el campo queda VACÍO (nada de A) y Forms no envía
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": b, "delay_ms": 0},
                   headers=h, timeout=T)
    d = r.json()
    assert d["faltan"] == ["correo"] and not d["envio_permitido"]
    for v in (a["nombre"], a["correo"], a["telefono"]):
        assert v not in r.text
    pagina = ws.worker.run(lambda: {k: ws.session.page.input_value("#" + k) for k in ("nombre", "correo", "telefono")})
    assert pagina == {"nombre": b["nombre"], "correo": "", "telefono": b["telefono"]}
    assert ws.rows == [{k: v for k, v in ws.rows[0].items()}] and a["nombre"] not in json.dumps(ws.rows)
    # cancelar: se cierra la ventana y se olvida el expediente
    assert httpx.post(base + "/api/expediente/descartar", json={}).json()["descartado"]
    assert ws.rows == [] and ws.session is None and ws.expediente_actual is None
    t = httpx.get(base + "/api/trabajo").json()
    assert t["en_curso"] is None and t["expediente_preparado"] is None
    assert portal.portal.estadisticas()["recibidos"] == 1
    # nada de A ni de B en ningún archivo del puesto (registro, auditoría, perfiles, temporales)
    httpx.post(base + "/api/close", json={})
    valores = [a["nombre"], a["correo"], a["telefono"], b["nombre"], b["telefono"]]
    for raiz_ in [tmp_path] + ([temporales.actual()] if temporales.actual() else []):
        for f in Path(raiz_).rglob("*"):
            if f.is_file():
                try:
                    contenido = f.read_bytes()
                except PermissionError:
                    # Windows: el candado de «Forms en marcha» (byte 0 bloqueado mientras el proceso vive). Está vacío.
                    assert f.name == "operaciones.vivo" and f.stat().st_size == 0, f.name
                    continue
                for v in valores:
                    assert v.encode() not in contenido, f"{f.name} contiene un dato del expediente"


# ------------------------------------------------------------------ cuenta del sistema
def test_comprobar_cuenta(tmp_path):
    from cauce_form_connector import cuenta
    s = _settings(tmp_path)
    monitor = tmp_path / "monitor"
    (monitor / "data").mkdir(parents=True)
    (monitor / "data" / "monitoreo.db").write_text("ficticio", "utf-8")
    r = cuenta.comprobar(s, [str(monitor / "data")])
    assert r["veredicto"] == "NO_APTA" and r["denegadas"][str(monitor / "data")] == "LEGIBLE"
    assert cuenta.comprobar(s, [str(tmp_path / "no_existe")])["denegadas"][str(tmp_path / "no_existe")] == "NO_EXISTE"
    # Denegación con permisos POSIX (sin root, que lo lee todo). En Windows la prueba real es con la cuenta del
    # conector y sus ACL, en la MSI.
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        os.chmod(monitor / "data", 0)
        try:
            r = cuenta.comprobar(s, [str(monitor / "data")])
            assert r["veredicto"] == "OK", r
        finally:
            os.chmod(monitor / "data", 0o700)
    s.data_dir = "relativa"
    assert "datos:RUTA_RELATIVA" in cuenta.comprobar(s, [])["fallos"]
    Path("relativa").exists() and __import__("shutil").rmtree("relativa")


# ------------------------------------------------------------------ conciliación con Monitor
@pytest.mark.browser
def test_cada_folio_queda_asociado_a_su_referencia_y_perfil(puesto, portal):        # noqa: F811
    ws, base = puesto
    _importar_corregir_aprobar(base, portal.url + "/tramite")
    for n in (41, 42):
        r = httpx.post(base + "/api/expediente/preparar",
                       json={"perfil": "tramite_lab", "expediente": _expediente(n), "delay_ms": 0}, timeout=T)
        assert r.json()["envio_permitido"], r.text
        assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T).json()["confirmado_recepcion"]
    ops = httpx.get(base + "/api/operaciones").json()["operaciones"]
    assert len(ops) == 2 and all(o["perfil"] == "tramite_lab" and o["estado"] == "confirmada" and o["folio"] for o in ops)
    assert all("referencia" not in o for o in ops)          # sin filtro no se muestra (en disco solo hay un HMAC)
    por_ref = {}
    for ref in ("EXP-0041", "EXP-0042"):
        solo = httpx.get(base + "/api/operaciones", params={"referencia": ref}).json()["operaciones"]
        assert len(solo) == 1 and solo[0]["referencia"] == ref and solo[0]["perfil"] == "tramite_lab"
        por_ref[ref] = solo[0]["folio"]
    assert por_ref["EXP-0041"] != por_ref["EXP-0042"] and set(por_ref.values()) == {o["folio"] for o in ops}
    assert httpx.get(base + "/api/operaciones", params={"referencia": "EXP-9999"}).json()["operaciones"] == []
    # en disco no está la referencia en claro, y el registro sigue siendo válido al reabrirlo
    texto = (Path(ws.settings.data_dir) / "operaciones.json").read_text("utf-8")
    assert "EXP-0041" not in texto and "EXP-0042" not in texto
    from cauce_form_connector.operaciones import RegistroOperaciones
    reg = RegistroOperaciones(ws.settings.data_dir)
    assert {o.get("referencia") for o in reg.lista(10)} == {reg.marca_referencia("EXP-0041"), reg.marca_referencia("EXP-0042")}


def test_comprobar_cuenta_sin_variables_de_usuario(tmp_path):
    """Regresión (MSI, cuenta real): el lanzador aislado de Monitor da un entorno sin USERNAME; la identidad se lee del
    proceso (GetUserNameW en Windows), no de variables que pueden faltar o falsearse."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("USERNAME", "USER", "LOGNAME", "LNAME")}
    env.update({"CAUCE_FORMS_DATA_DIR": str(tmp_path / "forms"), "CAUCE_PROFILES_DIR": str(tmp_path / "perfiles"),
                "CAUCE_FORMULARIOS_DIR": str(tmp_path / "formularios"), "CAUCE_AUDIT_PATH": str(tmp_path / "a.jsonl")})
    env["USERNAME"] = env["USER"] = "suplantado"            # y una variable falsa no cambia la identidad
    r = subprocess.run([sys.executable, "-m", "cauce_form_connector", "comprobar-cuenta"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    datos = json.loads(r.stdout)
    from cauce_form_connector.cuenta import usuario_del_proceso
    assert datos["cuenta"] == usuario_del_proceso() != "suplantado"
    assert r.returncode in (0, 3) and datos["veredicto"] in ("OK", "NO_APTA")
    del env["USERNAME"], env["USER"]
    r = subprocess.run([sys.executable, "-m", "cauce_form_connector", "comprobar-cuenta"], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    assert json.loads(r.stdout)["cuenta"] == usuario_del_proceso(), r.stderr[-500:]
