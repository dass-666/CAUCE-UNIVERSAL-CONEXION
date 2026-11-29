"""E13 · Salida de Forms por el proxy AUTENTICADO de Monitor.

Proxy de PRUEBA local que imita el de Monitor: exige `Proxy-Authorization: Basic cauce:<clave>` (si no, 407) y solo
deja pasar un dominio autorizado (`autorizado.test`); cualquier otro, 403. Atiende CONNECT (HTTPS, lo que acepta el de
Monitor) y, para tener una prueba que no dependa de `openssl`, también GET con URI absoluta (HTTP).

Comprueba: Chromium sale por el proxy con la clave; un dominio autorizado carga y uno no autorizado falla; las
direcciones locales no pasan por el proxy; sin clave no se abre el navegador; la clave se retira del entorno y no
aparece en `Settings`, auditoría ni salida; `preparar` toma la clave de la primera línea de stdin.
"""
from __future__ import annotations

import base64
import http.server
import json
import os
import select
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from cauce_form_connector import proxy_salida
from cauce_form_connector.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
CLAVE = "clave-de-prueba-" + "x7Q9"           # ficticia; se busca en disco y salida para demostrar que no aparece
AUTORIZADO = "autorizado.test"
PAGINA = b"<!doctype html><title>ok</title><p id=marca>CARGADA_POR_PROXY</p>"


@pytest.fixture(autouse=True)
def _limpio(monkeypatch):
    monkeypatch.delenv(proxy_salida.VARIABLE_URL, raising=False)
    monkeypatch.delenv(proxy_salida.VARIABLE_CLAVE, raising=False)
    proxy_salida._olvidar()
    yield
    proxy_salida._olvidar()


# ------------------------------------------------------------------ servidores de prueba
class _Origen(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGINA)))
        self.end_headers()
        self.wfile.write(PAGINA)

    def log_message(self, *a):
        pass


def _servir(handler, contexto_tls=None):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if contexto_tls is not None:
        srv.socket = contexto_tls.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _proxy(origen_http: int, origen_https: int | None):
    vistos: list[dict] = []
    esperado = "Basic " + base64.b64encode(f"cauce:{CLAVE}".encode()).decode()

    class Proxy(http.server.BaseHTTPRequestHandler):
        def _host(self) -> tuple[str, int]:
            if self.command == "CONNECT":
                h, _, p = self.path.rpartition(":")
                return h, int(p or 443)
            from urllib.parse import urlsplit
            u = urlsplit(self.path)
            return u.hostname or "", u.port or 80

        def _filtro(self) -> bool:
            host, puerto = self._host()
            auth = self.headers.get("Proxy-Authorization") == esperado
            vistos.append({"metodo": self.command, "host": host, "puerto": puerto, "auth": auth})
            if not auth:
                self.send_response(407)
                self.send_header("Proxy-Authenticate", 'Basic realm="cauce"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            if host != AUTORIZADO:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True

        def do_CONNECT(self):  # noqa: N802
            if not self._filtro():
                return
            if origen_https is None or self._host()[1] != 443:
                self.send_response(403)
                self.end_headers()
                return
            destino = socket.create_connection(("127.0.0.1", origen_https))
            self.send_response(200, "Connection Established")
            self.end_headers()
            a, b = self.connection, destino
            try:
                while True:
                    r, _, _ = select.select([a, b], [], [], 10)
                    if not r:
                        break
                    for s in r:
                        datos = s.recv(65536)
                        if not datos:
                            return
                        (b if s is a else a).sendall(datos)
            finally:
                destino.close()
            self.close_connection = True

        def do_GET(self):  # noqa: N802
            if not self._filtro():
                return
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    f"http://127.0.0.1:{origen_http}/", timeout=10) as r:
                cuerpo = r.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *a):
            pass

    return _servir(Proxy), vistos


def _tls(tmp_path):
    """Contexto TLS con un certificado autofirmado para `autorizado.test` (solo prueba). None si no hay openssl."""
    exe = shutil.which("openssl")
    if not exe:
        return None
    crt, key = tmp_path / "o.crt", tmp_path / "o.key"
    r = subprocess.run([exe, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj",
                        f"/CN={AUTORIZADO}", "-addext", f"subjectAltName=DNS:{AUTORIZADO}",
                        "-keyout", str(key), "-out", str(crt)], capture_output=True)
    if r.returncode != 0:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(crt), str(key))
    return ctx


def _settings(tmp_path) -> Settings:
    s = Settings()
    s.data_dir = str(tmp_path / "forms")
    s.profiles_dir = str(tmp_path / "perfiles")
    s.formularios_dir = str(tmp_path / "formularios")
    s.audit_path = str(tmp_path / "logs" / "audit.jsonl")
    s.headless = True
    return s


def _falla(page, url) -> bool:
    try:
        r = page.goto(url, wait_until="domcontentloaded", timeout=15000)
    except Exception:
        return True
    return r is None or r.status >= 400 or "CARGADA_POR_PROXY" not in page.content()


# ------------------------------------------------------------------ pruebas
def test_url_del_proxy_solo_local_y_clave_fuera_del_entorno(monkeypatch):
    assert proxy_salida.para_chromium() is None                        # sin proxy configurado: como siempre
    for mala in ("https://127.0.0.1:9399", "http://10.0.0.5:9399", "http://u:p@127.0.0.1:9399", "http://127.0.0.1"):
        monkeypatch.setenv(proxy_salida.VARIABLE_URL, mala)
        with pytest.raises(proxy_salida.ProxyNoDisponible):
            proxy_salida.url()
    monkeypatch.setenv(proxy_salida.VARIABLE_URL, "http://127.0.0.1:9399")
    with pytest.raises(proxy_salida.ProxyNoDisponible):               # falla cerrado: hay proxy y no hay clave
        proxy_salida.para_chromium()
    with pytest.raises(proxy_salida.ProxyNoDisponible):
        proxy_salida.abridor_externo()
    for mala in ("", "  ", "a\nb", "x" * 513):
        with pytest.raises(proxy_salida.ProxyNoDisponible):
            proxy_salida.fijar_clave(mala)
    monkeypatch.setenv(proxy_salida.VARIABLE_CLAVE, CLAVE)
    p = proxy_salida.para_chromium()
    assert p == {"server": "http://127.0.0.1:9399", "username": "cauce", "password": CLAVE,
                 "bypass": "127.0.0.1,localhost"}
    assert proxy_salida.VARIABLE_CLAVE not in os.environ                # retirada nada más leerla
    assert CLAVE not in repr(Settings())


@pytest.mark.browser
def test_chromium_sale_por_el_proxy_autorizado_carga_y_no_autorizado_falla(tmp_path, monkeypatch):
    from cauce_form_connector.page_inspector import BrowserSession
    origen = _servir(_Origen)
    ctx = _tls(tmp_path)
    origen_tls = _servir(_Origen, ctx) if ctx is not None else None
    proxy, vistos = _proxy(origen.server_address[1], origen_tls.server_address[1] if origen_tls else None)
    monkeypatch.setenv(proxy_salida.VARIABLE_URL, f"http://127.0.0.1:{proxy.server_address[1]}")
    monkeypatch.setenv(proxy_salida.VARIABLE_CLAVE, CLAVE)
    s = _settings(tmp_path)
    try:
        with BrowserSession(s, headless=True) as b:
            assert proxy_salida.VARIABLE_CLAVE not in os.environ
            # HTTP con URI absoluta
            b.page.goto(f"http://{AUTORIZADO}/", wait_until="domcontentloaded")
            assert b.page.text_content("#marca") == "CARGADA_POR_PROXY"
            assert any(v["host"] == AUTORIZADO and v["auth"] for v in vistos)
            assert _falla(b.page, "http://otro.test/")
            assert any(v["host"] == "otro.test" for v in vistos)
            # HTTPS por CONNECT (lo único que acepta el proxy de Monitor)
            if ctx is not None:
                c = b._browser.new_context(ignore_https_errors=True)      # certificado autofirmado de la prueba
                try:
                    pg = c.new_page()
                    pg.goto(f"https://{AUTORIZADO}/", wait_until="domcontentloaded")
                    assert pg.text_content("#marca") == "CARGADA_POR_PROXY"
                    assert any(v["metodo"] == "CONNECT" and v["host"] == AUTORIZADO and v["auth"] for v in vistos)
                    assert _falla(pg, "https://otro.test/")
                    assert any(v["metodo"] == "CONNECT" and v["host"] == "otro.test" for v in vistos)
                finally:
                    c.close()
            # lo local NO pasa por el proxy
            antes = len(vistos)
            b.page.goto(f"http://127.0.0.1:{origen.server_address[1]}/", wait_until="domcontentloaded")
            assert b.page.text_content("#marca") == "CARGADA_POR_PROXY" and len(vistos) == antes
    finally:
        for srv in (proxy, origen, origen_tls):
            if srv is not None:
                srv.shutdown()
    # la clave no queda en auditoría, perfiles, temporales ni registros de este puesto
    for p in tmp_path.rglob("*"):
        if p.is_file() and p.suffix not in (".crt", ".key"):
            assert CLAVE.encode() not in p.read_bytes(), p


@pytest.mark.browser
def test_sin_clave_no_se_abre_el_navegador(tmp_path, monkeypatch):
    from cauce_form_connector.page_inspector import BrowserSession
    monkeypatch.setenv(proxy_salida.VARIABLE_URL, "http://127.0.0.1:9")
    b = BrowserSession(_settings(tmp_path), headless=True)
    with pytest.raises(proxy_salida.ProxyNoDisponible):
        b.start()
    assert getattr(b, "_browser", None) is None


def test_python_externo_solo_por_el_proxy(tmp_path, monkeypatch):
    origen = _servir(_Origen)
    proxy, vistos = _proxy(origen.server_address[1], None)
    try:
        with pytest.raises(proxy_salida.ProxyNoDisponible):            # sin proxy: no hay petición externa
            proxy_salida.abridor_externo()
        monkeypatch.setenv(proxy_salida.VARIABLE_URL, f"http://127.0.0.1:{proxy.server_address[1]}")
        proxy_salida.fijar_clave(CLAVE)
        op = proxy_salida.abridor_externo()
        with op.open(f"http://{AUTORIZADO}/", timeout=10) as r:
            assert b"CARGADA_POR_PROXY" in r.read()
        assert vistos[-1] == {"metodo": "GET", "host": AUTORIZADO, "puerto": 80, "auth": True}
        with pytest.raises(Exception):
            op.open("http://otro.test/", timeout=10)
    finally:
        proxy.shutdown()
        origen.shutdown()


def _preparar(entrada: str, tmp_path, url: str):
    env = {k: v for k, v in os.environ.items() if k not in (proxy_salida.VARIABLE_CLAVE,)}
    env.update({proxy_salida.VARIABLE_URL: url, "CAUCE_PROFILES_DIR": str(tmp_path / "perfiles"), "CAUCE_FORMS_DATA_DIR": str(tmp_path / "forms"),
                "CAUCE_AUDIT_PATH": str(tmp_path / "logs" / "audit.jsonl"), "PYTHONIOENCODING": "utf-8"})
    return subprocess.run([sys.executable, "-m", "cauce_form_connector", "preparar"], input=entrada,
                          capture_output=True, text=True, encoding="utf-8", env=env, cwd=ROOT, timeout=120)


def test_preparar_toma_la_clave_de_la_primera_linea(tmp_path):
    url = "http://127.0.0.1:9"
    sin = _preparar("{}", tmp_path / "a", "")                          # referencia: misma solicitud sin proxy
    con = _preparar(CLAVE + "\n{}", tmp_path / "b", url)
    assert con.returncode == sin.returncode and con.stdout == sin.stdout, (con.stderr, sin.stderr)
    mala = _preparar("\n{}", tmp_path / "c", url)                      # primera línea vacía: no hay clave
    assert mala.returncode == 1 and "PROXY_NO_DISPONIBLE" in mala.stderr and mala.stdout == ""
    for r in (con, mala):
        assert CLAVE not in r.stdout + r.stderr
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert CLAVE.encode() not in p.read_bytes(), p
