"""`cauce-forms comprobar-cuenta`: ¿puede Forms trabajar con la cuenta ACTUAL del sistema y sin tocar lo de Monitor?

Se ejecuta COMO la cuenta del conector (la que usará Forms). Comprueba, sin escribir nada fuera de sus carpetas:
- que sus carpetas propias (datos, perfiles, formularios, auditoría, temporales) existen o se pueden crear, se
  pueden escribir y leer, y son rutas absolutas (una relativa dependería de la carpeta desde la que se lance);
- que el navegador (CAUCE_BROWSER_PATH o PLAYWRIGHT_BROWSERS_PATH) es legible por esta cuenta;
- que cada ruta de `--debe-denegar` (la carpeta de Monitor, su base, `.env`, respaldos…) da PERMISO DENEGADO al
  listarla o leerla. «No existe» no cuenta como denegado: así una ruta mal escrita no da un falso positivo.

Salida: JSON sin datos personales (rutas incluidas: son de la instalación) y código 0 solo si todo está bien.
Es la parte de Forms; la sonda de Monitor (que lanza Forms como otra cuenta y verifica sus ACL) es aparte.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any


def usuario_del_proceso() -> str:
    """Identidad del TOKEN del proceso, no de variables de entorno (que se pueden falsear o faltar: el lanzador aislado
    de Monitor da un entorno sin USERNAME y `getpass.getuser()` fallaba)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        n = wintypes.DWORD(257)
        buf = ctypes.create_unicode_buffer(n.value)
        if not ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(n)):
            raise OSError(ctypes.get_last_error(), "GetUserNameW")
        return buf.value
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


def _escribible(d: Path) -> tuple[bool, str]:
    try:
        d.mkdir(parents=True, exist_ok=True)
        p = d / f".prueba_{secrets.token_hex(4)}"
        p.write_text("x", "utf-8")
        ok = p.read_text("utf-8") == "x"
        p.unlink()
        return ok, "ESCRIBIBLE" if ok else "LECTURA_DISTINTA"
    except PermissionError:
        return False, "DENEGADO"
    except OSError as e:
        return False, type(e).__name__


def _denegado(p: Path) -> str:
    try:
        if p.is_dir():
            next(iter(os.scandir(p)), None)
        else:
            with open(p, "rb") as f:
                f.read(1)
        return "LEGIBLE"
    except PermissionError:
        return "DENEGADO"
    except FileNotFoundError:
        return "NO_EXISTE"
    except OSError as e:
        return type(e).__name__


def comprobar(settings: Any, debe_denegar: list[str]) -> dict:
    audit_dir = Path(settings.audit_path).parent
    propias = {"datos": settings.data_dir, "perfiles": settings.profiles_dir, "formularios": settings.formularios_dir,
               "auditoria": str(audit_dir), "temporales": str(Path(settings.data_dir) / "tmp")}
    out: dict[str, Any] = {"cuenta": usuario_del_proceso(), "carpetas": {}, "navegador": None, "denegadas": {}, "fallos": []}
    for nombre, ruta in propias.items():
        p = Path(ruta)
        ok, motivo = _escribible(p)
        out["carpetas"][nombre] = {"ruta": str(p), "absoluta": p.is_absolute(), "estado": motivo}
        if not ok:
            out["fallos"].append(f"{nombre}:{motivo}")
        if not p.is_absolute():
            out["fallos"].append(f"{nombre}:RUTA_RELATIVA")
    nav = settings.browser_path or os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""
    if nav:
        st = _denegado(Path(nav))
        out["navegador"] = {"ruta": nav, "estado": "LEGIBLE" if st == "LEGIBLE" else st}
        if st != "LEGIBLE":
            out["fallos"].append(f"navegador:{st}")
    else:
        out["navegador"] = {"ruta": "", "estado": "PREDETERMINADO_DE_PLAYWRIGHT"}
    for r in debe_denegar:
        st = _denegado(Path(r))
        out["denegadas"][r] = st
        if st != "DENEGADO":
            out["fallos"].append(f"debe_denegar:{st}")
    out["veredicto"] = "OK" if not out["fallos"] else "NO_APTA"
    return out


def main(settings: Any, debe_denegar: list[str]) -> int:
    r = comprobar(settings, debe_denegar)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r["veredicto"] == "OK" else 3
