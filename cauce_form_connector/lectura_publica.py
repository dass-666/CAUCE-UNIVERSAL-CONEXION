"""E15 · Páginas públicas: la MISMA regla en Forms que en Monitor.

- Analizar (solo lectura, un formulario que no se rellena ni se envía) una página externa NO registrada se admite si es
  https y su robots.txt admite la lectura automática de esa dirección. Si no se puede saber, no.
- Rellenar, preparar, aprobar u operar sigue exigiendo el dominio registrado («Estado de Cauce → Dominios autorizados»).
- Con el puesto aislado (``CAUCE_PROXY_URL``) Forms no tiene red propia: se lo pregunta al proxy de Monitor, que lo comprueba
  con su red y, si se pide (`conceder`), deja a ESTA sesión abrir túneles a ese host unos minutos. Sin aislar, Forms lo
  comprueba él mismo (mismo agente, mismas reglas).
- Un CAPTCHA, inicio de sesión o una respuesta 401/403/407/429 detienen el análisis: nunca se reintenta ni se rodea.

También decide si el DESTINO DE ENVÍO de un formulario está restringido (dominio no registrado o robots.txt que no admite
esa dirección): un perfil así no se aprueba ni prepara.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Optional
from urllib import robotparser
from urllib.parse import urlencode, urlsplit

from . import proxy_salida

AGENTE = "CauceObservador"
LOCALES = {"localhost", "127.0.0.1", "::1"}
REGISTRO = "«Estado de Cauce → Dominios autorizados»"


class LecturaNoAdmitida(ValueError):
    pass


def _robots_directo(url: str, timeout_s: float = 10.0) -> tuple[bool, str]:
    u = urlsplit(url)
    rp = robotparser.RobotFileParser()
    try:
        r = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            urllib.request.Request(f"{u.scheme}://{u.netloc}/robots.txt", headers={"User-Agent": AGENTE}), timeout=timeout_s)
        rp.parse(r.read(200_000).decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, f"{u.hostname} cierra la lectura automática (robots.txt responde {e.code})"
        rp.parse([])
    except (OSError, ValueError):
        return False, "no se pudo comprobar si el sitio admite lectura automática (robots.txt)"
    if rp.can_fetch(AGENTE, url):
        return True, "robots.txt admite la lectura automática"
    return False, f"{u.hostname} no admite lectura automática de esa dirección (robots.txt)"


def comprobar(url: str, conceder: bool = False, timeout_s: float = 20.0) -> tuple[bool, str]:
    """(admite, motivo). Con el puesto aislado, lo responde el proxy de Monitor (y concede el túnel si se pide)."""
    u = urlsplit(url or "")
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not host or host in LOCALES or u.username or u.password:
        return False, "un sitio externo debe ser https://dominio/…, sin usuario ni contraseña"
    if proxy_salida.url() is None:
        return _robots_directo(url)
    try:
        op = proxy_salida.abridor_externo()
        q = urlencode({"url": url, "conceder": "1" if conceder else "0"})
        with op.open(f"http://cauce-lectura.invalid/comprobar?{q}", timeout=timeout_s) as r:
            d = json.loads(r.read(20_000) or b"{}")
        return bool(d.get("admite")), str(d.get("motivo") or "")
    except (OSError, ValueError, proxy_salida.ProxyNoDisponible):
        return False, "el puesto no pudo comprobar si el sitio admite lectura automática (robots.txt)"


def destino_restringido(action_url: str, registrado, cache: Optional[dict] = None) -> str:
    """'' si el destino de envío se puede usar para operar; si no, el motivo. `registrado(host)` dice si el dominio está
    registrado. Un destino local (laboratorio) o desconocido (sin action) no se marca aquí."""
    u = urlsplit(action_url or "")
    host = (u.hostname or "").lower()
    if not host or host in LOCALES or u.scheme not in ("http", "https"):
        return ""
    if cache is not None and action_url in cache:
        return cache[action_url]
    if u.scheme != "https":
        motivo = f"el formulario envía a {host} sin https"
    elif not registrado(host):
        motivo = f"el formulario envía a {host}, que no está registrado en {REGISTRO}"
    else:
        ok, m = comprobar(action_url)
        motivo = "" if ok else f"destino de envío {host}{u.path or '/'}: {m}"
    if cache is not None:
        cache[action_url] = motivo
    return motivo


def restriccion_de_perfil(analisis, claves, registrado) -> str:
    """Motivo si el formulario que contiene los campos del perfil envía a un destino restringido ('' si no)."""
    claves = set(claves)
    cache: dict = {}
    for fd in getattr(analisis, "forms", []) or []:
        if fd.action_url and any(f.key in claves for f in fd.fields):
            m = destino_restringido(fd.action_url, registrado, cache)
            if m:
                return m
    return ""
