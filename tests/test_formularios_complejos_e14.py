"""E14 · Formularios complejos con Chromium REAL contra los formularios propios de laboratorio (lab_forms/14…23,
127.0.0.1, datos ficticios con el prefijo «Zz»).

Qué se comprueba: que el sistema reconoce cuándo PUEDE_CONTINUAR y cuándo NECESITA_PERSONA en los diez casos, que
«Siguiente» no es un envío, que el envío final sigue protegido igual que antes (una vez, sin reenvíos) y que ni el
veredicto ni la auditoría llevan valores de los campos.
Lo que NO prueba: portales reales, asistentes que guardan cada etapa en el servidor (ver docs/E14)."""
from __future__ import annotations

import json

import httpx
import pytest

from cauce_form_connector import etapas as ET
from cauce_form_connector.audit import AuditLog
from cauce_form_connector.engine import fill_form, safe_cli_mapping
from cauce_form_connector.envio import enviar_protegido
from cauce_form_connector.matcher import AMBIGUO_TXT, match_fields
from cauce_form_connector.models import SKIP_TYPES
from cauce_form_connector.operaciones import CONFIRMADA, RECHAZADA, OperacionBloqueada, RegistroOperaciones
from cauce_form_connector.page_inspector import BrowserSession
from lab_portal.servidor import ServidorPortal

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def nav():
    s = BrowserSession()
    s.start()
    yield s
    s.close()


@pytest.fixture()
def portal():
    s = ServidorPortal().iniciar()
    yield s
    s.detener()


def revisado(s: BrowserSession, row: dict) -> dict:
    """Lo que haría una persona al revisar el formulario recién abierto: cada campo que YA existe queda con su columna
    (mismo nombre) o marcado «sin dato» (None). Lo que aparezca después no lo ha revisado nadie."""
    return {f.key: (f.name if f.name in row else None) for f in s.inspect().all_fields if f.type not in SKIP_TYPES}


def recorrer(s: BrowserSession, url: str, row: dict, mapping=None, **kw):
    s.open_url(url)
    mapa = revisado(s, row) if mapping is None else dict(mapping)
    kw.setdefault("delay_ms", 0)
    return ET.rellenar_por_etapas(s, mapa, row, **kw)


def valor(s: BrowserSession, selector: str) -> str:
    return s.page.locator(selector).evaluate("e => e.value")


def enviado(s: BrowserSession) -> bool:
    return s.page.evaluate("document.body.dataset.enviado === 'si'")


def necesita(inf: dict, motivo: str, etapa=None) -> dict:
    v = inf["veredicto"]
    assert v["veredicto"] == ET.NECESITA_PERSONA and v["motivo"] == motivo, v
    assert not inf["lista_para_envio"]
    if etapa is not None:
        assert v["etapa"] == etapa, v
    return v


def listo(rep, inf) -> None:
    v = inf["veredicto"]
    assert v["veredicto"] == ET.PUEDE_CONTINUAR and v["motivo"] == ET.LISTO_PARA_ENVIAR, (v, inf["etapas"])
    assert inf["lista_para_envio"] and rep.ok and rep.stopped_before_submit


ASISTENTE = {"expediente": "EXP-7001", "nombre": "Zzmarta Ficticia", "correo": "zz.marta@example.test",
             "telefono": "55 1000 7001", "tipo": "alta"}


# ------------------------------------------------------------------ 1 · varias etapas
def test_01_asistente_recorre_las_etapas_y_se_detiene_antes_de_enviar(nav, lab_url, tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    rep, inf = recorrer(nav, lab_url("14_asistente_etapas.html"), ASISTENTE, audit=audit)
    listo(rep, inf)
    entradas = [e for e in inf["etapas"] if e["entrada"]]
    assert [e["paso"] for e in entradas] == [1, 2, 3] and all(e["total"] == 3 for e in entradas)
    assert [e["veredicto"]["veredicto"] for e in inf["etapas"]] == [ET.PUEDE_CONTINUAR] * len(inf["etapas"])
    assert valor(nav, "#expediente") == "EXP-7001" and valor(nav, "#correo") == "zz.marta@example.test"
    assert valor(nav, "#tipo") == "alta"
    # «Siguiente» no es un envío, y el motor no pulsó «Enviar»
    assert not enviado(nav) and nav.submit_events == [] and nav.escrituras_vistas == []
    assert nav.page.locator("#enviar").is_visible() and nav.relleno_ok and nav.submit_armed
    # ni el informe ni la auditoría llevan valores
    texto = json.dumps(inf, ensure_ascii=False) + (tmp_path / "audit.jsonl").read_text("utf-8")
    assert "Zzmarta" not in texto and "zz.marta" not in texto and "7001" not in texto
    assert '"etapas_fin"' in texto and '"etapa_evaluada"' in texto


def test_01_un_dato_no_valido_detiene_en_su_etapa_y_no_se_puede_enviar(nav, lab_url, tmp_path):
    rep, inf = recorrer(nav, lab_url("14_asistente_etapas.html"), {**ASISTENTE, "correo": "zz-sin-arroba"})
    v = necesita(inf, "ERROR_DE_VALIDACION", etapa=2)
    assert v["campos"] == ["asistente::correo"] and not rep.ok
    assert nav.page.locator("#siguiente").is_visible() and not nav.page.locator("#enviar").is_visible()
    reg = RegistroOperaciones(tmp_path)
    with pytest.raises(PermissionError):
        enviar_protegido(nav, "ENVIAR", reg, reg.huella(ASISTENTE))
    assert reg.lista(10) == [] and not enviado(nav)


def test_01_sin_recorrido_el_boton_de_envio_oculto_no_se_pulsa(nav, lab_url, tmp_path):
    """Relleno clásico (una sola pasada) sobre un asistente: solo ve la primera etapa. ENVIAR se niega ANTES de abrir
    ninguna operación, porque el botón de envío no está a la vista."""
    nav.open_url(lab_url("14_asistente_etapas.html"))
    rep = fill_form(nav, revisado(nav, ASISTENTE), ASISTENTE, delay_ms=0)
    assert rep.ok                                           # la etapa visible quedó bien…
    reg = RegistroOperaciones(tmp_path)
    with pytest.raises(LookupError):                        # …pero no hay nada que enviar todavía
        enviar_protegido(nav, "ENVIAR", reg, reg.huella(ASISTENTE))
    assert reg.lista(10) == [] and not enviado(nav) and nav.submit_events == []


def test_01_envio_final_protegido_una_vez_y_sin_reenvio(nav, portal, tmp_path):
    url = portal.url + "/lab/14_asistente_etapas.html"
    reg = RegistroOperaciones(tmp_path)
    rep, inf = recorrer(nav, url, ASISTENTE)
    listo(rep, inf)
    assert portal.portal.estadisticas()["peticiones_post"] == 0          # dos «Siguiente» y ningún envío
    out = enviar_protegido(nav, "ENVIAR", reg, reg.huella(ASISTENTE))
    assert out["operacion"]["estado"] == CONFIRMADA and out["operacion"]["folio"].startswith("LAB-")
    assert out["veredicto"]["veredicto"] == ET.PUEDE_CONTINUAR and out["veredicto"]["motivo"] == ET.ENVIO_CONFIRMADO
    with pytest.raises(PermissionError):                                 # aprobación de un solo uso
        enviar_protegido(nav, "ENVIAR", reg, reg.huella(ASISTENTE))
    rep, inf = recorrer(nav, url, ASISTENTE)                             # se recorre otra vez…
    listo(rep, inf)
    with pytest.raises(OperacionBloqueada):                              # …y el registro lo bloquea: ya consta
        enviar_protegido(nav, "ENVIAR", reg, reg.huella(ASISTENTE))
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 1 and st["duplicados"] == 0 and st["peticiones_post"] == 1, st


def test_01_captcha_a_mitad_del_recorrido_detiene_sin_escribir(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("14_asistente_etapas.html?captcha=2"), ASISTENTE)
    necesita(inf, "CAPTCHA_O_CONTROL_DE_SEGURIDAD", etapa=2)
    assert valor(nav, "#expediente") == "EXP-7001"          # la etapa 1 se rellenó
    assert valor(nav, "#correo") == "" and valor(nav, "#telefono") == ""   # en la del CAPTCHA no se escribió nada
    assert not enviado(nav) and nav.relleno_ok is False


def test_captcha_del_laboratorio_4_necesita_persona(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("04_captcha_simulado.html"), {"email": "zz@example.test"})
    necesita(inf, "CAPTCHA_O_CONTROL_DE_SEGURIDAD", etapa=1)
    assert valor(nav, "#email") == "" and rep.results == []


# ------------------------------------------------------------------ 2 · campos condicionales
EMPRESA = {"tipo_solicitante": "empresa", "correo": "zz.empresa@example.test", "razon_social": "Zzejemplo Laboratorio SL",
           "tiene_representante": "si", "representante": "Zzrepresentante Ficticio"}


def test_02_campos_condicionales_se_rellenan_al_aparecer(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("15_campos_condicionales.html"), EMPRESA)
    listo(rep, inf)
    assert valor(nav, "#razon_social") == "Zzejemplo Laboratorio SL"
    assert valor(nav, "#representante") == "Zzrepresentante Ficticio"       # apareció al marcar la casilla
    assert {r.field_key for r in rep.results if r.discovered_late} >= {"condicional::razon_social", "condicional::representante"}
    assert not enviado(nav)


def test_02_obligatorio_condicional_sin_dato_necesita_persona(nav, lab_url):
    row = {k: v for k, v in EMPRESA.items() if k != "representante"}
    rep, inf = recorrer(nav, lab_url("15_campos_condicionales.html"), row)
    v = necesita(inf, "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO", etapa=1)
    assert v["campos"] == ["condicional::representante"] and valor(nav, "#representante") == ""


# ------------------------------------------------------------------ 3 · listas dependientes
DOMICILIO = {"provincia": "Valdeluna", "municipio": "Puente Claro", "calle": "Calle Zzficticia 12"}


@pytest.mark.parametrize("consulta", ["?retardo=900", "?retardo=1200&indicador=no"])
def test_03_lista_dependiente_espera_a_que_cargue(nav, lab_url, consulta):
    rep, inf = recorrer(nav, lab_url("16_listas_dependientes.html" + consulta), DOMICILIO)
    listo(rep, inf)
    assert valor(nav, "#provincia") == "VL" and valor(nav, "#municipio") == "VL02"


def test_03_municipio_que_no_esta_en_la_lista_cargada(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("16_listas_dependientes.html?retardo=300"), {**DOMICILIO, "municipio": "Peña Alta"},
                        espera_listas_ms=1000)
    v = necesita(inf, "LISTA_DEPENDIENTE_SIN_OPCION", etapa=1)
    assert v["campos"] == ["domicilio::municipio"] and valor(nav, "#municipio") == ""


def test_03_provincia_sin_municipios(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("16_listas_dependientes.html?retardo=300"), {**DOMICILIO, "provincia": "Isla Quieta"},
                        espera_listas_ms=1000)
    v = necesita(inf, "LISTA_DEPENDIENTE_SIN_OPCION", etapa=1)
    assert v["campos"] == ["domicilio::municipio"]


# ------------------------------------------------------------------ 4 · validaciones dinámicas
VALIDADO = {"correo": "zz.valida@example.test", "codigo_postal": "01234", "edad": "34"}


def test_04_validaciones_dinamicas_con_datos_validos(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("17_validaciones_dinamicas.html"), VALIDADO)
    listo(rep, inf)
    assert [e["paso"] for e in inf["etapas"] if e["entrada"]] == [1, 2]


def test_04_error_al_salir_del_campo(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("17_validaciones_dinamicas.html"), {**VALIDADO, "correo": "zz.valida@otro.example"})
    v = necesita(inf, "ERROR_DE_VALIDACION", etapa=1)
    assert v["campos"] == ["validado::correo"] and "example.test" in v["detalle"]
    assert "zz.valida" not in json.dumps(inf)               # el veredicto no repite el valor
    assert nav.page.locator("#indicador").inner_text() == "Paso 1 de 2"


def test_04_error_al_pulsar_siguiente(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("17_validaciones_dinamicas.html"), {**VALIDADO, "edad": "16"})
    v = necesita(inf, "ERROR_DE_VALIDACION", etapa=1)
    assert "mayor de edad" in v["detalle"]
    assert nav.page.locator("#indicador").inner_text() == "Paso 1 de 2" and not enviado(nav)


# ------------------------------------------------------------------ 5 · obligatorios que aparecen después
def test_05_obligatorio_que_aparece_tras_una_etapa(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("18_obligatorios_tardios.html"), {"nombre": "Zzadulta Ficticia", "edad": "30"})
    v = necesita(inf, "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO", etapa=2)
    assert v["campos"] == ["tardios::numero_socio"]
    rep, inf = recorrer(nav, lab_url("18_obligatorios_tardios.html"),
                        {"nombre": "Zzadulta Ficticia", "edad": "30", "numero_socio": "SOC-0042"})
    listo(rep, inf)                                          # con un dato inequívoco (mismo nombre) sí continúa
    assert valor(nav, "#numero_socio") == "SOC-0042"


def test_05_obligatorio_que_aparece_tras_una_validacion(nav, lab_url):
    menor = {"nombre": "Zzmenor Ficticio", "edad": "15", "numero_socio": "SOC-0043"}
    rep, inf = recorrer(nav, lab_url("18_obligatorios_tardios.html"), menor)
    v = necesita(inf, "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO", etapa=1)
    assert v["campos"] == ["tardios::tutor_nombre"] and valor(nav, "#tutor_nombre") == ""
    rep, inf = recorrer(nav, lab_url("18_obligatorios_tardios.html"), {**menor, "tutor_nombre": "Zztutora Ficticia"})
    listo(rep, inf)
    assert valor(nav, "#tutor_nombre") == "Zztutora Ficticia" and valor(nav, "#numero_socio") == "SOC-0043"


# ------------------------------------------------------------------ 6 · estructura que cambia entre etapas
PERSONA = {"tipo_solicitante": "persona", "p_nombre": "Zzpersona", "p_apellidos": "Zzficticia Prueba",
           "correo": "zz.persona@example.test"}


def test_06_cambio_de_estructura_frente_al_recorrido_aprobado(nav, lab_url):
    url = lab_url("19_estructura_cambiante.html")
    rep, inf = recorrer(nav, url, PERSONA)
    listo(rep, inf)
    ruta = inf["ruta"]
    assert [e["etapa"] for e in ruta] == [1, 2, 3] and ruta[1]["campos"] == ["variable::p_apellidos", "variable::p_nombre"]
    rep, inf = recorrer(nav, url, PERSONA, etapas_aprobadas=ruta)        # mismo camino: coincide
    listo(rep, inf)
    empresa = {"tipo_solicitante": "empresa", "e_razon_social": "Zzempresa SL", "e_cif": "ZZ0000000",
               "e_persona_contacto": "Zzcontacto", "correo": "zz.empresa@example.test"}
    rep, inf = recorrer(nav, url, empresa, etapas_aprobadas=ruta)        # otra rama: campos con otros ids y nombres
    v = necesita(inf, "ESTRUCTURA_CAMBIO", etapa=2)
    assert "variable::e_cif" in v["campos"] and "variable::p_nombre" in v["campos"]
    assert valor(nav, "#e_razon_social") == "" and valor(nav, "#e_cif") == ""   # no se escribió nada en esa etapa


def test_06_sin_recorrido_aprobado_los_campos_nuevos_sin_dato_necesitan_persona(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("19_estructura_cambiante.html"),
                        {"tipo_solicitante": "empresa", "correo": "zz.empresa@example.test"})
    v = necesita(inf, "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO", etapa=2)
    assert set(v["campos"]) == {"variable::e_razon_social", "variable::e_cif", "variable::e_persona_contacto"}


# ------------------------------------------------------------------ 7 · navegación hacia atrás
ATRAS = {"nombre": "Zzvuelve Ficticia", "correo": "zz.vuelve@example.test", "tipo": "alta", "telefono": "55 1000 7007"}


def test_07_volver_atras_conserva_los_valores(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("20_navegacion_atras.html"), ATRAS, comprobar_vuelta=True)
    listo(rep, inf)
    assert inf["etapas"][0]["vuelta_atras"] == "conserva"
    assert valor(nav, "#nombre") == "Zzvuelve Ficticia" and valor(nav, "#telefono") == "55 1000 7007"


def test_07_volver_atras_pierde_los_valores(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("20_navegacion_atras.html?volver=pierde"), ATRAS, comprobar_vuelta=True)
    v = necesita(inf, "VALORES_PERDIDOS_AL_VOLVER")
    assert set(v["campos"]) == {"atras::nombre", "atras::correo", "atras::tipo"}
    assert valor(nav, "#telefono") == "" and not enviado(nav)   # no siguió escribiendo ni reescribió por su cuenta
    assert valor(nav, "#nombre") == ""


# ------------------------------------------------------------------ 8 · mensajes de error (formulario y «servidor»)
TRAMITE = {"expediente": "EXP-7008", "nombre": "Zzerror Ficticia", "correo": "zz.error@example.test"}


def test_08_error_general_del_formulario(nav, portal):
    rep, inf = recorrer(nav, portal.url + "/lab/21_mensajes_de_error.html", {**TRAMITE, "expediente": "EXP-00001"})
    v = necesita(inf, "ERROR_DE_VALIDACION", etapa=1)
    assert "no existe en el laboratorio" in v["detalle"]
    assert portal.portal.estadisticas()["peticiones_post"] == 0


@pytest.mark.parametrize("fallo,estados,motivos", [
    ("error_validacion", (RECHAZADA,), ("ERROR_DE_VALIDACION",)),
    ("error_500", (RECHAZADA, "incierta"), ("ERROR_TRAS_ENVIAR", "RESULTADO_INCIERTO")),
])
def test_08_error_del_servidor_tras_enviar_no_se_reintenta(nav, portal, tmp_path, fallo, estados, motivos):
    reg = RegistroOperaciones(tmp_path)
    rep, inf = recorrer(nav, portal.url + "/lab/21_mensajes_de_error.html", TRAMITE)
    listo(rep, inf)
    portal.portal.fallos.extend([{"tipo": fallo, "segundos": 0}] * 2)
    out = enviar_protegido(nav, "ENVIAR", reg, reg.huella(TRAMITE), acuse_espera_s=6)
    assert out["operacion"]["estado"] in estados, out
    assert out["veredicto"]["veredicto"] == ET.NECESITA_PERSONA and out["veredicto"]["motivo"] in motivos, out
    with pytest.raises(PermissionError):
        enviar_protegido(nav, "ENVIAR", reg, reg.huella(TRAMITE))        # nada de reintentos con la misma aprobación
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 0 and st["peticiones_post"] == 1, st


# ------------------------------------------------------------------ 9 · caducidad de sesión
SESION = {"nombre": "Zzsesion Ficticia De Laboratorio", "correo": "zz.sesion@example.test"}


@pytest.mark.parametrize("consulta", ["?ttl=1", "?ttl=1&modo=redirige"])
def test_09_sesion_caducada_antes_de_empezar(nav, lab_url, consulta):
    nav.open_url(lab_url("22_caducidad_sesion.html" + consulta))
    mapa = revisado(nav, SESION)
    nav.page.wait_for_timeout(1600)
    rep, inf = ET.rellenar_por_etapas(nav, mapa, SESION, delay_ms=0)
    necesita(inf, "SESION_CADUCADA", etapa=1)
    assert rep.results == [] and not enviado(nav)
    if "redirige" not in consulta:
        assert valor(nav, "#nombre") == ""


def test_09_sesion_que_caduca_durante_el_relleno(nav, lab_url):
    nav.open_url(lab_url("22_caducidad_sesion.html?ttl=2"))
    mapa = revisado(nav, SESION)
    rep, inf = ET.rellenar_por_etapas(nav, mapa, SESION, delay_ms=120)   # 32 caracteres × 120 ms > 2 s
    necesita(inf, "SESION_CADUCADA")
    assert not rep.ok and nav.relleno_ok is False and not enviado(nav)


def test_09_sin_caducar_continua(nav, lab_url):
    rep, inf = recorrer(nav, lab_url("22_caducidad_sesion.html?ttl=600"), SESION)
    listo(rep, inf)


def test_09_el_servidor_rechaza_el_envio_por_sesion_caducada(nav, portal, tmp_path):
    reg = RegistroOperaciones(tmp_path)
    portal.portal.caducidad_s = 1.0
    rep, inf = recorrer(nav, portal.url + "/lab/21_mensajes_de_error.html", TRAMITE)
    listo(rep, inf)
    nav.page.wait_for_timeout(1500)
    out = enviar_protegido(nav, "ENVIAR", reg, reg.huella(TRAMITE), acuse_espera_s=6)
    assert out["operacion"]["estado"] == RECHAZADA and "sesion_caducada" in out["operacion"]["motivo"], out
    assert out["veredicto"]["motivo"] == "SESION_CADUCADA" and out["veredicto"]["veredicto"] == ET.NECESITA_PERSONA
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 0 and st["peticiones_post"] == 1, st


# ------------------------------------------------------------------ 10 · campos ambiguos
CONTACTO = {"nombre": "Zzambigua Ficticia", "telefono": "55 1000 7010", "correo": "zz.ambigua@example.test"}


def test_10_las_propuestas_no_eligen_entre_campos_ambiguos(nav, lab_url):
    nav.open_url(lab_url("23_campos_ambiguos.html"))
    props = {m.field_key: m for m in match_fields(nav.inspect().all_fields, list(CONTACTO))}
    for a, b, col in (("ambiguo::t_nom", "ambiguo::c_nom", "nombre"), ("ambiguo::t_tel", "ambiguo::c_tel", "telefono")):
        assert props[a].status == props[b].status == "revisar", (props[a], props[b])
        assert props[a].column == col and props[b].column is None       # la columna se propone una sola vez
        assert AMBIGUO_TXT in props[a].reason and AMBIGUO_TXT in props[b].reason
    assert props["ambiguo::correo"].status == "auto"
    mapa, pendientes = safe_cli_mapping(list(props.values()), {})
    assert mapa == {"ambiguo::correo": "correo"} and pendientes == ["ambiguo::t_nom", "ambiguo::t_tel"]


def test_10_el_relleno_no_adivina_entre_campos_ambiguos(nav, lab_url):
    nav.open_url(lab_url("23_campos_ambiguos.html"))
    mapa, _ = safe_cli_mapping(match_fields(nav.inspect().all_fields, list(CONTACTO)), {})
    rep, inf = ET.rellenar_por_etapas(nav, mapa, CONTACTO, delay_ms=0)
    v = necesita(inf, "CAMPO_AMBIGUO", etapa=1)
    assert set(v["campos"]) == {"ambiguo::t_nom", "ambiguo::c_nom", "ambiguo::t_tel", "ambiguo::c_tel"}
    assert [valor(nav, s) for s in ("#t_nom", "#c_nom", "#t_tel", "#c_tel")] == [""] * 4
    assert valor(nav, "#correo") == "zz.ambigua@example.test"
    # con la decisión de una persona (correspondencia explícita) ya no hay ambigüedad
    explicito = {**mapa, "ambiguo::t_nom": "nombre", "ambiguo::t_tel": "telefono", "ambiguo::c_nom": None, "ambiguo::c_tel": None}
    rep, inf = recorrer(nav, lab_url("23_campos_ambiguos.html"), CONTACTO, mapping=explicito)
    v = necesita(inf, "CAMPO_OBLIGATORIO_SIN_DATO", etapa=1)             # los de contacto son obligatorios y no hay dato
    assert set(v["campos"]) == {"ambiguo::c_nom", "ambiguo::c_tel"} and valor(nav, "#t_nom") == "Zzambigua Ficticia"


# ------------------------------------------------------------------ analizador (solo lectura)
def test_analizador_informa_complejidad_y_veredicto_sin_tocar_la_pagina(tmp_path, portal):
    import concurrent.futures as cf
    from cauce_form_connector import analizador_formularios as modulo
    from integ_helpers import settings_para
    cfg = settings_para(tmp_path)

    class A:                # el analizador abre su propio navegador: en otro hilo, como lo hace el CLI (aquí el hilo
        informe_markdown = staticmethod(modulo.informe_markdown)    # principal ya tiene el de `nav`)

        @staticmethod
        def analizar_url(*a, **k):
            with cf.ThreadPoolExecutor(1) as ex:
                return ex.submit(modulo.analizar_url, *a, **k).result()
    exp = {"nombre": "Zzanalisis Ficticia", "telefono": "5510007011", "correo": "zz.analisis@example.test"}

    inf = A.analizar_url(portal.url + "/lab/23_campos_ambiguos.html", autorizado=False, settings=cfg, expediente=exp)
    assert inf["veredicto"]["veredicto"] == ET.NECESITA_PERSONA and inf["veredicto"]["motivo"] == "CAMPO_AMBIGUO"
    tel = {c["clave"]: c for c in inf["campos"] if c["clave"].endswith("_tel")}
    assert all(c["decision"] == "revisar" and c["ambiguo_con"] for c in tel.values()), tel
    assert "telefono" not in inf["perfil_borrador"]["campos_expediente"].values()
    assert "correo" in inf["perfil_borrador"]["campos_expediente"].values()
    assert "CAMPO_AMBIGUO" in A.informe_markdown(inf)

    inf = A.analizar_url(portal.url + "/lab/14_asistente_etapas.html", autorizado=False, settings=cfg)
    assert inf["veredicto"]["veredicto"] == ET.PUEDE_CONTINUAR
    assert inf["complejidad"]["varias_etapas"] and "VARIAS_ETAPAS" in inf["veredicto"]["condiciones"]
    assert "asistente::correo" in inf["complejidad"]["obligatorios_ocultos"]

    inf = A.analizar_url(portal.url + "/lab/16_listas_dependientes.html", autorizado=False, settings=cfg)
    assert inf["complejidad"]["listas_dependientes"] == ["domicilio::municipio"]

    inf = A.analizar_url(portal.url + "/lab/22_caducidad_sesion.html", autorizado=False, settings=cfg)
    assert inf["complejidad"]["caducidad_de_sesion"] and "CADUCIDAD_DE_SESION" in inf["veredicto"]["condiciones"]
    inf = A.analizar_url(portal.url + "/lab/22_caducidad_sesion.html?caducada=1", autorizado=False, settings=cfg)
    assert inf["veredicto"]["motivo"] == "SESION_CADUCADA"

    inf = A.analizar_url(portal.url + "/lab/04_captcha_simulado.html", autorizado=False, settings=cfg)
    assert inf["veredicto"]["motivo"] == "CAPTCHA_O_CONTROL_DE_SEGURIDAD"
    st = portal.portal.estadisticas()
    assert st["peticiones_post"] == 0 and st["recibidos"] == 0           # el análisis no envió nada


# ------------------------------------------------------------------ interfaz local (API) y modalidades
@pytest.fixture()
def puesto(portal, tmp_path, monkeypatch):
    from servidor_app import servir
    from cauce_form_connector.url_policy import UrlPolicy
    monkeypatch.setenv("CAUCE_FORMS_DATA_DIR", str(tmp_path / "forms"))
    monkeypatch.setenv("CAUCE_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("CAUCE_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CAUCE_NE_SESSION_TOKEN_FILE", "")
    monkeypatch.setenv("CAUCE_TYPING_DELAY_MS", "0")
    monkeypatch.setenv("CAUCE_FORMS_AUTOMATICA", "1")
    from cauce_form_connector.web import app as web
    app = web.create_app()
    ws = app.state.ws
    ctx = servir(app)
    base = ctx.__enter__()
    s = ws.browser()
    pol = UrlPolicy(allow_file=False)

    def abrir(url, row):
        ws.worker.run(lambda: s.open_url(pol.check(url, False), pol.guard(False)))
        ws.analysis = ws.worker.run(s.inspect)
        ws.rows = [dict(row)]
        return {f.key: (f.name if f.name in row else None) for f in ws.analysis.all_fields if f.type not in SKIP_TYPES}
    yield ws, base, abrir
    ws.close()
    ctx.__exit__(None, None, None)


def test_api_relleno_por_etapas_y_envio_supervisado(puesto, portal):
    ws, base, abrir = puesto
    url = portal.url + "/lab/14_asistente_etapas.html"
    mapa = abrir(url, {**ASISTENTE, "correo": "zz-sin-arroba"})
    r = httpx.post(base + "/api/fill", json={"mapping": mapa, "row_index": 0, "reload_first": False, "delay_ms": 0,
                                            "por_etapas": True}, timeout=90)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["etapas"]["veredicto"]["motivo"] == "ERROR_DE_VALIDACION" and not d["report"]["ok"]
    t = httpx.get(base + "/api/trabajo").json()
    assert t["ultimo_relleno"]["veredicto"]["veredicto"] == ET.NECESITA_PERSONA and not t["ultimo_relleno"]["ok"]
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60)
    assert r.status_code == 403 and "ERROR_DE_VALIDACION" in r.text
    assert portal.portal.estadisticas()["peticiones_post"] == 0

    mapa = abrir(url, ASISTENTE)
    r = httpx.post(base + "/api/fill", json={"mapping": mapa, "row_index": 0, "reload_first": False, "delay_ms": 0,
                                            "por_etapas": True, "comprobar_vuelta": True}, timeout=90)
    d = r.json()
    assert d["etapas"]["lista_para_envio"] and d["etapas"]["veredicto"]["motivo"] == ET.LISTO_PARA_ENVIAR, d["etapas"]
    r = httpx.post(base + "/api/profiles", json={"name": "asistente_lab", "mapping": mapa})
    assert r.status_code == 200, r.text
    guardado = ws.profiles.load("asistente_lab")
    assert [e["etapa"] for e in guardado["etapas"]] == [1, 2, 3]         # el recorrido verificado queda en el perfil
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60)
    assert r.status_code == 200, r.text
    assert r.json()["operacion"]["estado"] == "confirmada" and r.json()["veredicto"]["motivo"] == ET.ENVIO_CONFIRMADO
    assert httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60).status_code == 403
    # mismo expediente otra vez, ahora con el recorrido del perfil: se rellena, pero el registro no deja repetirlo
    mapa = abrir(url, ASISTENTE)
    r = httpx.post(base + "/api/fill", json={"mapping": mapa, "row_index": 0, "reload_first": False, "delay_ms": 0,
                                            "por_etapas": True, "perfil_etapas": "asistente_lab"}, timeout=90)
    assert r.json()["etapas"]["lista_para_envio"], r.text
    r = httpx.post(base + "/api/submit", json={"phrase": "ENVIAR"}, timeout=60)
    assert r.status_code == 409, r.text
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 1 and st["duplicados"] == 0 and st["peticiones_post"] == 1, st
    eventos = (ws.audit.path.read_text("utf-8"))
    assert "Zzmarta" not in eventos and "zz.marta" not in eventos and "zz-sin-arroba" not in eventos


def test_la_automatica_sigue_apagada_y_no_recorre_asistentes(puesto, portal, monkeypatch):
    from cauce_form_connector.settings import Settings
    monkeypatch.delenv("CAUCE_FORMS_AUTOMATICA", raising=False)
    assert Settings().automatica_permitida is False                      # por defecto, apagada
    ws, base, abrir = puesto                                             # este puesto SÍ la permite
    mapa = abrir(portal.url + "/lab/14_asistente_etapas.html", ASISTENTE)
    assert httpx.post(base + "/api/modalidad", json={"modalidad": "automatica"}).status_code == 200
    r = httpx.post(base + "/api/auto/iniciar", json={"mapping": mapa, "filas": [0], "frase": "INICIAR AUTOMATICA"})
    assert r.status_code == 403 and "portal propio" in r.text            # un asistente no es automatizable
    assert portal.portal.estadisticas()["peticiones_post"] == 0


# ------------------------------------------------------------------ veredicto tras el envío (sin navegador)
@pytest.mark.parametrize("op,valor_,motivo", [
    ({"estado": "confirmada", "motivo": "acuse_verificado"}, "PUEDE_CONTINUAR", "ENVIO_CONFIRMADO"),
    ({"estado": "incierta", "motivo": "portal_sin_constancia"}, "NECESITA_PERSONA", "RESULTADO_INCIERTO"),
    ({"estado": "en_curso", "motivo": None}, "NECESITA_PERSONA", "RESULTADO_INCIERTO"),
    ({"estado": "rechazada", "motivo": "portal_rechazo_capacidad"}, "NECESITA_PERSONA", "ERROR_TRAS_ENVIAR"),
    ({"estado": "rechazada", "motivo": "portal_rechazo_sesion_caducada"}, "NECESITA_PERSONA", "SESION_CADUCADA"),
    ({"estado": "no_enviada", "motivo": "sin_envio_observado"}, "NECESITA_PERSONA", "ENVIO_NO_REALIZADO"),
    ({}, "NECESITA_PERSONA", "RESULTADO_INCIERTO"),
])
def test_veredicto_de_envio(op, valor_, motivo):
    v = ET.veredicto_de_envio(op)
    assert (v["veredicto"], v["motivo"]) == (valor_, motivo)


def test_e14_argumentos_de_chromium_ahorran_memoria_y_se_pueden_apagar(monkeypatch):
    from cauce_form_connector import page_inspector as pi
    monkeypatch.delenv("CAUCE_CHROMIUM_AHORRO", raising=False)
    monkeypatch.delenv("CAUCE_CHROMIUM_SIN_GPU", raising=False)
    a = pi.argumentos_chromium()
    assert "--disable-extensions" in a and "--disable-gpu" not in a
    assert not any(x.startswith(("--no-sandbox", "--disable-web-security", "--user-data-dir", "--disable-site-isolation")) for x in a)
    monkeypatch.setenv("CAUCE_CHROMIUM_SIN_GPU", "1")
    assert "--disable-gpu" in pi.argumentos_chromium()
    monkeypatch.setenv("CAUCE_CHROMIUM_AHORRO", "0")
    assert pi.argumentos_chromium() == []
