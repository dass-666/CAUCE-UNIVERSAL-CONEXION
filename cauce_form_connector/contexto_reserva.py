"""E16 · Contexto de sesión de una reservación (fecha, hora, personas y demás condiciones).

En aplicaciones web dinámicas (p. ej. Livewire, React) las condiciones de la reservación NO van en el formulario de datos:
viven en la sesión del servidor y la página solo las MUESTRA («Fecha 03 Dec 2026 · Hora 09:05 am · 3 personas»). Si Cauce
abre el paso de datos directamente, o la sesión cambia entre etapas, la reservación puede salir con otra fecha.

El perfil APROBADO declara dónde se leen esas condiciones (`contexto`), y Forms:
- las lee al preparar (si alguna no se puede leer, no rellena nada);
- si Monitor o la persona dicen cuáles deben ser (`contexto_esperado`, o la `fecha_solicitada` del expediente), exige
  que coincidan;
- las vuelve a leer en CADA etapa y justo antes de ENVIAR: si cambiaron o dejaron de verse, se detiene;
- las guarda en la operación para conciliarlas después con el registro del sistema de destino.

Solo LECTURA de la página: no se pulsa ni se escribe nada. Los valores son condiciones de la reservación (fecha, hora,
número de personas, servicio, lugar), no datos personales.

Perfil:
    "contexto": {"fecha": "rotulo:Date", "hora": "rotulo:Time", "personas": "rotulo:Number of guests"}
Cada valor es «rotulo:<texto visible del rótulo>» (el valor es lo que se muestra junto a ese rótulo) o un selector CSS,
opcionalmente con «@atributo».
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .verificacion_lectura import _plano, fecha_iso, hora_24

DIMENSIONES = ("fecha", "hora", "personas", "servicio", "lugar")
_ROTULO = "rotulo:"


class ContextoInvalido(ValueError):
    pass


def validar(v: Any) -> Optional[dict]:
    if v is None:
        return None
    if (not isinstance(v, dict) or not v or set(v) - set(DIMENSIONES)
            or not all(isinstance(x, str) and 0 < len(x) <= 200 and "\n" not in x for x in v.values())):
        raise ContextoInvalido("contexto: {dimensión: «rotulo:Texto» o selector CSS}; dimensiones: "
                               + ", ".join(DIMENSIONES))
    for k, s in v.items():
        if s.startswith(_ROTULO) and not s[len(_ROTULO):].strip():
            raise ContextoInvalido(f"contexto.{k}: falta el texto del rótulo")
    return dict(v)


# Solo lectura. Por rótulo: el elemento visible cuyo texto propio ES el rótulo (sin «:» ni «*»); el valor es su hermano
# siguiente, el <dd> de un <dt>, el control de un <label for>, o el texto que sigue al rótulo en su contenedor.
LEER_JS = r"""(specs) => {
  const norm = (t) => (t || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[:*]/g, ' ').replace(/\s+/g, ' ').trim();
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const texto = (e) => e.matches('input,select,textarea') ? (e.tagName === 'SELECT' ? ((e.selectedOptions[0] || {}).textContent || e.value) : e.value) : e.innerText;
  const out = {};
  for (const [k, s] of Object.entries(specs)) {
    let v = null;
    if (s.startsWith('rotulo:')) {
      const r = norm(s.slice(7));
      const cands = [...document.querySelectorAll('body *')].filter((e) => !['SCRIPT', 'STYLE', 'OPTION'].includes(e.tagName)
        && norm([...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ')) === r && vis(e));
      for (const e of cands) {
        let val = null;
        if (e.tagName === 'LABEL' && e.htmlFor) { const c = document.getElementById(e.htmlFor); if (c) val = texto(c); }
        if (!val && e.tagName === 'DT') { const d = e.nextElementSibling; if (d && d.tagName === 'DD') val = d.innerText; }
        if (!val) { let n = e.nextElementSibling; while (n && !vis(n)) n = n.nextElementSibling; if (n) val = texto(n); }
        if (!val && e.parentElement) {
          const todo = (e.parentElement.innerText || '').trim(), propio = (e.innerText || '').trim();
          if (todo.startsWith(propio)) val = todo.slice(propio.length);
        }
        if (val && val.trim()) { v = val; break; }
      }
    } else {
      const i = s.lastIndexOf('@'); const sel = i > 0 ? s.slice(0, i) : s, attr = i > 0 ? s.slice(i + 1) : null;
      let e = null; try { e = document.querySelector(sel); } catch (_) {}
      if (e) v = attr ? e.getAttribute(attr) : texto(e);
    }
    if (v && String(v).trim()) out[k] = String(v).replace(/\s+/g, ' ').trim().slice(0, 120);
  }
  return out;
}"""


def normalizar(dim: str, texto: Any) -> Optional[str]:
    """Valor comparable de una dimensión: fecha AAAA-MM-DD, hora HH:MM, personas (número); el resto, texto plano."""
    if texto in (None, ""):
        return None
    if dim == "fecha":
        return fecha_iso(texto)
    if dim == "hora":
        return hora_24(texto)
    if dim == "personas":
        m = re.search(r"\d{1,4}", str(texto))
        return str(int(m.group(0))) if m else None
    t = _plano(texto)[:60]
    return t or None


def leer(pagina: Any, spec: Optional[dict]) -> tuple[dict, list[str]]:
    """(valores normalizados, dimensiones que no se pudieron leer o entender). Sin spec: ({}, [])."""
    if not spec:
        return {}, []
    try:
        crudo = pagina.evaluate(LEER_JS, spec) or {}
    except Exception:  # noqa: BLE001  página navegando o cerrada: nada legible
        crudo = {}
    valores, ilegibles = {}, []
    for k in spec:
        v = normalizar(k, crudo.get(k))
        if v is None:
            ilegibles.append(k)
        else:
            valores[k] = v
    return valores, ilegibles


def esperado_de(expediente: Optional[dict], explicito: Optional[dict], spec: Optional[dict]) -> dict:
    """Lo que la reservación DEBE tener: lo que dicen Monitor o la persona (`contexto_esperado`) y, para la fecha, la
    `fecha_solicitada` del expediente si no se dijo otra. Solo dimensiones que el perfil sabe leer."""
    out = {}
    for k, v in (explicito or {}).items():
        if k in DIMENSIONES and spec and k in spec:
            n = normalizar(k, v)
            if n is None:
                raise ContextoInvalido(f"contexto_esperado.{k}: valor no reconocible")
            out[k] = n
    if spec and "fecha" in spec and "fecha" not in out and isinstance(expediente, dict):
        n = normalizar("fecha", expediente.get("fecha_solicitada"))
        if n:
            out["fecha"] = n
    return out


def diferencias(a: dict, b: dict) -> list[str]:
    """Dimensiones presentes en `a` cuyo valor en `b` falta o es otro."""
    return sorted(k for k, v in a.items() if b.get(k) != v)


# Propuesta para el asistente (solo lectura): pares «rótulo → valor mostrado» fuera de los campos del formulario.
PARES_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const propio = (e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const e of document.querySelectorAll('body *')) {
    if (['SCRIPT', 'STYLE', 'OPTION', 'LABEL', 'BUTTON', 'A', 'SELECT', 'TEXTAREA', 'INPUT'].includes(e.tagName)) continue;
    if (e.closest('nav, footer, header, button, a, select, [role=listbox], [role=option]')) continue;
    const r = propio(e);
    if (!r || r.length > 40 || e.children.length > 1 || !vis(e)) continue;
    let n = e.nextElementSibling; while (n && !vis(n)) n = n.nextElementSibling;
    if (!n || n.matches('input,select,textarea') || n.querySelector('input,select,textarea')) continue;
    const v = (n.innerText || '').replace(/\s+/g, ' ').trim();
    if (v && v.length <= 40) out.push({rotulo: r.replace(/[:*]\s*$/, '').trim(), valor: v});
    if (out.length >= 60) break;
  }
  return out;
}"""
_ROT = {"fecha": re.compile(r"\b(fecha|date|dia|day)\b"), "hora": re.compile(r"\b(hora|time|horario)\b"),
        "personas": re.compile(r"guest|person|people|comensal|pax|asistente|invitad"),
        "servicio": re.compile(r"\b(servicio|service|tramite)\b"), "lugar": re.compile(r"\b(location|sucursal|oficina|sede|lugar)\b")}


def proponer(pagina: Any) -> dict:
    """{dimensión: {"spec": "rotulo:…", "ejemplo": valor}} con los pares que la página MUESTRA y se entienden."""
    try:
        pares = pagina.evaluate(PARES_JS) or []
    except Exception:  # noqa: BLE001
        return {}
    out: dict = {}
    for p in pares:
        rot = _plano(p.get("rotulo"))
        for dim, patron in _ROT.items():
            if dim in out or not patron.search(rot):
                continue
            if normalizar(dim, p.get("valor")) is None:
                continue
            out[dim] = {"spec": _ROTULO + str(p.get("rotulo"))[:60], "ejemplo": str(p.get("valor"))[:40]}
            break
    return out


def comprobar(pagina: Any, ctx: Optional[dict]) -> Optional[str]:
    """Relectura (cada etapa y antes de ENVIAR). None si sigue igual; si no, el motivo (sin datos personales)."""
    if not ctx or not ctx.get("spec"):
        return None
    ahora, ilegibles = leer(pagina, ctx["spec"])
    if ilegibles:
        return "ya no se ve: " + ", ".join(ilegibles)
    dif = diferencias(ctx.get("inicial") or {}, ahora)
    return ("cambió: " + ", ".join(dif)) if dif else None
