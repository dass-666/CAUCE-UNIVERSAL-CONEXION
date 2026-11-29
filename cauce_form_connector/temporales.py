"""Carpeta temporal PROPIA de cada proceso de Forms y su borrado (E13, aislamiento).

Chromium (perfil de usuario, caché, archivos de sesión) y Python crean temporales en TEMP/TMP/TMPDIR. Con los
valores del sistema acabarían en el perfil de la cuenta, mezclados con los de otros programas, y tras un cierre
inesperado se quedarían allí. Con `activar()`:

- cada proceso usa `<CAUCE_FORMS_DATA_DIR>/tmp/run_<pid>_<azar>` (TEMP, TMP y TMPDIR de Python apuntan ahí) y cada
  navegador una subcarpeta `s_<azar>`: el controlador de Playwright arranca con TEMP/TMP/TMPDIR en ella y crea allí
  el perfil de Chromium y sus artefactos;
- al cerrar el navegador se borra su subcarpeta; al terminar el proceso, la carpeta entera;
- al arrancar se borran las carpetas de procesos que ya no existen (cierre inesperado, corte de luz, kill -9).
  Las de procesos vivos (otro Forms de la misma cuenta, p. ej. un `preparar` lanzado por Monitor) no se tocan.

Límites: «borrar» es borrar el archivo del sistema de archivos, no sobrescribirlo. En un SSD la sobrescritura no
garantiza nada (el controlador reubica bloques); la protección en reposo es el cifrado del disco (BitLocker), que
queda fuera de Forms. Si un archivo sigue abierto (Windows), se reintenta al siguiente arranque.
"""
from __future__ import annotations

import atexit
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

_lock = threading.Lock()
_actual: Optional[Path] = None
_PREFIJO = "run_"
_TMP_SISTEMA = tempfile.gettempdir()        # antes de cambiar TEMP/TMP/TMPDIR
if any(p.startswith(("cauce-forms-", "run_")) for p in Path(_TMP_SISTEMA).parts):
    # heredado de otro proceso de Forms (su carpeta temporal): se usa la del sistema, no una anidada
    _TMP_SISTEMA = "/tmp" if sys.platform != "win32" and Path("/tmp").is_dir() else _TMP_SISTEMA
# Linux/macOS: Chromium crea un socket en TMPDIR y la ruta de un socket no puede pasar de 107 caracteres. Si la
# carpeta de datos está muy anidada se usa una carpeta privada (0700) en el temporal del sistema, propia de esa
# carpeta de datos (mismo nombre en cada arranque, para poder barrerla). Windows no tiene ese límite.
_MAX_RAIZ_POSIX = 45


def _vivo(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            # 5 = acceso denegado: existe (de otra cuenta). 87 = no existe.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            k32.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 259                    # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def raiz(settings: Any) -> Path:
    r = Path(settings.data_dir).resolve() / "tmp"
    if sys.platform != "win32" and len(str(r)) > _MAX_RAIZ_POSIX:
        import hashlib
        h = hashlib.sha256(str(r).encode("utf-8")).hexdigest()[:10]
        r = Path(_TMP_SISTEMA) / f"cauce-forms-{os.getuid()}-{h}"
    return r


def _borrar(p: Path) -> bool:
    shutil.rmtree(p, ignore_errors=True)
    return not p.exists()


def barrer_huerfanas(settings: Any) -> dict:
    """Borra las carpetas temporales de procesos de Forms que ya no existen. Devuelve recuentos (sin rutas)."""
    r = raiz(settings)
    borradas = pendientes = 0
    if not r.is_dir():
        return {"borradas": 0, "pendientes": 0}
    for d in r.iterdir():
        if not d.is_dir() or not d.name.startswith(_PREFIJO) or (_actual is not None and d == _actual):
            continue
        try:
            pid = int(json.loads((d / "dueno.json").read_text("utf-8"))["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            pid = -1
        if pid > 0 and _vivo(pid):
            continue
        if _borrar(d):
            borradas += 1
        else:
            pendientes += 1
    return {"borradas": borradas, "pendientes": pendientes}


def activar(settings: Any) -> Path:
    """Idempotente: la primera llamada del proceso crea su carpeta, apunta TEMP/TMP/TMPDIR a ella y barre huérfanas."""
    global _actual
    with _lock:
        if _actual is not None and _actual.is_dir():
            return _actual
        r = raiz(settings)
        r.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            os.chmod(r, 0o700)
        d = r / f"{_PREFIJO}{os.getpid()}_{secrets.token_hex(3)}"
        d.mkdir()
        (d / "dueno.json").write_text(json.dumps({"pid": os.getpid(), "inicio": time.time()}), "utf-8")
        _actual = d
        for k in ("TEMP", "TMP", "TMPDIR"):
            os.environ[k] = str(d)
        # Fijado explícitamente: si se dejara en None, Python lo «descubriría» de nuevo leyendo TEMP justo cuando un
        # navegador arranca con TEMP en SU subcarpeta (que se borra al cerrarlo), y openpyxl y compañía fallarían
        # después con PermissionError/FileNotFoundError (hallazgo de la CI de Windows).
        tempfile.tempdir = str(d)
        barrer_huerfanas(settings)
        atexit.register(liberar)
        return d


def actual() -> Optional[Path]:
    return _actual


def para_sesion(settings: Any) -> Path:
    """Subcarpeta para UN navegador (una `BrowserSession`): se crea dentro de la del proceso y la sesión la borra al
    cerrarse. Así cerrar una sesión no toca el perfil de Chromium de otra que siga abierta en el mismo proceso."""
    d = activar(settings) / f"s{secrets.token_hex(3)}"
    d.mkdir()
    return d


class entorno_temporal:
    """Durante el bloque, TEMP/TMP/TMPDIR apuntan a `d` (lo hereda el controlador de Playwright al arrancar)."""
    _lock = threading.Lock()

    def __init__(self, d: Path):
        self.d = d

    def __enter__(self):
        self._lock.acquire()
        self.tempdir_antes = tempfile.tempdir
        self.antes = {k: os.environ.get(k) for k in ("TEMP", "TMP", "TMPDIR")}
        for k in self.antes:
            os.environ[k] = str(self.d)
        return self

    def __exit__(self, *exc):
        try:
            for k, v in self.antes.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tempfile.tempdir = self.tempdir_antes
        finally:
            self._lock.release()


def borrar(d: Optional[Path]) -> bool:
    return True if d is None else _borrar(d)


def liberar() -> None:
    """Fin del proceso: borra su carpeta entera."""
    global _actual
    with _lock:
        if _actual is not None:
            _borrar(_actual)
            _actual = None
