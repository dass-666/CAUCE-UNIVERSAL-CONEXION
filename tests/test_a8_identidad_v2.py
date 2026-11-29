"""A8 e identidad v2 entre modalidades (interfaz ↔ preparar). Datos ficticios, portal propio, sin red externa.

A8: una operación «revisada» SIN resultado (sin_determinar) sigue bloqueando y NO es una confirmación: la interfaz no
debe mostrarla con las cerradas/confirmadas ni decir «ninguna pendiente».

Identidad v2: valores normalizados (mayúsculas, espacios, acentos), referencia estable del expediente si la página
tiene un campo de expediente, e identidad AMBIGUA → revisión de un operador (``ac_…``) en vez de permitir repetir.
Lo que NO prueba: Windows físico, portales reales, Monitor ni Network Engine reales.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from cauce_form_connector.operaciones import (AMBIGUO, CONFIRMADA, DISTINTO, INCIERTA, MISMO, OperacionBloqueada,
                                              RegistroOperaciones, comparar_destinos)

URL = "http://127.0.0.1:9170/tramite"
# Sin campo de expediente en la página: solo cuentan los valores normalizados
SIN_REF = {"f::nombre": "José Ficticio Uno", "f::telefono": "555 000 1111", "f::prioridad": "Alta",
           "f::correo": "uno@example.test"}
CON_REF = {"f::expediente": "EXP-77001", **SIN_REF}


def _incierta(reg, escrito, huella="h_" + "1" * 24, url=URL):
    return reg.registrar_envio_humano(huella, "lab", destino=reg.destino(url, escrito))


def _codigo(reg, escrito, huella="h_" + "2" * 24, url=URL):
    try:
        reg.comprobar(huella, reg.destino(url, escrito), reg.destino_v1(url, escrito))
        return "PERMITE"
    except OperacionBloqueada as e:
        return e.codigo


# ------------------------------------------------------------------ normalización (los límites de E11)
@pytest.mark.parametrize("cambio", [
    {"f::prioridad": "alta"},                       # mayúsculas
    {"f::telefono": "5550001111"},                  # espacios internos
    {"f::nombre": "José Ficticio Uno "},            # espacio final
    {"f::nombre": "Jose Ficticio Uno"},             # sin acento
    {"f::nombre": "JOSE  FICTICIO UNO", "f::prioridad": " ALTA"},
])
def test_mismo_expediente_escrito_de_otra_forma_bloquea_sin_referencia(tmp_path, cambio):
    reg = RegistroOperaciones(tmp_path)
    _incierta(reg, SIN_REF)
    assert _codigo(reg, {**SIN_REF, **cambio}) == "expediente_incierta"


def test_otro_expediente_sigue_permitido(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    _incierta(reg, SIN_REF)
    otro = {"f::nombre": "Persona Ficticia Dos", "f::telefono": "5550002222", "f::prioridad": "Alta",
            "f::correo": "dos@example.test"}                        # comparte solo «prioridad» (1 de 4)
    assert _codigo(reg, otro) == "PERMITE"
    assert _codigo(reg, SIN_REF, url="http://127.0.0.1:9170/otro_tramite") == "PERMITE"


# ------------------------------------------------------------------ referencia estable del expediente
def test_referencia_estable_manda_entre_modalidades(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    d = reg.destino(URL, CON_REF)
    assert ".r" in d and d.startswith("e_")
    _incierta(reg, CON_REF)
    # la otra modalidad escribe otros campos (no contenidos) pero el MISMO expediente (exp-77001 = EXP 77001)
    otra = {"f::expediente": "exp 77001", "f::nombre": "Jose Ficticio Uno", "f::curp_ficticia": "XAXX010101"}
    assert _codigo(reg, otra) == "expediente_incierta"
    # otra referencia y otros datos: otro expediente
    assert _codigo(reg, {"f::expediente": "EXP-77002", "f::nombre": "Persona Ficticia Dos",
                         "f::telefono": "5550002222", "f::correo": "dos@example.test"}) == "PERMITE"


def test_referencia_distinta_con_el_resto_igual_es_ambigua(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    a, b = reg.destino(URL, CON_REF), reg.destino(URL, {**CON_REF, "f::expediente": "EXP-77010"})
    assert comparar_destinos(a, b) == AMBIGUO
    assert comparar_destinos(a, a) == MISMO
    assert comparar_destinos(a, reg.destino("http://127.0.0.1:9170/otro", CON_REF)) == DISTINTO


# ------------------------------------------------------------------ identidad ambigua → revisión, nunca repetición
def test_campos_no_contenidos_sin_referencia_exigen_revision_y_el_operador_decide(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    prev = _incierta(reg, SIN_REF)
    otra = {k: SIN_REF[k] for k in ("f::nombre", "f::telefono", "f::prioridad")} | {"f::fecha": "01/12/2026"}
    assert _codigo(reg, otra) == "identidad_ambigua"
    assert _codigo(reg, otra) == "identidad_ambigua"                       # no se repite solo
    pend = RegistroOperaciones(tmp_path).aclaraciones_pendientes()         # persiste (otro proceso lo ve)
    assert len(pend) == 1 and pend[0]["previa"] == prev["id"]
    aid = pend[0]["id"]
    with pytest.raises(ValueError):
        reg.revisar(aid, "comprobado en el portal", aid, resultado="no_recibido")   # resultado de operación: no vale
    with pytest.raises(ValueError):
        reg.revisar(aid, "comprobado en el portal", "otro", resultado="distinto")   # sin confirmar el id
    reg.revisar(aid, "comprobado: es otro expediente", aid, resultado="distinto")
    assert _codigo(reg, otra) == "PERMITE"                                 # solo ese intento, decidido
    with pytest.raises(ValueError):
        reg.revisar(aid, "cambio de opinión", aid, resultado="mismo")      # una decisión no se cambia
    # el texto del registro no guarda valores ni nombres de campo
    texto = (tmp_path / "operaciones.json").read_text("utf-8").lower()
    for v in ("ficticio", "5550001111", "alta", "f::", "nombre", "01/12"):
        assert v not in texto, v


def test_operador_decide_mismo_y_sigue_bloqueado(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    _incierta(reg, SIN_REF)
    otra = {k: SIN_REF[k] for k in ("f::nombre", "f::telefono", "f::prioridad")} | {"f::fecha": "01/12/2026"}
    assert _codigo(reg, otra) == "identidad_ambigua"
    aid = reg.aclaraciones_pendientes()[0]["id"]
    reg.revisar(aid, "es el mismo expediente ficticio", aid, resultado="mismo")
    assert _codigo(reg, otra) == "expediente_incierta"
    assert reg.aclaraciones_pendientes() == []


def test_lo_mismo_manda_sobre_lo_ambiguo(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    op = reg.iniciar("h_" + "a" * 24, "lab", None, None, destino=reg.destino(URL, CON_REF))
    reg.cerrar(op["id"], CONFIRMADA, "acuse_verificado", folio="LAB-77001")
    seg = {**CON_REF, "f::expediente": "EXP-77003"}
    _incierta(reg, {"f::expediente": "EXP-77003"})                         # el MISMO expediente que el intento
    assert _codigo(reg, seg) == "expediente_incierta"                      # no «identidad_ambigua» por la primera


def test_aclaraciones_alteradas_invalidan_el_registro(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    _incierta(reg, SIN_REF)
    _codigo(reg, {k: SIN_REF[k] for k in ("f::nombre", "f::telefono", "f::prioridad")} | {"f::x": "1"})
    p = tmp_path / "operaciones.json"
    d = json.loads(p.read_text("utf-8"))
    d["aclaraciones"][0]["resultado"] = "distinto"                         # editado a mano para desbloquear
    p.write_text(json.dumps(d), "utf-8")
    (tmp_path / "operaciones.json.bak").unlink(missing_ok=True)
    r2 = RegistroOperaciones(tmp_path)
    assert r2.general is not None                                          # marca GENERAL: nada se envía


def test_registros_anteriores_v1_siguen_protegiendo(tmp_path):
    reg = RegistroOperaciones(tmp_path)
    legado = reg.destino_v1(URL, CON_REF)
    assert legado.startswith("d_")
    op = reg.iniciar("h_" + "b" * 24, "lab", None, None, destino=legado)   # como lo guardaba e9f6672
    reg.cerrar(op["id"], CONFIRMADA, "acuse_verificado", folio="LAB-77001")
    assert _codigo(reg, CON_REF) == "expediente_confirmada"
    assert _codigo(RegistroOperaciones(tmp_path), dict(reversed(list(CON_REF.items())))) == "expediente_confirmada"


def test_repro_e11_ya_no_permite_los_limites(tmp_path):
    """El repro de E11 (copiado tal cual en tests/repro) devolvía PERMITE en los cinco límites; ahora bloquean."""
    repro = Path(__file__).with_name("repro") / "repro_identidad_e11.py"
    out = tmp_path / "r.json"
    subprocess.run([sys.executable, "-I", str(repro), str(Path(__file__).resolve().parents[1]), str(out)],
                   check=True, capture_output=True, text=True, timeout=120)
    casos = json.loads(out.read_text("utf-8"))["casos"]
    for k, v in casos.items():
        if k.startswith("LIMITE_"):
            assert v["resultado"].startswith("BLOQUEA"), (k, v)
        elif k in ("otro_expediente", "otro_formulario"):
            assert v["resultado"] == "PERMITE", (k, v)
        else:
            assert v["resultado"].startswith("BLOQUEA"), (k, v)


# ------------------------------------------------------------------ A8 en la interfaz
@pytest.fixture()
def interfaz(tmp_path, monkeypatch):
    monkeypatch.setenv("CAUCE_FORMS_DATA_DIR", str(tmp_path / "forms"))
    monkeypatch.setenv("CAUCE_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    reg = RegistroOperaciones(tmp_path / "forms")
    conf = reg.iniciar("h_" + "c" * 24, "lab", None, None, destino=reg.destino(URL, {"f::expediente": "EXP-1"}))
    reg.cerrar(conf["id"], CONFIRMADA, "acuse_verificado", folio="LAB-00001")
    rev = _incierta(reg, {"f::expediente": "EXP-2"}, huella="h_" + "d" * 24)
    reg.revisar(rev["id"], "revisado sin poder comprobar el portal", rev["id"])       # sin_determinar
    del reg
    from servidor_app import servir
    from cauce_form_connector.web import app as web
    app = web.create_app()
    with servir(app) as base:
        yield base, conf["id"], rev["id"]
        app.state.ws.close()


@pytest.mark.browser
def test_a8_revisada_sin_resultado_no_aparece_como_confirmada_ni_sin_pendientes(interfaz):
    base, conf, rev = interfaz
    d = httpx.get(base + "/api/diagnostico").json()
    assert d["operaciones_sin_determinar"] == 1 and d["pendientes_total"] >= 1, d
    ops = {o["id"]: o for o in httpx.get(base + "/api/operaciones?limit=10").json()["operaciones"]}
    assert ops[rev]["situacion"] == "sin_determinar" and ops[rev]["resultado_revision"] == "sin_determinar"
    assert ops[conf]["situacion"] == "cerrada"
    from playwright.sync_api import sync_playwright
    import os
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CAUCE_BROWSER_PATH") or None)
        pg = b.new_page()
        pg.goto(base + "/#sesion=" + __import__("os").environ["CAUCE_FORMS_SESION"])   # la interfaz se abre con su testigo, como hace `main()`
        pg.wait_for_function("document.querySelector('#operaciones-pendientes table') !== null", timeout=15000)
        pg.wait_for_function("!document.querySelector('#ind-op').textContent.includes('sin datos')", timeout=15000)
        pend = pg.inner_text("#operaciones-pendientes")
        cerr = pg.inner_text("#operaciones")
        indicador = pg.inner_text("#ind-op")
        revision = pg.inner_text("#revision")
        titulos = pg.inner_text("#paso-envio")
        b.close()
    assert rev in pend and "sin determinar" in pend, pend
    assert rev not in cerr and conf in cerr, cerr
    assert "ninguna pendiente" not in indicador.lower() and "Sin resultado determinado: 1" in indicador, indicador
    assert "sin determinar" in revision, revision
    assert "Operaciones confirmadas" not in titulos
