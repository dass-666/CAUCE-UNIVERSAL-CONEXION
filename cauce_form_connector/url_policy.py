"""Política de URLs autorizadas.

Por defecto solo se permiten direcciones locales (localhost / 127.0.0.1 / ::1)
y archivos locales. Cualquier otro dominio debe añadirse explícitamente a la
lista de permitidos y, además, el usuario debe declarar que tiene autorización
para automatizar esa página. Esto no sustituye una revisión legal: sirve para
que la herramienta no se use por accidente contra sitios de terceros.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class UrlNotAllowed(ValueError):
    pass


@dataclass
class UrlPolicy:
    allowed_hosts: set[str] = field(default_factory=set)
    allow_local: bool = True
    allow_file: bool = True

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "UrlPolicy":
        """Carga `allowed_hosts.json` ({"allowed_hosts": ["intranet.ejemplo.com"]})."""
        p = Path(path or os.environ.get("CAUCE_ALLOWED_HOSTS_FILE", "config/allowed_hosts.json"))
        hosts: set[str] = set()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            hosts = {h.strip().lower() for h in data.get("allowed_hosts", []) if h.strip()}
        return cls(allowed_hosts=hosts)

    def check(self, url: str, user_declares_authorization: bool) -> str:
        """Devuelve la URL si está permitida; lanza `UrlNotAllowed` si no."""
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        if scheme == "file":
            if not self.allow_file:
                raise UrlNotAllowed("Las URLs file:// están desactivadas.")
            # Solo documentos HTML: evita usar el navegador para abrir otros archivos locales
            if not parts.path.lower().endswith((".html", ".htm")):
                raise UrlNotAllowed("Solo se pueden abrir archivos locales .html o .htm.")
            return url
        if scheme not in ("http", "https"):
            raise UrlNotAllowed(f"Esquema no admitido: {scheme or '(vacío)'}. Use http, https o file.")
        host = (parts.hostname or "").lower()
        if not host:
            raise UrlNotAllowed("La URL no tiene dominio.")
        if host in LOCAL_HOSTS and self.allow_local:
            return url
        if not self.registrado(host):
            raise UrlNotAllowed(
                f"El dominio '{host}' no está registrado: para rellenar u operar con él, regístrelo en "
                "«Estado de Cauce → Dominios autorizados» (Monitor). Analizar una página pública no lo necesita."
            )
        if not user_declares_authorization:
            raise UrlNotAllowed("Confirme que este sitio está autorizado para operar con Cauce (casilla junto a la dirección).")
        return url

    def registrado(self, host: str) -> bool:
        h = (host or "").lower().rstrip(".")
        return any(h == d or h.endswith("." + d) for d in self.allowed_hosts)

    # ----------------------------------------------------------------- E15 · análisis (solo lectura)
    def check_analisis(self, url: str) -> tuple[str, str]:
        """Regla de ANÁLISIS, la misma que Monitor: (url, modo). modo = «local» | «registrado» | «lectura_publica».
        Un dominio no registrado se analiza solo si es https y su robots.txt admite la lectura automática (con el puesto
        aislado lo comprueba Monitor y abre el paso unos minutos). Nada de lo analizado así se rellena ni se envía."""
        parts = urlsplit(url.strip())
        scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
        if scheme == "file" or (host in LOCAL_HOSTS and self.allow_local):
            return self.check(url, False), "local"
        if scheme not in ("http", "https") or not host:
            raise UrlNotAllowed("La dirección debe ser http(s)://dominio/ruta.")
        if parts.username or parts.password:
            raise UrlNotAllowed("La dirección no puede llevar usuario ni contraseña.")
        if self.registrado(host):
            return url, "registrado"
        from . import lectura_publica
        ok, motivo = lectura_publica.comprobar(url, conceder=True)
        if not ok:
            raise UrlNotAllowed(f"No se analiza: {motivo}. Para operar con un sitio, regístrelo en "
                                "«Estado de Cauce → Dominios autorizados».")
        return url, "lectura_publica"

    def guard_analisis(self, url: str, modo: str) -> "Callable[[str], bool]":
        """Navegaciones permitidas durante un análisis: en lectura pública, solo el mismo host por https."""
        if modo != "lectura_publica":
            return self.guard(True)
        host = (urlsplit(url).hostname or "").lower()

        def _ok(u: str) -> bool:
            if u.startswith(("about:", "data:", "blob:")):
                return True
            p = urlsplit(u)
            return p.scheme == "https" and (p.hostname or "").lower() == host
        return _ok


    def guard(self, user_declares_authorization: bool) -> "Callable[[str], bool]":
        """Función para `BrowserSession.open_url`: ¿se permite navegar a esta URL?
        Bloquea redirecciones o enlaces de una página autorizada hacia destinos no autorizados."""
        def _ok(url: str) -> bool:
            if url.startswith(("about:", "data:", "blob:")):
                return True
            try:
                self.check(url, user_declares_authorization)
                return True
            except UrlNotAllowed:
                return False
        return _ok


def safe_url_label(url: str) -> str:
    """Etiqueta para auditoría: esquema + host + ruta, sin query ni fragmento (pueden llevar tokens)."""
    p = urlsplit(url)
    if p.scheme == "file":
        return "file://" + Path(p.path).name
    return f"{p.scheme}://{p.hostname or ''}{p.path or '/'}"
