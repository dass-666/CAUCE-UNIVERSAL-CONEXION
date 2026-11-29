"""Incidencia de la demo física (EXP-11001): «Persona Ficticia Demo 1» quedó como «Persona Fictic».

Causa reproducida: el foco sale del campo a mitad del tecleo (p. ej. un clic de la persona en la ventana) y el
escritor seguía pulsando teclas a ciegas, que iban a otro sitio. Aquí la página mueve el foco al llegar a 14
caracteres, como lo haría ese clic. Datos ficticios, página de laboratorio propia.
"""
import pytest

from cauce_form_connector.models import FieldDescriptor
from cauce_form_connector.sequential_typer import FillError, SequentialTyper

pytestmark = pytest.mark.browser

VALOR = "Persona Ficticia Demo 1"
# La página roba el foco hacia #apellidos cuando #nombre llega a 14 caracteres (veces = cuántas veces lo hace)
ROBAR_FOCO_JS = """(veces) => {
  window.__robos = 0;
  const n = document.querySelector('#nombre');
  n.addEventListener('input', () => {
    if (n.value.length === 14 && window.__robos < veces) { window.__robos++; document.querySelector('#apellidos').focus(); }
  });
}"""


def _campo():
    return FieldDescriptor(key="k", selector="#nombre", tag="input", type="text")


def test_foco_perdido_una_vez_se_reescribe_completo_sin_teclas_en_otro_campo(session, lab_url):
    session.open_url(lab_url("01_tradicional.html"))
    session.page.evaluate(ROBAR_FOCO_JS, 1)
    t = SequentialTyper(session.page, delay_ms=0)
    t.type_text(_campo(), VALOR)
    assert session.page.input_value("#nombre") == VALOR
    assert session.page.input_value("#apellidos") == ""          # ninguna tecla fue a parar a otro campo
    assert t.reintentos_por_foco == 1


def test_foco_perdido_dos_veces_se_detiene_con_mensaje_claro(session, lab_url):
    session.open_url(lab_url("01_tradicional.html"))
    session.page.evaluate(ROBAR_FOCO_JS, 99)
    t = SequentialTyper(session.page, delay_ms=0)
    with pytest.raises(FillError) as e:
        t.type_text(_campo(), VALOR)
    assert "perdió el foco" in str(e.value) and "no toque la ventana" in str(e.value)
    assert session.page.input_value("#apellidos") == ""
    assert session.page.input_value("#nombre") != VALOR          # la verificación posterior lo marcará


def test_sin_robo_de_foco_no_cambia_nada(session, lab_url):
    session.open_url(lab_url("01_tradicional.html"))
    t = SequentialTyper(session.page, delay_ms=0)
    t.type_text(_campo(), VALOR)
    assert session.page.input_value("#nombre") == VALOR and t.reintentos_por_foco == 0


def test_reescritura_por_foco_llega_al_informe_y_a_la_auditoria(session, lab_url, tmp_path):
    """Regresión (demo E12): `reintentos_por_foco` se quedaba en el escritor y no se veía en el informe ni en la auditoría."""
    import json

    from cauce_form_connector.audit import AuditLog
    from cauce_form_connector.engine import fill_form

    session.open_url(lab_url("01_tradicional.html"))
    session.page.evaluate(ROBAR_FOCO_JS, 1)
    audit = AuditLog(str(tmp_path / "audit.jsonl"))
    clave = next(f.key for f in session.inspect().all_fields if f.name == "nombre")
    rep = fill_form(session, {clave: "nombre"}, {"nombre": VALOR}, delay_ms=0, audit=audit)
    r = next(x for x in rep.results if x.field_key == clave)
    assert r.status in ("ok", "ok_normalizado") and r.focus_retries == 1
    assert "se reescribió tras perder el foco" in r.detail
    assert rep.to_dict()["results"][0]["focus_retries"] == 1
    eventos = [json.loads(l) for l in (tmp_path / "audit.jsonl").read_text("utf-8").splitlines()]
    assert any(e["event"] == "field_focus_lost" and e["field_key"] == clave and e["focus_retries"] == 1 for e in eventos)
    assert any(e["event"] == "field_filled" and e.get("focus_retries") == 1 for e in eventos)
    assert VALOR not in (tmp_path / "audit.jsonl").read_text("utf-8")      # sin valores en la auditoría
