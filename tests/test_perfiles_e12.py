"""E12 · Perfiles de formulario desde la interfaz y flujo integral en una sola pantalla:
importar el perfil descargado → revisar/corregir correspondencias → aprobar (sin terminal) → elegir expediente de Monitor
→ preparar (relleno + verificación) → enviar según la modalidad → resultado en el registro de operaciones.

Portal propio de laboratorio (127.0.0.1) y expedientes FICTICIOS con el modelo plano de Monitor.
Lo que NO prueba: perfiles de sitios externos reales (solo se valida que su dominio esté autorizado), Windows físico.
"""
from __future__ import annotations

import json

import httpx
import pytest

import lab_portal.servidor as LP
from lab_portal.servidor import ServidorPortal

pytestmark = pytest.mark.browser
T = 90


def _perfil(url: str, **over) -> dict:
    p = {"version": 1, "formulario_id": "frm_tramite_lab", "perfil": "tramite_lab", "nombre": "Trámite de laboratorio",
         "url": url,
         "campos_formulario": {"expediente": "tramite::expediente", "nombre": "tramite::nombre",
                               "correo": "tramite::correo", "telefono": "tramite::telefono", "tipo": "tramite::tipo"},
         # error deliberado de la vista previa: «correo» leería el nombre (se corrige en la interfaz)
         "campos_expediente": {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "nombre",
                               "telefono": "telefono", "tipo": "tipo_tramite"},
         "equivalencias": {"tipo": {"campo_monitor": "tipo_tramite", "valores": {"alta": "alta", "renovacion": "cambio"}}},
         "_borrador": {"estado": "pendiente_revision"}}
    p.update(over)
    return p


def _expediente(n: int, **over) -> dict:
    e = {"nombre": f"Persona Ficticia {n}", "fecha_nacimiento": "1990-01-01", "telefono": f"55100{n:05d}",
         "correo": f"ficticia{n}@example.test", "id_registro_previo": f"EXP-{n:04d}", "tipo_tramite": "alta",
         "operacion": "nueva", "region": "R1", "sucursal": "S1", "modo": "POR_DIA"}
    e.update(over)
    return e


@pytest.fixture()
def portal():
    s = ServidorPortal().iniciar()
    yield s
    s.detener()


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


def _importar_corregir_aprobar(base, url):
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(url)}, timeout=T)
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "pendiente_revision"
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias",
                   json={"campos": {"correo": {"clave": "tramite::correo", "ruta": "correo"}}}, timeout=T)
    assert r.status_code == 200, r.text
    assert {c["logico"]: c["ruta"] for c in r.json()["campos"]}["correo"] == "correo"
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "tramite_lab"}, timeout=T)
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "aprobado"


def test_perfil_importado_se_revisa_aprueba_y_reutiliza_en_dos_expedientes(puesto, portal):
    ws, base = puesto
    url = portal.url + "/tramite"
    # sin aprobar: no se prepara ningún expediente con él
    assert httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(url)}).status_code == 200
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(1)},
                   timeout=T)
    assert r.status_code == 409 and "no está aprobado" in r.text
    # importar otra vez sin «reemplazar» no pisa el existente
    assert httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(url)}).status_code == 409
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(url), "reemplazar": True})
    assert r.status_code == 200
    # aprobar exige escribir el nombre del perfil y una referencia rev_
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "otro"}, timeout=T)
    assert r.status_code == 400
    httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias",
               json={"campos": {"correo": {"clave": "tramite::correo", "ruta": "correo"}}}, timeout=T)
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/aprobar",
                   json={"aprobado_por": "rev_lab", "confirmar": "tramite_lab"}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado", r.text
    lista = httpx.get(base + "/api/perfiles-formulario").json()
    assert [(p["archivo"], p["estado"]) for p in lista] == [("tramite_lab", "aprobado")]

    for n in (1, 2):                                    # el mismo perfil, dos expedientes distintos
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(n),
                                                                 "delay_ms": 0}, timeout=T)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["report"]["ok"] and d["envio_permitido"] and d["faltan"] == [] and d["estructura"]["coincide"]
        t = httpx.get(base + "/api/trabajo").json()
        assert t["expediente_preparado"]["referencia"] == f"EXP-{n:04d}"
        assert t["en_curso"]["expediente"] == f"EXP-{n:04d}" and t["ultimo_relleno"]["ok"]
        r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
        assert r.status_code == 200, r.text
        assert r.json()["confirmado_recepcion"] and r.json()["operacion"]["folio"]
    assert portal.portal.estadisticas()["recibidos"] == 2
    ops = httpx.get(base + "/api/operaciones").json()
    assert sum(1 for o in ops["operaciones"] if o["estado"] == "confirmada") == 2

    # el primer expediente otra vez: lo bloquea la protección contra duplicados
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(1),
                                                             "delay_ms": 0}, timeout=T)
    assert r.status_code == 200
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert r.status_code == 409, r.text
    assert portal.portal.estadisticas()["recibidos"] == 2
    # valores del expediente: nunca en el registro de auditoría
    assert "Persona Ficticia" not in ws.audit.path.read_text("utf-8")


def test_dato_que_falta_en_el_expediente_impide_el_envio(puesto, portal):
    ws, base = puesto
    url = portal.url + "/tramite"
    _importar_corregir_aprobar(base, url)
    exp = _expediente(3)
    del exp["correo"]
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": exp, "delay_ms": 0},
                   timeout=T)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["faltan"] == ["correo"] and d["envio_permitido"] is False
    assert any("obligatorios" in a for a in d["avisos"])
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert r.status_code == 403 and "no quedó como se esperaba" in r.text
    assert portal.portal.estadisticas()["peticiones_post"] == 0


def test_cambio_de_estructura_exige_nueva_revision(puesto, portal, monkeypatch):
    ws, base = puesto
    url = portal.url + "/tramite"
    _importar_corregir_aprobar(base, url)
    # el portal añade un campo obligatorio después de la aprobación
    monkeypatch.setattr(LP, "FORM", LP.FORM.replace(
        '<button type="submit">', '<label for="curp_ficticia">Clave nueva</label>'
                                  '<input id="curp_ficticia" name="curp_ficticia" required><button type="submit">'))
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(4),
                                                             "delay_ms": 0}, timeout=T)
    assert r.status_code == 409, r.text
    det = json.loads(r.json()["detail"])
    assert "estructura" in det["detalle"] and det["cambios"]
    assert portal.portal.estadisticas()["peticiones_post"] == 0
    # cambiar una correspondencia tras aprobar también obliga a aprobar de nuevo
    monkeypatch.setattr(LP, "FORM", LP.FORM)
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias", json={"campos": {}, "quitar": ["telefono"]})
    assert r.status_code == 200 and r.json()["estado"] == "requiere_nueva_aprobacion"
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(4)}, timeout=T)
    assert r.status_code == 409


def test_importar_rechaza_perfiles_invalidos_y_dominios_no_autorizados(puesto, portal):
    ws, base = puesto
    r = httpx.post(base + "/api/perfiles-formulario/importar",
                   json={"perfil": _perfil("https://sitio-no-autorizado.example/form")})
    assert r.status_code == 403 and "no está autorizado" in r.text
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": {"perfil": "x", "version": 1}})
    assert r.status_code == 400
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(portal.url + "/tramite",
                                                                                       perfil="../fuera")})
    assert r.status_code == 400
    assert httpx.get(base + "/api/perfiles-formulario").json() == []
    # una ruta de expediente que Monitor no tiene no se acepta como corrección
    httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": _perfil(portal.url + "/tramite")})
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias",
                   json={"campos": {"correo": {"clave": "tramite::correo", "ruta": "curp"}}})
    assert r.status_code == 400


def test_interfaz_sin_ids_repetidos_y_mensajes_de_perfil_en_su_seccion(puesto, portal, tmp_path):
    """Regresión (demo E12): había dos «perfil-msg»; los mensajes de la sección P salían en el paso 3."""
    import collections
    import re
    from pathlib import Path

    from playwright.sync_api import sync_playwright

    html = (Path(__file__).resolve().parents[1] / "cauce_form_connector/web/static/index.html").read_text("utf-8")
    repetidos = [k for k, n in collections.Counter(re.findall(r'\bid="([^"]+)"', html)).items() if n > 1]
    assert repetidos == []
    ws, base = puesto
    archivo = tmp_path / "perfil_tramite_lab.json"
    archivo.write_text(json.dumps(_perfil(portal.url + "/tramite")), "utf-8")
    import os
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("CAUCE_BROWSER_PATH") or None)
        pg = b.new_page()
        pg.goto(base + "/#sesion=" + __import__("os").environ["CAUCE_FORMS_SESION"])   # la interfaz se abre con su testigo, como hace `main()`
        pg.set_input_files("#perfil-archivo", str(archivo))
        pg.click("#btn-perfil-importar")
        pg.wait_for_function("document.querySelector('#paso-perfil .msg').textContent.length > 0", timeout=30000)
        assert "Perfil importado" in pg.inner_text("#paso-perfil #perfil-p-msg")
        assert pg.inner_text("#paso-map #perfil-msg") == ""
        b.close()


def test_reemplazar_o_corregir_una_sola_ruta_de_un_perfil_aprobado_exige_aprobar_de_nuevo(puesto, portal):
    """Regresión (demo E12, seguridad): reemplazar el perfil aprobado cambiando solo campos_expediente.correo de
    «correo» a «nombre» lo dejaba «aprobado» y el nombre se habría escrito en el campo de correo."""
    ws, base = puesto
    url = portal.url + "/tramite"
    _importar_corregir_aprobar(base, url)
    malo = _perfil(url)                                  # correo → nombre (el error de la vista previa)
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": malo, "reemplazar": True})
    assert r.status_code == 200 and r.json()["estado"] == "requiere_nueva_aprobacion", r.text
    r = httpx.post(base + "/api/expediente/preparar", json={"perfil": "tramite_lab", "expediente": _expediente(5),
                                                             "delay_ms": 0}, timeout=T)
    assert r.status_code == 409, r.text
    # volver exactamente a las correspondencias que se revisaron recupera esa aprobación (misma huella)
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias",
                   json={"campos": {"correo": {"clave": "tramite::correo", "ruta": "correo"}}})
    assert r.json()["estado"] == "aprobado"
    # cambiar solo una ruta con «corregir» también la deja pendiente
    r = httpx.post(base + "/api/perfiles-formulario/tramite_lab/correspondencias",
                   json={"campos": {"telefono": {"clave": "tramite::telefono", "ruta": "id_registro_previo"}}})
    assert r.json()["estado"] == "requiere_nueva_aprobacion"
    # un formato de fecha añadido en el archivo también
    otro = _perfil(url, formatos_fecha={})
    otro["campos_expediente"]["correo"] = "correo"
    otro["campos_formulario"]["nacimiento"] = "tramite::cauce_token_formulario"
    otro["campos_expediente"]["nacimiento"] = "fecha_nacimiento"
    otro["formatos_fecha"] = {"nacimiento": "DD/MM/AAAA"}
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": otro, "reemplazar": True})
    assert r.status_code == 200 and r.json()["estado"] == "requiere_nueva_aprobacion", r.text
    assert portal.portal.estadisticas()["peticiones_post"] == 0


def test_al_abrir_la_pagina_se_listan_los_perfiles_guardados(puesto, portal):
    """Regresión (demo E12): la carga de perfiles quedó dentro del botón «Guardar» del paso 3 y la sección P decía
    «Sin perfiles todavía» al abrir la página aunque hubiera perfiles aprobados."""
    import os

    from playwright.sync_api import sync_playwright

    ws, base = puesto
    _importar_corregir_aprobar(base, portal.url + "/tramite")
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("CAUCE_BROWSER_PATH") or None)
        pg = b.new_page()
        pg.goto(base + "/#sesion=" + __import__("os").environ["CAUCE_FORMS_SESION"])   # la interfaz se abre con su testigo, como hace `main()`
        pg.wait_for_selector('#perfiles-lista input[name="perfil-elegido"][value="tramite_lab"]', timeout=15000)
        assert "aprobado" in pg.inner_text("#perfiles-lista")
        b.close()


def test_e14_perfil_de_varias_etapas_con_campo_vacio_tardio_se_recorre_y_envia_una_vez(puesto, portal):
    """E14: en el asistente de 3 etapas, «observaciones» (opcional) aparece en la última. El perfil aprobado la declara
    «@vacio»: cuenta como revisada y el recorrido llega a «listo para enviar». Sin declararla, el recorrido se detiene
    (CAMPO_NUEVO_SIN_CORRESPONDENCIA): la regla de seguridad no cambia."""
    ws, base = puesto
    url = portal.url + "/lab/14_asistente_etapas.html"
    cf = {k: f"asistente::{k}" for k in ("expediente", "nombre", "correo", "telefono", "tipo")}
    ce = {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "correo", "telefono": "telefono", "tipo": "tipo_tramite"}
    for nombre, manual in (("asistente_sin", False), ("asistente_con", True)):
        p = _perfil(url, perfil=nombre, formulario_id="frm_" + nombre, campos_formulario=dict(cf), campos_expediente=dict(ce))
        if manual:
            p["campos_formulario"]["observaciones"] = "asistente::observaciones"
            p["campos_expediente"]["observaciones"] = "@vacio"
        assert httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": p}, timeout=T).status_code == 200
        r = httpx.post(base + f"/api/perfiles-formulario/{nombre}/aprobar",
                       json={"aprobado_por": "rev_lab", "confirmar": nombre}, timeout=T)
        assert r.status_code == 200, r.text
    def preparar(nombre, n):
        r = httpx.post(base + "/api/expediente/preparar", json={"perfil": nombre, "expediente": _expediente(n), "delay_ms": 0,
                                                                  "por_etapas": True}, timeout=T)
        assert r.status_code == 200, r.text
        return r.json()["etapas"]
    e = preparar("asistente_sin", 7101)
    assert e["veredicto"]["motivo"] == "CAMPO_NUEVO_SIN_CORRESPONDENCIA" and not e["lista_para_envio"]
    e = preparar("asistente_con", 7102)
    assert e["lista_para_envio"] and len(e["ruta"]) == 3, e["veredicto"]
    assert portal.portal.estadisticas()["peticiones_post"] == 0                  # «Siguiente» no es un envío
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=T)
    assert r.status_code == 200 and r.json()["operacion"]["estado"] == "confirmada", r.text
    assert portal.portal.estadisticas()["recibidos"] == 1


def test_e15_esquema_para_el_asistente_y_flujo_analizar_guardar_aprobar(puesto, portal):
    """E15: el asistente usa analizar → importar → aprobar (las API de siempre) y la lista de datos de Monitor."""
    ws, base = puesto
    d = httpx.get(base + "/api/esquema-monitor", timeout=T).json()
    rutas = {x["ruta"] for x in d["datos"]} | {x["ruta"] for x in d["especiales"]}
    assert {"nombre", "correo", "telefono", "@vacio", "@manual"} <= rutas
    r = httpx.post(base + "/api/analyze", json={"mode": "url", "url": portal.url + "/tramite"}, timeout=T)
    assert r.status_code == 200, r.text
    campos = [f for fm in r.json()["analysis"]["forms"] for f in fm["fields"] if f["type"] not in ("hidden", "submit")]
    keys = {f["name"]: f["key"] for f in campos}
    assert {"expediente", "nombre", "correo", "telefono", "tipo"} <= set(keys)
    mapa = {"expediente": "id_registro_previo", "nombre": "nombre", "correo": "correo", "telefono": "telefono", "tipo": "tipo_tramite"}
    perfil = {"version": 1, "formulario_id": "frm_asistente", "perfil": "asistente", "nombre": "asistente", "url": portal.url + "/tramite",
              "campos_formulario": {k: keys[k] for k in mapa}, "campos_expediente": dict(mapa),
              "equivalencias": {"tipo": {"campo_monitor": "tipo_tramite", "valores": {"alta": "alta"}}},
              "_borrador": {"estado": "pendiente_revision"}}
    tipo = next(x for x in d["datos"] if x["ruta"] == "tipo_tramite")
    assert tipo["tipo"] == "codigo" and "alta" in tipo["codigos"]          # el asistente arma la tabla con esto
    r = httpx.post(base + "/api/perfiles-formulario/importar", json={"perfil": perfil}, timeout=T)
    assert r.status_code == 200, r.text
    r = httpx.post(base + "/api/perfiles-formulario/asistente/aprobar", json={"aprobado_por": "rev_lab", "confirmar": "asistente"}, timeout=T)
    assert r.status_code == 200 and r.json()["estado"] == "aprobado", r.text
