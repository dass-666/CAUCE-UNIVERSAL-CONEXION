"""E30 · T5: Forms necesita Playwright >= 1.65.

Con 1.63.0, cerrar un WebSocket desde `route_web_socket` (page_inspector.py, modo sin conexión) bloquea la API
síncrona: test_security se queda colgado en vez de fallar. Esta prueba lo dice claro y deprisa."""
import re
from importlib.metadata import version
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def _v(texto: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", texto)[:2])


def test_playwright_instalado_es_al_menos_1_65():
    assert _v(version("playwright")) >= (1, 65), (
        f"playwright {version('playwright')}: con < 1.65 el cierre de WebSocket en modo sin conexión se bloquea")


def test_el_lock_y_los_rangos_exigen_1_65():
    lock = re.search(r"^playwright==(\S+)", (RAIZ / "requirements.lock").read_text("utf-8"), re.M)
    assert lock and _v(lock.group(1)) >= (1, 65)
    for f in ("requirements.txt", "pyproject.toml"):
        assert "playwright>=1.65" in (RAIZ / f).read_text("utf-8"), f
