"""Credenciales de la API local de Forms.

Dos credenciales distintas, con alcances distintos:

- **Testigo de sesión de la interfaz** (`X-Cauce-Sesion`): lo tiene solo quien abrió la interfaz de este puesto (va en
  el fragmento `#sesion=` de su dirección). Es el único que autoriza acciones que cambian estado: importar, corregir y
  aprobar perfiles, analizar, cargar datos, rellenar, enviar, cambiar de modalidad, lotes, cerrar. También da acceso a
  los valores y a la auditoría.
- **Secreto de Monitor** (`X-Cauce-Monitor`): opcional. Se define con `CAUCE_MONITOR_SECRETO` (texto) o
  `CAUCE_MONITOR_SECRETO_FILE` (archivo). Autoriza SOLO las rutas que usa Monitor (`RUTAS_MONITOR`); nunca aprobar,
  importar ni cambiar de modalidad. Enviar, solo el expediente preparado y con la frase ENVIAR que la persona escribe en
  Monitor (E15, `/api/expediente/enviar`). Con el secreto definido esas rutas exigen una de las dos credenciales; sin
  él siguen abiertas como en E13 (compatibilidad con un Monitor que aún no lo envía).

El secreto se lee una vez y se RETIRA del entorno (los procesos hijos, Playwright y Chromium no lo heredan). No está en
`Settings` (su `repr` sale en trazas), ni en registros, auditoría o respuestas. Con él, Forms puede además demostrar a
Monitor quién es: a `X-Cauce-Reto: <nonce>` responde `X-Cauce-Prueba: hex(HMAC-SHA256(secreto, nonce))`.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
from pathlib import Path
from typing import Optional

VARIABLE, VARIABLE_ARCHIVO = "CAUCE_MONITOR_SECRETO", "CAUCE_MONITOR_SECRETO_FILE"
CABECERA_SESION, CABECERA_MONITOR = "x-cauce-sesion", "x-cauce-monitor"
CABECERA_RETO, CABECERA_PRUEBA = "x-cauce-reto", "X-Cauce-Prueba"
_RETO = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_PERFIL = re.compile(r"^/api/perfiles-formulario/[^/]+$")
PREPARAR = "/api/expediente/preparar"
ENVIAR_EXPEDIENTE = "/api/expediente/enviar"   # E15: la confirmación supervisada que la persona escribe en Monitor

_lock = threading.Lock()
_secreto: Optional[bytes] = None


class SecretoNoValido(RuntimeError):
    """El secreto de Monitor está configurado pero no se puede usar: Forms no arranca la API a medias."""


def secreto_monitor() -> Optional[bytes]:
    """El secreto (bytes) o None. Si alguna de las dos variables existe, se lee, se retira del entorno y sustituye al
    anterior. Un archivo ilegible o un secreto vacío o demasiado corto es un error: falla cerrado."""
    global _secreto
    with _lock:
        texto = os.environ.pop(VARIABLE, None)
        archivo = os.environ.pop(VARIABLE_ARCHIVO, None)
        if texto is None and archivo:
            try:
                texto = Path(archivo).read_text(encoding="utf-8")
            except OSError as exc:
                raise SecretoNoValido(f"No se pudo leer {VARIABLE_ARCHIVO} ({type(exc).__name__}).") from None
        if texto is not None:
            s = texto.strip()
            if not 16 <= len(s) <= 512 or any(ch in s for ch in "\r\n\0"):
                raise SecretoNoValido("El secreto de Monitor debe tener entre 16 y 512 caracteres, en una sola línea.")
            _secreto = s.encode("utf-8")
        return _secreto


def _olvidar() -> None:
    """Solo pruebas."""
    global _secreto
    with _lock:
        _secreto = None


def _igual(dado: Optional[str], esperado: bytes) -> bool:
    return hmac.compare_digest((dado or "").encode("utf-8"), esperado)


def ruta_de_monitor(metodo: str, ruta: str) -> bool:
    """Las únicas rutas para las que vale el secreto de Monitor."""
    if metodo == "POST":
        return ruta in (PREPARAR, ENVIAR_EXPEDIENTE)
    if metodo == "GET":
        return ruta in ("/api/perfiles-formulario", "/api/modalidad", "/api/operaciones") or bool(_PERFIL.match(ruta))
    return False


def decidir(metodo: str, ruta: str, cabeceras, sesion: str, secreto: Optional[bytes]) -> Optional[int]:
    """None si la petición puede pasar; 401 si falta la credencial; 403 si la que trae no vale para esa ruta."""
    if not ruta.startswith("/api/"):
        return None
    con_sesion = _igual(cabeceras.get(CABECERA_SESION), sesion.encode("utf-8"))
    if con_sesion:
        return None
    hay = bool(cabeceras.get(CABECERA_SESION) or cabeceras.get(CABECERA_MONITOR))
    if ruta_de_monitor(metodo, ruta):
        if secreto is None:
            return None                              # compatibilidad E13: sin secreto definido, como hasta ahora
        if _igual(cabeceras.get(CABECERA_MONITOR), secreto):
            return None
        return 403 if hay else 401
    cambia_estado = metodo not in ("GET", "HEAD", "OPTIONS")
    if cambia_estado or ruta == "/api/audit":        # la auditoría es de la interfaz del puesto
        return 403 if hay else 401
    return None


def prueba(cabeceras, secreto: Optional[bytes]) -> Optional[str]:
    """Respuesta al reto de Monitor, o None (sin secreto, sin reto o reto mal formado)."""
    reto = cabeceras.get(CABECERA_RETO) or ""
    if secreto is None or not _RETO.match(reto):
        return None
    return hmac.new(secreto, reto.encode("ascii"), hashlib.sha256).hexdigest()
