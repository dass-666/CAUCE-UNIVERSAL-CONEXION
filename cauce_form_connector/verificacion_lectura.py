"""E15 · Verificación de un envío con una CONSULTA AUTORIZADA DE SOLO LECTURA del sistema de destino.

Para sitios sin acuse verificable (p. ej. Easy!Appointments), un envío queda «incierto». Este módulo lo concilia sin
reenviar nada: con la API oficial del sistema (declarada en el perfil APROBADO, en `verificacion`) busca el registro
que corresponde al expediente y, si hay EXACTAMENTE uno creado después del envío, la operación pasa a «confirmada» con
su identificador como folio. Cero o varios: sigue «incierta» (la ausencia de constancia no autoriza a repetir).

Reglas:
- Solo GET. No hay forma de hacer otra petición desde aquí.
- Solo al MISMO sitio (esquema, host y puerto) que el formulario aprobado.
- La credencial la guarda la persona en el puesto (carpeta de datos de la cuenta del puesto); nunca va al perfil, a
  la auditoría ni a las respuestas.
- Se busca por el dato del expediente que el perfil declara (p. ej. el correo) y se exige que coincida exactamente.

Perfil:
    "verificacion": {"url": "/index.php/api/v1/appointments", "parametro": "q", "con": "customer,provider",
                     "dato": "correo", "campo_dato": "customer.email", "campo_id": "id", "campo_alta": "book",
                     "prefijo_folio": "EA",
                     "comparar": {"nombres": "customer.first_name", "apellidos": "customer.last_name",
                                  "telefono": "customer.phone_number",
                                  "servicio": {"campo": "serviceId", "pagina": "#select-service"},
                                  "cita": {"campo": "start", "zona_campo": "provider.timezone",
                                           "pagina_fecha": ".flatpickr-day.selected@aria-label",
                                           "pagina_hora": ".selected-hour", "pagina_zona": "#select-timezone"}}}

Con `comparar`, además del correo se comprueban identidad, teléfono, servicio, fecha y hora cuando hay dato en ambos lados
(lo pedido se lee de la página justo antes de ENVIAR). Cualquier DISCREPANCIA deja la operación «incierta».
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urljoin, urlsplit

CLAVES = {"url", "parametro", "con", "dato", "campo_dato", "campo_id", "campo_alta", "prefijo_folio", "comparar"}
_COMPARAR = {"nombres", "apellidos", "telefono", "servicio", "cita", "personas"}
_CITA = {"campo", "campo_fecha", "campo_hora", "zona_campo", "pagina_fecha", "pagina_hora", "pagina_zona"}
_RUTA = re.compile(r"^/[A-Za-z0-9_./-]{1,200}$")
_NOMBRE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class VerificacionInvalida(ValueError):
    pass


def validar(v: Any) -> Optional[dict]:
    if v is None:
        return None
    if not isinstance(v, dict) or set(v) - CLAVES or not v.get("url") or not v.get("dato") or not v.get("campo_dato"):
        raise VerificacionInvalida("verificacion: claves url, dato, campo_dato (y opcionales parametro, con, campo_id, "
                                   "campo_alta, prefijo_folio)")
    if not _RUTA.match(str(v["url"])):
        raise VerificacionInvalida("verificacion.url: una ruta del MISMO sitio (/…), sin dominio ni consulta")
    comp = v.get("comparar")
    if comp is not None:
        if not isinstance(comp, dict) or set(comp) - _COMPARAR:
            raise VerificacionInvalida("verificacion.comparar: claves nombres, apellidos, telefono, servicio, cita")
        ok = all(isinstance(comp.get(k, ""), str) and len(comp.get(k, "")) <= 200 for k in ("nombres", "apellidos", "telefono", "personas"))
        sv, ct = comp.get("servicio"), comp.get("cita")
        ok = ok and (sv is None or (isinstance(sv, dict) and set(sv) <= {"campo", "pagina"} and all(isinstance(x, str) and 0 < len(x) <= 200 for x in sv.values()) and "campo" in sv and "pagina" in sv))
        # E16: inicio en UN campo («campo») o fecha y hora en campos SEPARADOS («campo_fecha» + «campo_hora»); lo pedido se
        # lee de la página («pagina_fecha»/«pagina_hora») o del contexto de la reservación del perfil
        ok = ok and (ct is None or (isinstance(ct, dict) and set(ct) <= _CITA
                                    and (("campo" in ct) != ("campo_fecha" in ct and "campo_hora" in ct))
                                    and not (("campo_fecha" in ct) ^ ("campo_hora" in ct))
                                    and all(isinstance(x, str) and 0 < len(x) <= 200 for x in ct.values())))
        if not ok:
            raise VerificacionInvalida("verificacion.comparar: definición no válida (textos de hasta 200 caracteres; servicio {campo, pagina}; cita {campo | campo_fecha + campo_hora, pagina_fecha?, pagina_hora?, zona_campo?, pagina_zona?}; personas: ruta)")
    pref = str(v.get("prefijo_folio") or "VER")
    if not re.fullmatch(r"[A-Z0-9]{2,8}", pref):
        raise VerificacionInvalida("verificacion.prefijo_folio: 2 a 8 mayúsculas o dígitos")
    return dict(v)


# ------------------------------------------------------------------------------- credencial (solo en el puesto)
def _ruta_credencial(data_dir: Any, perfil: str) -> Path:
    if not _NOMBRE.match(perfil or ""):
        raise VerificacionInvalida("perfil no válido")
    d = Path(data_dir) / "verificadores"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{perfil}.json"


def guardar_credencial(data_dir: Any, perfil: str, token: str) -> None:
    t = (token or "").strip()
    if not t or len(t) > 512 or any(c in t for c in "\r\n\0 "):
        raise VerificacionInvalida("credencial no válida")
    p = _ruta_credencial(data_dir, perfil)
    p.write_text(json.dumps({"bearer": t}), "utf-8")
    try:
        from .operaciones import proteger_archivo
        proteger_archivo(p)                      # solo la cuenta del puesto
    except Exception:  # noqa: BLE001
        pass


def hay_credencial(data_dir: Any, perfil: str) -> bool:
    try:
        return _ruta_credencial(data_dir, perfil).exists()
    except VerificacionInvalida:
        return False


def _leer_credencial(data_dir: Any, perfil: str) -> Optional[str]:
    try:
        return json.loads(_ruta_credencial(data_dir, perfil).read_text("utf-8")).get("bearer")
    except (OSError, ValueError, VerificacionInvalida):
        return None


# ------------------------------------------------------------------------------- consulta
def _campo(o: Any, ruta: str) -> Any:
    for p in (ruta or "").split("."):
        if not isinstance(o, dict):
            return None
        o = o.get(p)
    return o


def _get(url: str, token: str, timeout_s: float = 15.0) -> Any:
    """La ÚNICA petición que hace este módulo: un GET (sin cuerpo), sin proxy del sistema."""
    req = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    assert req.get_method() == "GET"
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout_s) as r:
        return json.loads(r.read(2_000_000) or b"null")


def _instante(v: Any) -> Optional[datetime]:
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------------------- qué se pidió al enviar (sin datos personales)
# Se lee de la página JUSTO ANTES del clic de ENVIAR: el servicio elegido, el día, la hora y la zona en la que la página la
# escribe. Se guarda en la operación para compararlo después con el registro del sistema de destino.
_LEER_JS = """(specs) => { const out = {}; for (const [k, s] of Object.entries(specs)) {
  const i = s.lastIndexOf("@"); const sel = i > 0 ? s.slice(0, i) : s, attr = i > 0 ? s.slice(i + 1) : null;
  let e = null; try { e = document.querySelector(sel); } catch (_) {}
  if (!e) continue;
  const v = attr ? e.getAttribute(attr) : (e.matches("input,select,textarea") ? e.value : e.textContent);
  if (v) out[k] = String(v).trim().slice(0, 80); } return out; }"""
_MES = {n: i for i, grupo in enumerate((("enero", "january"), ("febrero", "february"), ("marzo", "march"), ("abril", "april"),
        ("mayo", "may"), ("junio", "june"), ("julio", "july"), ("agosto", "august"), ("septiembre", "september"),
        ("octubre", "october"), ("noviembre", "november"), ("diciembre", "december")), 1) for n in grupo}
# E16: abreviaturas («03 Dec 2026», «3 dic. 2026»). Solo cuentan JUNTO al día y al año (ver fecha_iso): «mar» puede ser
# «martes» y «sat» un sábado.
_MES_CORTO = {"ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "jun": 6, "jul": 7, "ago": 8, "aug": 8,
              "sep": 9, "sept": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12, "dec": 12}


def _plano(t: Any) -> str:
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(t or "")) if not unicodedata.combining(c)).casefold().split())


def fecha_iso(texto: Any) -> Optional[str]:
    t = _plano(texto).replace(",", " ")
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        pal = [re.sub(r"^(\d{1,2})(st|nd|rd|th|º|°)$", r"\1", w) for w in re.sub(r"\bde(l)?\b", " ", t.replace(".", " ")).split()]
        # E16: día, mes y año SEGUIDOS (en cualquiera de los tres órdenes habituales), con el mes completo o abreviado
        mes = lambda w: _MES.get(w) or _MES_CORTO.get(w)  # noqa: E731
        for a, b, c in zip(pal, pal[1:], pal[2:]):
            trio = None
            if re.fullmatch(r"\d{1,2}", a) and mes(b) and re.fullmatch(r"\d{4}", c):
                trio = (int(c), mes(b), int(a))
            elif mes(a) and re.fullmatch(r"\d{1,2}", b) and re.fullmatch(r"\d{4}", c):
                trio = (int(c), mes(a), int(b))
            elif re.fullmatch(r"\d{4}", a) and mes(b) and re.fullmatch(r"\d{1,2}", c):
                trio = (int(a), mes(b), int(c))
            if trio:
                try:
                    return date(*trio).isoformat()
                except ValueError:
                    return None
        mo = next((_MES[w] for w in pal if w in _MES), None)
        nums = [int(re.sub(r"(st|nd|rd|th)$", "", w)) for w in pal if re.fullmatch(r"\d{1,4}(st|nd|rd|th)?", w)]
        y = next((n for n in nums if n > 1900), None)
        d = next((n for n in nums if 1 <= n <= 31), None)
        if not (mo and y and d):
            return None
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def hora_24(texto: Any) -> Optional[str]:
    m = re.search(r"(\d{1,2})[:.](\d{2})\s*(a\.?\s?m\.?|p\.?\s?m\.?)?", str(texto or "").lower())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2)), re.sub(r"[^ap]", "", (m.group(3) or "").replace("m", ""))
    if ap and not 1 <= h <= 12:
        return None
    if ap == "p" and h < 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}" if h <= 23 and mi <= 59 else None


def leer_cita(pagina: Any, comparar: Optional[dict]) -> Optional[dict]:
    """{servicio?, fecha?, hora?, zona?} leídos de la página (solo lectura). None si el perfil no declara nada."""
    comp = comparar or {}
    specs = {}
    if comp.get("servicio"):
        specs["servicio"] = comp["servicio"]["pagina"]
    ct = comp.get("cita") or {}
    for k, c in (("fecha", "pagina_fecha"), ("hora", "pagina_hora"), ("zona", "pagina_zona")):
        if ct.get(c):
            specs[k] = ct[c]
    if not specs:
        return None
    try:
        v = pagina.evaluate(_LEER_JS, specs) or {}
    except Exception:  # noqa: BLE001  sin lectura: la dimensión queda «no disponible»
        return None
    out = {}
    if v.get("servicio"):
        out["servicio"] = v["servicio"][:40]
    if fecha_iso(v.get("fecha")):
        out["fecha"] = fecha_iso(v["fecha"])
    if hora_24(v.get("hora")):
        out["hora"] = hora_24(v["hora"])
    if re.fullmatch(r"[A-Za-z]+(/[A-Za-z0-9_+-]+){1,2}|UTC", str(v.get("zona") or "")):
        out["zona"] = v["zona"]
    return out or None


# ------------------------------------------------------------------------------- comparación
def _cifras(t: Any) -> str:
    return re.sub(r"\D", "", str(t or ""))[-10:]


def _convertir(fecha: str, hora: str, desde: str, hacia: str) -> Optional[str]:
    try:
        d = datetime.fromisoformat(f"{fecha}T{hora}").replace(tzinfo=ZoneInfo(desde))
        return d.astimezone(ZoneInfo(hacia)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, ZoneInfoNotFoundError):
        return None


def comparar_registro(reg: Any, comparar: Optional[dict], esperado: dict, cita: Optional[dict]) -> dict:
    """{comprobado: [...], discrepancias: [...], no_disponible: [...]}: solo nombres de dimensiones, nunca valores. Una
    dimensión se comprueba cuando HAY dato en los dos lados. Sin dato de nuestro lado, «no disponible» (no confirma ni
    contradice). E16: si NOSOTROS enviamos el dato y el registro del servidor no lo trae, «ausentes»: el sistema de
    destino no guardó un dato que se le envió, así que la operación NO queda completamente verificada."""
    comp = comparar or {}
    ok, mal, nd, aus = [], [], [], []

    def juzgar(nombre: str, a: Any, b: Any) -> None:
        if a and not b:
            aus.append(nombre)
        elif not a or not b:
            nd.append(nombre)
        elif a == b:
            ok.append(nombre)
        else:
            mal.append(nombre)

    if comp.get("nombres") or comp.get("apellidos"):
        # identidad: nombre completo escrito frente al del registro (la partición nombre/apellidos del sistema puede diferir)
        mio = _plano(" ".join(x for x in (esperado.get("nombres"), esperado.get("apellidos")) if x) or esperado.get("nombre"))
        suyo = _plano(" ".join(str(_campo(reg, comp[k]) or "") for k in ("nombres", "apellidos") if comp.get(k)))
        juzgar("identidad", mio, suyo)
    if comp.get("telefono"):
        juzgar("telefono", _cifras(esperado.get("telefono")), _cifras(_campo(reg, comp["telefono"])))
    if comp.get("servicio"):
        v = _campo(reg, comp["servicio"]["campo"])
        juzgar("servicio", (cita or {}).get("servicio"), None if v is None else str(v))
    if comp.get("personas"):
        v = _campo(reg, comp["personas"])
        juzgar("personas", (cita or {}).get("personas"), str(int(v)) if isinstance(v, (int, float)) or
               (isinstance(v, str) and v.strip().isdigit()) else None)
    ct = comp.get("cita")
    if ct:
        if ct.get("campo"):
            inicio = str(_campo(reg, ct["campo"]) or "").replace("T", " ")[:16]
        else:
            # E16: fecha y hora en campos separados (p. ej. reserve_date «2026-12-03» y reserve_time «09:05:00»)
            f_, h_ = fecha_iso(_campo(reg, ct["campo_fecha"])), hora_24(_campo(reg, ct["campo_hora"]))
            inicio = f"{f_} {h_}" if f_ and h_ else ""
        c = cita or {}
        zr = _campo(reg, ct["zona_campo"]) if ct.get("zona_campo") else None
        zp = c.get("zona")
        pedido = None
        if c.get("fecha") and c.get("hora"):
            if not ct.get("zona_campo") and not ct.get("pagina_zona"):
                pedido = f"{c['fecha']} {c['hora']}"
            elif zr and zp:
                pedido = _convertir(c["fecha"], c["hora"], zp, str(zr))
        valido = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", inicio))
        juzgar("fecha", pedido[:10] if pedido else None, inicio[:10] if valido else None)
        juzgar("hora", pedido[11:] if pedido else None, inicio[11:] if valido else None)
    return {"comprobado": ok, "discrepancias": mal, "no_disponible": nd, "ausentes": aus}


def buscar(url_formulario: str, verif: dict, valor: str, token: str, desde: Optional[str] = None,
           esperado: Optional[dict] = None, cita: Optional[dict] = None) -> dict:
    """{'resultado': 'una'|'ninguna'|'varias'|'error', 'folio'?, 'coincidencias': n, 'error'?}. Solo GET, mismo sitio."""
    base = urlsplit(url_formulario)
    url = urljoin(f"{base.scheme}://{base.netloc}/", verif["url"].lstrip("/"))
    u = urlsplit(url)
    if (u.scheme, u.netloc) != (base.scheme, base.netloc):
        return {"resultado": "error", "error": "otro_sitio", "coincidencias": 0}
    q = {verif.get("parametro") or "q": valor}
    if verif.get("con"):
        q["with"] = verif["con"]
    try:
        datos = _get(url + "?" + urlencode(q), token)
    except urllib.error.HTTPError as e:
        return {"resultado": "error", "error": f"http_{e.code}", "coincidencias": 0}
    except (OSError, ValueError):
        return {"resultado": "error", "error": "sin_respuesta", "coincidencias": 0}
    lista = datos if isinstance(datos, list) else (datos or {}).get("data") if isinstance(datos, dict) else None
    if not isinstance(lista, list):
        return {"resultado": "error", "error": "respuesta_inesperada", "coincidencias": 0}
    objetivo = (valor or "").strip().lower()
    cand = [x for x in lista if str(_campo(x, verif["campo_dato"]) or "").strip().lower() == objetivo]
    t0 = _instante(desde)
    if t0 and verif.get("campo_alta"):
        # el registro tiene que ser POSTERIOR al envío (margen de 12 h por zonas horarias distintas en el destino)
        cand = [x for x in cand if (_instante(_campo(x, verif["campo_alta"])) or t0) >= t0 - timedelta(hours=12)]
    if len(cand) == 1:
        ident = re.sub(r"[^A-Za-z0-9]", "", str(_campo(cand[0], verif.get("campo_id") or "id") or ""))[:20].upper()
        if not ident:
            return {"resultado": "error", "error": "sin_identificador", "coincidencias": 1}
        comp = comparar_registro(cand[0], verif.get("comparar"), esperado or {}, cita)
        if comp["discrepancias"]:
            return {"resultado": "discrepancia", "coincidencias": 1, **comp}
        if comp["ausentes"]:
            # E16: el registro existe pero le falta un dato que se envió: no se da por verificado del todo
            return {"resultado": "incompleta", "coincidencias": 1, "folio_candidato": f"{verif.get('prefijo_folio') or 'VER'}-{ident}"[:32], **comp}
        return {"resultado": "una", "folio": f"{verif.get('prefijo_folio') or 'VER'}-{ident}"[:32], "coincidencias": 1, **comp}
    return {"resultado": "ninguna" if not cand else "varias", "coincidencias": len(cand)}
