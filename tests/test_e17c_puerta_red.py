"""E17c · Puerta de red DENTRO de Forms: ningún envío a un portal externo empieza sin conectividad comprobada y estable
que Network Engine confirma en ese momento (en el latido). Vale para cualquier pantalla porque está en
`enviar_protegido`, la única función que envía. Si no se puede, no se consume la aprobación ni se abre operación."""
from __future__ import annotations

import pytest

from cauce_form_connector import envio as EN
from cauce_form_connector.audit import AuditLog
from cauce_form_connector.operaciones import CONFIRMADA, RegistroOperaciones
from cauce_form_connector.red.diagnostico import DiagnosticoRed

from test_envio_protegido import enviar, fila, nav, portal, rellenar  # noqa: F401  (fixtures)


@pytest.mark.parametrize("url,esperado", [
    ("http://127.0.0.1:9370/cita", False), ("http://localhost:8200/x", False), ("http://[::1]:9/x", False),
    ("file:///C:/x.html", False), ("about:blank", False), ("https://citas.ejemplo.gob/r", True),
    ("http://192.168.1.20/x", True), ("", False)])
def test_que_depende_de_internet(url, esperado):
    assert EN.depende_de_internet(url) is esperado


class ClienteFalso:
    def __init__(self, puerta=None, falla=None):
        self.session_id = None
        self.puerta, self.falla = puerta, falla

    def _vista(self):
        v = {"id": "bs_0123456789ab", "phase": "activa", "network": {"state": "ok"}, "requires_human": False,
             "local_review": None}
        if self.puerta is not None:
            v["network_gate"] = self.puerta
        return v

    def register(self, label, connection_id=None, heartbeat_timeout_s=30.0):
        if self.falla:
            raise self.falla
        self.session_id = "bs_0123456789ab"
        return self._vista()

    def heartbeat(self, ok=True, error_code=None, operation=None, timeout=None, local_review=None):
        if self.falla:
            raise self.falla
        return self._vista()


def _diag(cliente):
    return DiagnosticoRed(cliente, None)


def test_puerta_del_diagnostico(monkeypatch):
    import cauce_form_connector.red.diagnostico as D
    monkeypatch.setattr(D, "INTERVALO_MIN_S", 0.0)    # solo en esta prueba (antes quedaba cambiado para las demás)
    assert _diag(ClienteFalso({"external_sends_allowed": True, "code": "ok"})).puerta_envio_externo()[0] is True
    ok, codigo, texto = _diag(ClienteFalso({"external_sends_allowed": False, "code": "network_recovering",
                                            "text": "La red se está recuperando de un corte."})).puerta_envio_externo()
    assert (ok, codigo) == (False, "network_recovering") and "recuperando" in texto
    assert _diag(ClienteFalso(falla=OSError("motor apagado"))).puerta_envio_externo()[1] == "motor_no_responde"
    assert _diag(ClienteFalso(puerta=None)).puerta_envio_externo()[1] == "motor_sin_puerta"
    assert DiagnosticoRed(None, None).puerta_envio_externo()[1] == "sin_network_engine"


def test_portal_local_no_consulta_la_red():
    class Nunca:
        def puerta_envio_externo(self):
            raise AssertionError("no debe consultarse")
    EN.exigir_red("http://127.0.0.1:9370/cita", Nunca(), AuditLog(None))


def test_externo_sin_motor_se_bloquea():
    with pytest.raises(EN.RedNoFiable) as e:
        EN.exigir_red("https://citas.ejemplo.gob/r", None, AuditLog(None))
    assert e.value.codigo == "sin_network_engine"


class Puerta:
    def __init__(self, ok):
        self.ok, self.configurado, self.llamadas = ok, False, 0

    def puerta_envio_externo(self):
        self.llamadas += 1
        return (True, "ok", "") if self.ok else (False, "network_recovering", "La red se está recuperando.")


def test_envio_externo_bloqueado_conserva_la_operacion_pendiente(nav, portal, tmp_path, monkeypatch):  # noqa: F811
    """El portal propio hace de portal EXTERNO (se marca así): sin red estable no sale nada, la aprobación sigue
    vigente y no se abre operación; con la red estable, el MISMO relleno se envía una sola vez."""
    monkeypatch.setattr(EN, "depende_de_internet", lambda url: True)
    reg = RegistroOperaciones(tmp_path)
    rellenar(nav, portal.url + "/tramite", fila(71))
    p = Puerta(False)
    with pytest.raises(EN.RedNoFiable):
        enviar(nav, reg, fila(71), diagnostico=p)
    assert nav.submit_armed is True                          # la aprobación no se consumió
    assert reg.lista() == []                                  # no se abrió ninguna operación
    assert portal.portal.estadisticas()["peticiones_post"] == 0
    p.ok = True
    out = enviar(nav, reg, fila(71), diagnostico=p)
    assert out["operacion"]["estado"] == CONFIRMADA and p.llamadas == 2
    st = portal.portal.estadisticas()
    assert st["recibidos"] == 1 and st["duplicados"] == 0 and st["peticiones_post"] == 1
