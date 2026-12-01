"""E16 · Teléfonos internacionales: el campo VISIBLE y el valor que RECIBE el portal.

Los componentes de teléfono internacional (intl-tel-input y similares) muestran un campo con el número y un selector
de país, pero lo que envían al servidor es otro valor: un campo OCULTO que el componente rellena (p. ej. «+52…») solo
cuando el número le parece válido. Si el componente no valida (falta su biblioteca, el número no le cuadra), el campo
visible se ve bien y el portal recibe un teléfono VACÍO.

Por eso, tras escribir un teléfono, Forms comprueba también ese valor interno (solo lectura):
- si el campo visible tiene un compañero oculto (atributo `data-hidden-input-id`, o un oculto dentro del componente
  `.iti`), su valor tiene que contener las cifras del número escrito;
- si está vacío o es otro, el campo queda «con diferencias» (no se envía) con el motivo y, si la página lo muestra, su
  mensaje de error («Invalid number»).
Forms nunca escribe en el campo oculto: lo rellena el propio componente de la página o no se envía.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .matcher import field_concept
from .models import FieldDescriptor

COMPANERO_JS = r"""(sel) => {
  let e = null; try { e = document.querySelector(sel); } catch (_) {}
  if (!e) return null;
  let h = null;
  const id = e.getAttribute('data-hidden-input-id');
  if (id) h = document.getElementById(id);
  const iti = e.closest('.iti, .intl-tel-input');
  if (!h && iti) h = iti.querySelector('input[type=hidden]')
    || (iti.nextElementSibling && iti.nextElementSibling.matches('input[type=hidden]') ? iti.nextElementSibling : null);
  if (!h || h === e) return null;
  const textos = (n) => n ? [...n.querySelectorAll('.text-danger, .invalid-feedback, .iti__error, [role=alert]')]
    .map((x) => (x.innerText || '').trim()).filter((t) => t.length > 2 && t.length < 120) : [];
  const err = [...new Set([...textos(h.parentElement), ...textos(iti && iti.parentElement)])].slice(0, 2);
  const pref = iti ? ((iti.querySelector('.iti__selected-dial-code') || {}).textContent || '').trim() : '';
  return {valor: h.value || '', error: err, prefijo: pref.slice(0, 8)};
}"""


def es_telefono(f: FieldDescriptor) -> bool:
    return f.type == "tel" or field_concept(f)[0] == "telefono"


def comprobar(pagina: Any, f: FieldDescriptor, escrito: str) -> Optional[str]:
    """None si no hay componente con valor interno, o si el valor interno corresponde al número escrito. Si no, el
    motivo (sin el número)."""
    if not es_telefono(f):
        return None
    try:
        r = pagina.evaluate(COMPANERO_JS, f.selector)
    except Exception:  # noqa: BLE001  sin lectura no se afirma nada (el campo visible ya se verificó)
        return None
    if not r:
        return None
    cifras, interno = re.sub(r"\D", "", escrito or ""), re.sub(r"\D", "", r.get("valor") or "")
    pagina_dice = f" La página indica: «{r['error'][0]}»." if r.get("error") else ""
    if not interno:
        return ("El portal no recibiría el teléfono: el componente telefónico no aceptó el número (su valor interno "
                "está vacío)." + pagina_dice)
    if not cifras or not interno.endswith(cifras[-min(len(cifras), 10):]):
        return "El valor que recibiría el portal no corresponde al número escrito (componente telefónico)." + pagina_dice
    return None
