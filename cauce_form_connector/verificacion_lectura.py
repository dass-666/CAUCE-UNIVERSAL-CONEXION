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
    "verificacion": {"url": "/index.php/api/v1/appointments", "parametro": "q", "con": "customer",
                     "dato": "correo", "campo_dato": "customer.email", "campo_id": "id", "campo_alta": "book",
                     "prefijo_folio": "EA"}
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urljoin, urlsplit

CLAVES = {"url", "parametro", "con", "dato", "campo_dato", "campo_id", "campo_alta", "prefijo_folio"}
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


def buscar(url_formulario: str, verif: dict, valor: str, token: str, desde: Optional[str] = None) -> dict:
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
        return {"resultado": "una", "folio": f"{verif.get('prefijo_folio') or 'VER'}-{ident}"[:32], "coincidencias": 1}
    return {"resultado": "ninguna" if not cand else "varias", "coincidencias": len(cand)}
