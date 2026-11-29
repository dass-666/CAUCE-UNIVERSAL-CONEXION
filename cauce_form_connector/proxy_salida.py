"""Salida a Internet por el proxy AUTENTICADO de Monitor (E13, `monitoreo/conector/proxy_salida.py`).

Si existe `CAUCE_PROXY_URL` (p. ej. http://127.0.0.1:9399), Chromium se lanza con ese proxy, usuario «cauce» y la clave
de la sesión. Las direcciones locales (127.0.0.1, localhost: portal de laboratorio, API de Monitor, Network Engine) no
pasan por él. Quien decide qué dominios se alcanzan es el proxy (solo CONNECT host:443 a dominios autorizados); Forms
además mantiene su propia lista de dominios.

La clave:
- llega en `CAUCE_PROXY_CLAVE` o, en `preparar`, en la PRIMERA LÍNEA de stdin;
- se retira del entorno del proceso nada más leerla (el controlador de Playwright y Chromium no la heredan);
- no está en `Settings` (su `repr` sale en trazas de error), ni en registros, auditoría o respuestas.

Falla cerrado: con `CAUCE_PROXY_URL` y sin clave, no se arranca ningún navegador.

Python: Forms solo hace peticiones HTTP propias a direcciones LOCALES (acuse del portal propio y Network Engine), y
nunca por el proxy del sistema. No hay peticiones de Python a hosts externos; si alguna vez las hubiera, deberán ir por
este proxy (`abridor_externo()`) o no hacerse.
"""
from __future__ import annotations

import base64
import os
import threading
import urllib.request
from typing import Any, Optional
from urllib.parse import urlsplit

VARIABLE_URL = "CAUCE_PROXY_URL"
VARIABLE_CLAVE = "CAUCE_PROXY_CLAVE"
USUARIO = "cauce"
BYPASS = "127.0.0.1,localhost"
_LOCALES = ("127.0.0.1", "localhost")

_lock = threading.Lock()
_clave: Optional[str] = None


class ProxyNoDisponible(RuntimeError):
    """Hay proxy configurado pero falta la clave o la dirección no es válida: no se sale a Internet."""


def url() -> Optional[str]:
    v = (os.environ.get(VARIABLE_URL) or "").strip()
    if not v:
        return None
    u = urlsplit(v)
    if u.scheme != "http" or u.hostname not in _LOCALES or not u.port or u.path not in ("", "/") or u.username:
        raise ProxyNoDisponible(f"{VARIABLE_URL} debe ser http://127.0.0.1:<puerto> (el proxy de Monitor en este equipo).")
    return f"http://{u.hostname}:{u.port}"


def fijar_clave(clave: str) -> None:
    global _clave
    c = (clave or "").strip()
    if not c or len(c) > 512 or any(ch in c for ch in "\r\n\0"):
        raise ProxyNoDisponible("Clave del proxy no válida.")
    with _lock:
        _clave = c


def clave() -> Optional[str]:
    """La clave de la sesión. La primera vez se toma de la variable y se RETIRA del entorno."""
    global _clave
    with _lock:
        if _clave is None:
            v = os.environ.pop(VARIABLE_CLAVE, None)
            if v and v.strip():
                _clave = v.strip()
        return _clave


def hay_clave() -> bool:
    return clave() is not None


def para_chromium() -> Optional[dict[str, Any]]:
    """Opción `proxy` de `chromium.launch`, o None si no hay proxy configurado. Sin clave: ProxyNoDisponible."""
    u = url()
    if u is None:
        return None
    c = clave()
    if not c:
        raise ProxyNoDisponible("Hay proxy de salida configurado pero no llegó su clave: no se abre el navegador.")
    return {"server": u, "username": USUARIO, "password": c, "bypass": BYPASS}


def abridor_externo() -> urllib.request.OpenerDirector:
    """Para una petición de Python a un host EXTERNO: solo por el proxy autenticado; sin proxy, no se hace."""
    u = url()
    c = clave()
    if u is None or not c:
        raise ProxyNoDisponible("Sin proxy de salida autenticado no se hacen peticiones a hosts externos.")
    op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": u, "https": u}))
    op.addheaders = [("Proxy-Authorization",
                      "Basic " + base64.b64encode(f"{USUARIO}:{c}".encode("utf-8")).decode("ascii"))]
    return op


def _olvidar() -> None:
    """Solo pruebas."""
    global _clave
    with _lock:
        _clave = None
