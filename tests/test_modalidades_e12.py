"""E12: modalidades de la interfaz (manual, supervisada, automática), bloqueo del envío con diferencias y análisis de
solo lectura de etapas y controles. Portal propio de laboratorio (127.0.0.1) y datos ficticios.
Lo que NO prueba: portales reales (la automática no funciona con ellos), Windows físico."""
from __future__ import annotations

import time

import httpx
import pytest

from lab_portal.servidor import ServidorPortal

pytestmark = pytest.mark.browser


def _fila(n):
    return {"expediente": f"EXP-{n:04d}", "nombre": f"Persona Ficticia {n}", "correo": f"ficticia{n}@example.test",
            "telefono": f"55 1000 {n:04d}", "tipo": "alta"}


@pytest.fixture()
def portal():
    s = ServidorPortal().iniciar()
    yield s
    s.detener()


def _puesto(tmp_path, monkeypatch, automatica: bool):
    monkeypatch.setenv("CAUCE_FORMS_DATA_DIR", str(tmp_path / "forms"))
    monkeypatch.setenv("CAUCE_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    monkeypatch.setenv("CAUCE_TYPING_DELAY_MS", "0")
    if automatica:
        monkeypatch.setenv("CAUCE_FORMS_AUTOMATICA", "1")
    else:
        monkeypatch.delenv("CAUCE_FORMS_AUTOMATICA", raising=False)
    from cauce_form_connector.web import app as web
    return web.create_app()


@pytest.fixture()
def puesto(portal, tmp_path, monkeypatch):
    """Devuelve una función que crea la interfaz real con el portal abierto en su navegador."""
    from servidor_app import servir
    from cauce_form_connector.url_policy import UrlPolicy
    creados = []

    def crear(automatica=False, filas=(1, 2, 3), url=None):
        app = _puesto(tmp_path, monkeypatch, automatica)
        ws = app.state.ws
        ctx = servir(app)
        base = ctx.__enter__()
        creados.append((ws, ctx))
        s = ws.browser()
        pol = UrlPolicy(allow_file=False)
        ws.worker.run(lambda: s.open_url(pol.check(url or portal.url + "/tramite", False), pol.guard(False)))
        ws.rows = [_fila(9000 + n) for n in filas]
        campos = ws.worker.run(lambda: s.inspect().all_fields)
        mapping = {f.key: f.name for f in campos if f.name in ws.rows[0]}
        return ws, base, mapping
    yield crear
    for ws, ctx in creados:
        ws.close()
        ctx.__exit__(None, None, None)


def _esperar_lote(base, tope=90):
    t0 = time.time()
    while time.time() - t0 < tope:
        e = httpx.get(base + "/api/auto/estado").json()
        if not e["en_marcha"]:
            return e
        time.sleep(0.3)
    pytest.fail("el lote no terminó")


# ------------------------------------------------------------------ automática: apagada por defecto
def test_automatica_desactivada_por_defecto(puesto):
    ws, base, mapping = puesto(automatica=False)
    d = httpx.get(base + "/api/modalidad").json()
    assert d["modalidad"] == "supervisada" and d["automatica_permitida"] is False
    r = httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"})
    assert r.status_code == 403
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0], "frase": "INICIAR AUTOMATICA"})
    assert r.status_code == 403


# ------------------------------------------------------------------ manual y supervisada
def test_manual_forms_no_pulsa_y_supervisada_se_niega_con_diferencias(puesto, portal):
    ws, base, mapping = puesto()
    assert httpx.post(base + "/api/modalidad", json={"modalidad": "manual"}).json()["modalidad"] == "manual"
    r = httpx.post(base + "/api/fill", json={"mapping": mapping, "row_index": 0, "reload_first": False, "delay_ms": 0},
                   timeout=60)
    assert r.status_code == 200 and r.json()["report"]["ok"]
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60)
    assert r.status_code == 409 and "manual" in r.text.lower()
    t = httpx.get(base + "/api/trabajo").json()
    assert t["modalidad"] == "manual" and t["en_curso"]["expediente"] == "EXP-9001"
    assert t["ultimo_relleno"]["ok"] and t["ultimo_relleno"]["acuse_verificable"]
    # supervisada con un relleno con diferencias (el portal rechaza el expediente «MAL»): no se envía
    httpx.post(base + "/api/modalidad", json={"modalidad": "supervisada"})
    ws.rows[0] = {**ws.rows[0], "expediente": "MAL"}
    r = httpx.post(base + "/api/fill", json={"mapping": mapping, "row_index": 0, "reload_first": True, "delay_ms": 0},
                   timeout=60)
    assert r.status_code == 200 and not r.json()["report"]["ok"]
    assert httpx.get(base + "/api/trabajo").json()["ultimo_relleno"]["con_diferencias"] >= 1
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60)
    assert r.status_code == 403 and "no quedó como se esperaba" in r.text
    assert portal.portal.estadisticas()["peticiones_post"] == 0


# ------------------------------------------------------------------ automática en el portal propio
def test_automatica_envia_el_lote_una_vez_y_no_repite(puesto, portal):
    ws, base, mapping = puesto(automatica=True)
    assert httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"}).status_code == 200
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0, 1, 2], "frase": "otra cosa"})
    assert r.status_code == 403                                     # frase exacta
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0, 1, 2], "frase": "INICIAR AUTOMATICA",
                                                     "delay_ms": 0})
    assert r.status_code == 200, r.text
    e = _esperar_lote(base)
    assert [x["estado"] for x in e["resultados"]] == ["confirmada"] * 3 and e["motivo_parada"] is None, e
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 3 and st["duplicados"] == 0, st
    # repetir el mismo lote: el registro lo bloquea en la primera fila y no sale nada más
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0, 1, 2], "frase": "INICIAR AUTOMATICA",
                                                     "delay_ms": 0})
    assert r.status_code == 200, r.text
    e = _esperar_lote(base)
    assert e["motivo_parada"] == "bloqueada_expediente_confirmada", e
    assert portal.portal.estadisticas()["recibidos"] == 3


@pytest.mark.parametrize("fallo,motivo", [("cortar_antes", "resultado_incierta"), ("error_500", "resultado_")])
def test_automatica_se_detiene_ante_un_resultado_no_confirmado(puesto, portal, fallo, motivo):
    ws, base, mapping = puesto(automatica=True)
    httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"})
    # dos veces: Chromium puede repetir por su cuenta un POST cortado (hallazgo documentado en test_envio_protegido)
    portal.portal.fallos.extend([{"tipo": fallo, "segundos": 0}, {"tipo": fallo, "segundos": 0}])
    httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0, 1, 2], "frase": "INICIAR AUTOMATICA",
                                                 "delay_ms": 0})
    e = _esperar_lote(base)
    assert len(e["resultados"]) == 1 and e["resultados"][0]["estado"] != "confirmada", e
    assert e["motivo_parada"].startswith(motivo), e
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 0 and st["peticiones_post"] <= 2, st       # las filas siguientes NO se intentaron
    # y con algo por revisar, no deja empezar otro lote
    if e["resultados"][0]["estado"] == "incierta":
        r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [1], "frase": "INICIAR AUTOMATICA"})
        assert r.status_code == 403 and "resultado_desconocido" in r.text


def test_automatica_se_detiene_por_429_y_por_diferencias(puesto, portal):
    ws, base, mapping = puesto(automatica=True, filas=(1, 2, 3))
    httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"})
    portal.portal.por_minuto = 1
    httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0, 1, 2], "frase": "INICIAR AUTOMATICA",
                                                 "delay_ms": 0})
    e = _esperar_lote(base)
    assert [x["estado"] for x in e["resultados"]] == ["confirmada", "rechazada"], e
    assert portal.portal.estadisticas()["recibidos"] == 1
    portal.portal.por_minuto = 120
    ws.rows[2] = {**ws.rows[2], "expediente": "MAL"}
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [2], "frase": "INICIAR AUTOMATICA",
                                                 "delay_ms": 0})
    assert r.status_code == 200, r.text
    e = _esperar_lote(base)
    assert e["motivo_parada"] == "relleno_con_diferencias" and e["resultados"][0]["estado"] == "no_enviada", e


def test_automatica_solo_en_el_portal_propio(puesto, lab_url):
    ws, base, mapping = puesto(automatica=True, url=lab_url("01_tradicional.html"))
    httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"})
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0], "frase": "INICIAR AUTOMATICA"})
    assert r.status_code == 403 and "portal propio" in r.text


def test_automatica_exige_portal_idempotente(puesto, portal):
    portal.portal.idempotente = False
    ws, base, mapping = puesto(automatica=True)
    httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"})
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapping, "filas": [0], "frase": "INICIAR AUTOMATICA"})
    assert r.status_code == 403 and "idempotencia" in r.text


# ------------------------------------------------------------------ análisis de solo lectura: etapas y controles
ETAPAS = """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Varias etapas (laboratorio)</title></head>
<body><form id="f" action="/no" method="post"><p>Paso 1 de 3</p>
<fieldset><legend>Datos</legend><label for="n">Nombre</label><input id="n" name="nombre" required>
<button type="button" id="add">Añadir otro teléfono</button></fieldset>
<fieldset style="display:none"><legend>Domicilio</legend><label for="c">Calle</label><input id="c" name="calle"></fieldset>
<button type="button" id="atras">Atrás</button><button type="button" id="sig">Siguiente</button>
<button type="submit">Enviar solicitud</button></form>
<script>window.__clics = 0; document.addEventListener('click', () => window.__clics++, true);</script></body></html>"""


def test_analisis_informa_etapas_y_controles_sin_pulsar(tmp_path):
    from cauce_form_connector import analizador_formularios as A
    from integ_helpers import Sitio, settings_para
    s = Sitio()
    s.paginas["/etapas.html"] = ETAPAS
    try:
        inf = A.analizar_url(s.base + "/etapas.html", autorizado=False, settings=settings_para(tmp_path))
    finally:
        s.cerrar()
    tipos = {c["texto"]: c["tipo"] for c in inf["controles"]}
    assert tipos["Siguiente"] == "siguiente" and tipos["Atrás"] == "atras"
    assert tipos["Añadir otro teléfono"] == "anadir" and tipos["Enviar solicitud"] == "envio"
    assert inf["etapas"]["varias_etapas"] and inf["etapas"]["paso"] == 1 and inf["etapas"]["total"] == 3
    assert inf["etapas"]["bloques_ocultos"] == 1
    assert any("VARIAS ETAPAS" in a for a in inf["advertencias"])
    assert inf["envio_realizado"] is False and not [m for m, r in s.peticiones if m == "POST"]
