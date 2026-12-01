"""E12 · Perfiles de formulario desde la interfaz: importar el perfil descargado de la vista previa, revisar y editar
correspondencias (campo del formulario ↔ dato del expediente de Monitor), aprobarlo, elegirlo, comprobar si la estructura
del formulario cambió y preparar un expediente con él en el MISMO puesto de la interfaz (relleno, verificación y envío
según la modalidad, con el registro de operaciones de siempre).

Reutiliza, sin duplicar: ``puente_monitor.cargar_formulario`` / ``aprobar_perfil`` / ``info_perfil`` /
``extraer_campos``, ``ProfileStore`` y ``signature.diff_structure``. No toca Monitor ni Network Engine: el expediente es
un JSON con el modelo plano de Monitor (ficticio en el laboratorio) que la persona elige en la interfaz.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException
from pydantic import BaseModel

from .. import esquema_monitor as M
from .. import puente_monitor as P
from ..config_store import ProfileStore
from ..signature import diff_structure, structure_signature_v2
from ..url_policy import UrlNotAllowed, UrlPolicy

_NOMBRE = re.compile(r"^[a-z0-9_]{1,40}$")         # «perfil» dentro del JSON
_ARCHIVO = re.compile(r"^[a-z0-9_]{1,80}$")        # nombre del archivo (el lanzador guarda perfil_….json)
MAX_PERFIL_BYTES = 1_000_000


class ImportarIn(BaseModel):
    perfil: dict
    reemplazar: bool = False


class CorrespondenciasIn(BaseModel):
    campos: dict[str, dict[str, str]]      # {nombre_logico: {"clave": campo de la página, "ruta": dato del expediente}}
    quitar: list[str] = []


class AprobarIn(BaseModel):
    aprobado_por: str                      # rev_xxx (referencia de quien revisó, sin datos personales)
    confirmar: str                         # repetir el nombre del perfil
    autorizado: bool = False               # sitios externos: declaro autorización (además de la lista de dominios)


class PrepararIn(BaseModel):
    perfil: str
    expediente: dict
    autorizado: bool = False
    delay_ms: Optional[int] = None
    por_etapas: bool = False               # E14: recorrer el formulario etapa a etapa («Siguiente» no es un envío)
    solo_verificar: bool = False           # E15: rellenar y verificar SIN dejar nada armado para enviar (Ventanilla)
    referencia: Optional[str] = None       # E15: nº de expediente para enlazar la operación (no se escribe en la página)
    # E16 · aplicaciones dinámicas: condiciones que la reservación DEBE tener ({fecha, hora, personas…}, las elige el
    # operador o Monitor) y preparar sobre la página ya abierta en la ventana (sesión con fecha y hora elegidas) sin
    # volver a abrir la dirección
    contexto_esperado: Optional[dict] = None
    continuar_en_pagina: bool = False


def carpeta(settings: Any) -> Path:
    d = Path(settings.formularios_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ruta(settings: Any, nombre: str) -> Path:
    if not _ARCHIVO.match(nombre or ""):
        raise HTTPException(400, "Nombre de perfil no válido.")
    p = carpeta(settings) / f"{nombre}.json"
    if not p.exists():
        raise HTTPException(404, "Perfil no encontrado.")
    return p


def _cargar(settings: Any, nombre: str) -> dict:
    try:
        return P.cargar_formulario(_ruta(settings, nombre))
    except P.ConfigInvalida as exc:
        raise HTTPException(400, str(exc))


def url_limpia(url: Any) -> str:
    """La dirección del formulario sin query ni fragmento: es la que se aprueba."""
    return str(url or "").split("#")[0].split("?")[0]


def huella_correspondencias(cfg: dict) -> str:
    """Huella de TODO lo que decide qué dato va a qué campo Y A QUÉ PÁGINA: campos del formulario, rutas del expediente,
    tablas de equivalencias, formatos de fecha, la URL (sin query ni fragmento) y el `formulario_id`. Cambiar cualquiera
    (que «correo» lea el nombre, o que el perfil apunte a otra dirección) exige aprobar de nuevo.

    Prefijo `c2_`: las aprobaciones anteriores (`c_`, sin URL) no coinciden y el perfil pasa a «requiere nueva
    aprobación». Es deliberado: de esas no consta qué dirección se aprobó."""
    datos: dict[str, Any] = {k: cfg.get(k) or {} for k in ("campos_formulario", "campos_expediente", "equivalencias",
                                                           "formatos_fecha")}
    if cfg.get("consultas_lectura"):              # E15: aprobar también QUÉ consultas POST se dejan salir
        datos["consultas_lectura"] = sorted(cfg["consultas_lectura"])
    if cfg.get("verificacion"):                   # E15: y CÓMO se verifica un envío (consulta de solo lectura)
        datos["verificacion"] = cfg["verificacion"]
    if cfg.get("contexto"):                       # E16: y DÓNDE se leen fecha, hora y demás condiciones de la reservación
        datos["contexto"] = cfg["contexto"]
    datos["url"] = url_limpia(cfg.get("url"))
    datos["formulario_id"] = str(cfg.get("formulario_id") or "")
    canon = json.dumps(datos, ensure_ascii=False, sort_keys=True)
    return "c2_" + hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _aprobacion_ruta(settings: Any, perfil: str) -> Path:
    # Fuera del archivo del perfil: importar o reemplazar el perfil no puede traer su propia «aprobación».
    d = carpeta(settings) / ".aprobaciones"
    d.mkdir(exist_ok=True)
    return d / f"{perfil}.json"


def _aprobacion(settings: Any, perfil: str) -> Optional[dict]:
    try:
        return json.loads(_aprobacion_ruta(settings, perfil).read_text("utf-8"))
    except (OSError, ValueError):
        return None


def estado(cfg: dict, settings: Any) -> dict:
    """aprobado | pendiente_revision | requiere_nueva_aprobacion (algo cambió tras aprobarlo, o se aprobó fuera de la
    interfaz y no consta qué correspondencias se revisaron)."""
    info = P.info_perfil(cfg, settings)
    aprobado_campos = None
    if info:
        try:
            datos = json.loads(ProfileStore(settings.profiles_dir).path_of(cfg["perfil"]).read_text("utf-8"))
            aprobado_campos = datos["integracion"]["campos"]
        except (OSError, ValueError, KeyError):
            aprobado_campos = None
    apr = _aprobacion(settings, cfg["perfil"]) if info else None
    if not info:
        e = "pendiente_revision"
    elif (aprobado_campos != cfg["campos_formulario"]
          or info.get("equivalencias", {}) != (cfg.get("equivalencias") or {})
          or not apr or apr.get("perfil_sha256") != info["perfil_sha256"]
          or apr.get("huella") != huella_correspondencias(cfg)
          # la dirección y el formulario aprobados deben ser los del archivo (un reemplazo que solo cambia la URL)
          or apr.get("url") != url_limpia(cfg.get("url")) or apr.get("formulario_id") != cfg.get("formulario_id")):
        e = "requiere_nueva_aprobacion"
    else:
        e = "aprobado"
    return {"estado": e, "aprobado_por": (info or {}).get("aprobado_por"), "firma": (info or {}).get("firma")}


def listar(settings: Any) -> list[dict]:
    out = []
    for p in sorted(carpeta(settings).glob("*.json")):
        if not _ARCHIVO.match(p.stem):
            continue
        try:
            cfg = P.cargar_formulario(p)
        except P.ConfigInvalida:
            try:
                raw = json.loads(p.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            out.append({"archivo": p.stem, "perfil": raw.get("perfil"), "nombre": raw.get("nombre"), "url": raw.get("url"),
                        "estado": "no_valido", "campos": len(raw.get("campos_formulario") or {})})
            continue
        out.append({"archivo": p.stem, "perfil": cfg["perfil"], "nombre": cfg.get("nombre"), "url": cfg["url"],
                    "campos": len(cfg["campos_formulario"]), **estado(cfg, settings)})
    return out


def detalle(settings: Any, nombre: str) -> dict:
    cfg = _cargar(settings, nombre)
    pend = {x.get("nombre_logico"): x for x in ((cfg.get("_borrador") or {}).get("pendientes_revision") or [])}
    campos = [{"logico": l, "clave": cfg["campos_formulario"][l], "ruta": cfg["campos_expediente"][l],
               "equivalencia": l in (cfg.get("equivalencias") or {}), "formato_fecha": (cfg.get("formatos_fecha") or {}).get(l),
               "pendiente": l in pend} for l in cfg["campos_formulario"]]
    return {"archivo": nombre, "perfil": cfg["perfil"], "formulario_id": cfg["formulario_id"], "nombre": cfg.get("nombre"),
            "url": cfg["url"], "campos": campos,
            "pendientes_revision": [x for x in pend.values() if x.get("nombre_logico") not in cfg["campos_formulario"]],
            "rutas_expediente": sorted(M.ESQUEMA) + [P.MANUAL, P.VACIO],
            # E15: lo que también se aprueba (para revisarlo y para completar el perfil sin rehacerlo)
            "consultas_lectura": list(cfg.get("consultas_lectura") or []), "verificacion": cfg.get("verificacion"),
            "contexto": cfg.get("contexto"), "formulario": P.formulario_del_perfil(cfg),
            "verificacion_con_credencial": _hay_credencial(settings, cfg["perfil"]), **estado(cfg, settings)}


def _hay_credencial(settings: Any, perfil: str) -> bool:
    from .. import verificacion_lectura as VL
    return VL.hay_credencial(settings.data_dir, perfil)


def importar(settings: Any, body: ImportarIn) -> dict:
    texto = json.dumps(body.perfil, ensure_ascii=False)
    if len(texto.encode("utf-8")) > MAX_PERFIL_BYTES:
        raise HTTPException(400, "Perfil demasiado grande.")
    nombre = str(body.perfil.get("perfil") or "")
    if not _NOMBRE.match(nombre):
        raise HTTPException(400, "El perfil no tiene un nombre válido («perfil»: minúsculas, dígitos y guion bajo).")
    destino = carpeta(settings) / f"{nombre}.json"
    tmp = destino.with_suffix(".importando")
    tmp.write_text(json.dumps(body.perfil, ensure_ascii=False, indent=2), "utf-8")
    solo_borrador, aviso = False, None
    try:
        P.cargar_formulario(tmp)
        consultas_validas(body.perfil.get("consultas_lectura"))
        try:
            from .. import verificacion_lectura as VL
            VL.validar(body.perfil.get("verificacion"))
            from .. import contexto_reserva as CX
            CX.validar(body.perfil.get("contexto"))
        except ValueError as exc:
            raise P.ConfigInvalida(str(exc)) from None
        UrlPolicy.load(settings.allowed_hosts_file).check(body.perfil["url"], True)   # dominio en la lista
    except P.ConfigInvalida as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))
    except UrlNotAllowed as exc:
        # E15: una página PÚBLICA (robots.txt) se puede guardar como borrador para revisarlo; aprobarlo u operar con él
        # sigue exigiendo el dominio registrado
        from .. import lectura_publica as LP
        ok, _motivo = LP.comprobar(str(body.perfil.get("url") or ""))
        if not ok:
            tmp.unlink(missing_ok=True)
            raise HTTPException(403, f"El dominio del perfil no está autorizado en este puesto: {exc}")
        solo_borrador = True
        aviso = ("página pública con dominio sin registrar: se guarda como borrador; para aprobarlo, registre el dominio "
                 "en «Estado de Cauce → Dominios autorizados»")
    if destino.exists() and not body.reemplazar:
        tmp.unlink(missing_ok=True)
        raise HTTPException(409, "Ya existe un perfil con ese nombre. Marque «reemplazar» para sustituirlo (tendrá que "
                                 "aprobarlo de nuevo si cambió).")
    tmp.replace(destino)
    return {**detalle(settings, nombre), "solo_borrador": solo_borrador, "aviso": aviso}


def consultas_validas(v: Any) -> list[str]:
    """E15 · `consultas_lectura` del perfil: rutas POST de SOLO consulta (p. ej. /index.php/booking/get_available_hours)
    que una persona revisó. Nunca una ruta que parezca de envío o de cambio de datos."""
    from ..page_inspector import RUTA_DE_ENVIO
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 10:
        raise HTTPException(400, "consultas_lectura: una lista de hasta 10 rutas.")
    for r in v:
        if not isinstance(r, str) or not r.startswith("/") or len(r) > 200 or any(c in r for c in "?#\n "):
            raise HTTPException(400, f"consultas_lectura: «{r}» no es una ruta (/…) sin consulta.")
        if RUTA_DE_ENVIO.search(r):
            raise HTTPException(400, f"consultas_lectura: «{r}» parece una ruta de envío o de cambio de datos: no se admite.")
    return v


def _carpeta_archivo(settings: Any) -> Path:
    d = carpeta(settings) / ".archivados"
    d.mkdir(exist_ok=True)
    return d


def archivar(settings: Any, nombre: str) -> dict:
    """E15: retira de la lista un perfil (aprobado o no) que ya no se usa, CONSERVANDO su historial: el archivo del
    perfil, su registro de aprobación y la copia del perfil aprobado (estructura y firma) quedan en `.archivados/` con
    la fecha. Deja de poder prepararse. Volver a importarlo con el mismo nombre exige aprobarlo de nuevo."""
    import datetime as _dt
    import shutil
    p = _ruta(settings, nombre)
    try:
        cfg = P.cargar_formulario(p)
        perfil, st = cfg["perfil"], estado(cfg, settings)
    except P.ConfigInvalida:
        perfil, st = nombre, {"estado": "no_valido", "aprobado_por": None}
    marca = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = _carpeta_archivo(settings) / f"{nombre}__{marca}"
    shutil.move(str(p), str(base) + ".json")
    copiados = ["perfil"]
    if _NOMBRE.match(perfil or ""):
        apr = _aprobacion_ruta(settings, perfil)
        if apr.exists():
            shutil.move(str(apr), str(base) + ".aprobacion.json")     # sin él, nadie hereda la aprobación
            copiados.append("aprobacion")
        try:
            integ = ProfileStore(settings.profiles_dir).path_of(perfil)
            if integ.exists():
                shutil.copy2(str(integ), str(base) + ".aprobado.json")  # estructura y firma aprobadas (historial)
                copiados.append("perfil_aprobado")
        except (OSError, ValueError):
            pass
    (Path(str(base) + ".archivo.json")).write_text(json.dumps(
        {"archivo": nombre, "perfil": perfil, "archivado_en": marca, "estado_al_archivar": st.get("estado"),
         "aprobado_por": st.get("aprobado_por"), "conservado": copiados}, ensure_ascii=False, indent=1), "utf-8")
    return {"archivado": nombre, "estado_al_archivar": st.get("estado"), "conservado": copiados, "marca": marca}


def archivados(settings: Any) -> list[dict]:
    out = []
    for m in sorted(_carpeta_archivo(settings).glob("*.archivo.json"), reverse=True):
        try:
            out.append(json.loads(m.read_text("utf-8")))
        except (OSError, ValueError):
            continue
    return out


def eliminar(settings: Any, nombre: str) -> dict:
    """E15: elimina un BORRADOR (nunca aprobado). Un perfil aprobado, o que lo estuvo, no se borra desde aquí: su
    aprobación y su firma quedan como registro de lo que se usó para operar."""
    p = _ruta(settings, nombre)
    try:
        cfg = P.cargar_formulario(p)
        perfil = cfg["perfil"]
        aprobado_alguna_vez = P.info_perfil(cfg, settings) is not None
    except P.ConfigInvalida:
        try:
            perfil = str(json.loads(p.read_text("utf-8")).get("perfil") or nombre)
        except (OSError, ValueError, AttributeError):
            perfil = nombre
        aprobado_alguna_vez = False
    if _NOMBRE.match(perfil or "") and (aprobado_alguna_vez or _aprobacion_ruta(settings, perfil).exists()):
        raise HTTPException(409, "Este perfil está o estuvo aprobado: no se elimina desde la interfaz (queda como registro "
                                 "de lo que se usó para operar). Solo se eliminan borradores no aprobados.")
    p.unlink()
    return {"eliminado": nombre}


def corregir(settings: Any, nombre: str, body: CorrespondenciasIn) -> dict:
    """Cambiar o quitar correspondencias. Cualquier cambio deja el perfil pendiente de (nueva) aprobación."""
    p = _ruta(settings, nombre)
    raw = json.loads(p.read_text("utf-8"))
    rutas_ok = set(M.ESQUEMA) | {P.MANUAL, P.VACIO}
    for l, v in body.campos.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", l) or not isinstance(v, dict):
            raise HTTPException(400, f"Nombre lógico no válido: {l}")
        clave, ruta = str(v.get("clave") or ""), str(v.get("ruta") or "")
        if not clave or len(clave) > 200:
            raise HTTPException(400, f"Falta el campo del formulario de «{l}».")
        if ruta not in rutas_ok and not P._FUENTE.fullmatch(ruta):
            raise HTTPException(400, f"Dato del expediente no válido para «{l}»: {ruta}")
        raw["campos_formulario"][l] = clave
        raw["campos_expediente"][l] = ruta
    for l in body.quitar:
        raw["campos_formulario"].pop(l, None)
        raw["campos_expediente"].pop(l, None)
        (raw.get("equivalencias") or {}).pop(l, None)
        (raw.get("formatos_fecha") or {}).pop(l, None)
    if not raw["campos_formulario"]:
        raise HTTPException(400, "El perfil debe conservar al menos una correspondencia.")
    if len(set(raw["campos_formulario"].values())) != len(raw["campos_formulario"]):
        raise HTTPException(400, "Dos datos no pueden ir al mismo campo del formulario.")
    tmp = p.with_suffix(".editando")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")
    try:
        P.cargar_formulario(tmp)
    except P.ConfigInvalida as exc:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))
    tmp.replace(p)
    return detalle(settings, nombre)


def aprobar(settings: Any, nombre: str, body: AprobarIn) -> dict:
    if body.confirmar != nombre:
        raise HTTPException(400, f"Para aprobar escriba exactamente el nombre del perfil: {nombre}")
    cfg = _cargar(settings, nombre)
    try:
        info = P.aprobar_perfil(cfg, settings, aprobado_por=body.aprobado_por, autorizado=body.autorizado)
    except UrlNotAllowed as exc:
        raise HTTPException(403, f"URL no autorizada: {exc}")
    except P.ConfigInvalida as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:            # campos que ya no existen en la página
        raise HTTPException(409, f"No se aprueba: {exc}")
    _aprobacion_ruta(settings, cfg["perfil"]).write_text(json.dumps(
        {"huella": huella_correspondencias(cfg), "perfil_sha256": info["perfil_sha256"],
         "aprobado_por": body.aprobado_por, "url": url_limpia(cfg["url"]), "url_completa": cfg["url"],
         "formulario_id": cfg["formulario_id"]}, ensure_ascii=False), "utf-8")
    raw_p = _ruta(settings, nombre)
    raw = json.loads(raw_p.read_text("utf-8"))
    if isinstance(raw.get("_borrador"), dict):
        raw["_borrador"]["estado"] = "aprobado"
        raw["_borrador"]["aprobado_por"] = body.aprobado_por
        raw_p.write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")
    return {"perfil": info["perfil"], "perfil_sha256": info["perfil_sha256"], "firma": info["firma"],
            "equivalencias": info["equivalencias"], **detalle(settings, nombre)}


def comparar_estructura(analisis: Any, settings: Any, cfg: dict) -> dict:
    """Firma actual frente a la aprobada; con los cambios por campo (sin etiquetas ni valores)."""
    info = P.info_perfil(cfg, settings)
    if not info:
        return {"aprobado": False, "coincide": None, "cambios": None}
    # E16: un perfil aprobado sobre UN formulario se compara solo con ese formulario (otros, como un boletín, no cuentan)
    clave = info.get("formulario_clave")
    campos = [f for f in analisis.all_fields if not clave or f.form_key == clave]
    actual = structure_signature_v2(campos)
    if actual == info["firma"]:
        return {"aprobado": True, "coincide": True, "cambios": None}
    guardado = json.loads(ProfileStore(settings.profiles_dir).path_of(cfg["perfil"]).read_text("utf-8"))
    return {"aprobado": True, "coincide": False, "cambios": diff_structure(guardado["fields"], campos)}


def preparar(ws: Any, body: PrepararIn, rellenar) -> dict:
    """Expediente + perfil APROBADO → formulario rellenado y verificado en el navegador del puesto. No envía: el envío
    sigue la modalidad activa (manual, supervisada con ENVIAR o lote automático) y el registro de operaciones."""
    settings = ws.settings
    if body.continuar_en_pagina and getattr(ws, "lectura_publica", False):
        raise HTTPException(409, "La página abierta se analizó como página pública (solo lectura): no se prepara sobre ella.")
    # Lo del expediente anterior no sobrevive a la preparación de otro, aunque esta falle a medio camino
    ws.descartar_datos()
    cfg = _cargar(settings, body.perfil)
    st = estado(cfg, settings)
    if st["estado"] != "aprobado":
        raise HTTPException(409, "El perfil no está aprobado (o cambió desde su aprobación): revíselo y apruébelo antes "
                                 "de preparar expedientes.")
    avisos = list(M.validar_expediente(body.expediente))
    info = P.info_perfil(cfg, settings)
    cfg = {**cfg, "equivalencias": info.get("equivalencias") or cfg.get("equivalencias") or {},
           "formatos_fecha": info.get("formatos_fecha") or cfg.get("formatos_fecha") or {}}
    if any(r == P.MANUAL for r in cfg["campos_expediente"].values()):
        avisos.append("El perfil tiene campos de captura manual: los escribe la persona en la ventana.")
    valores, faltan = P.extraer_campos(body.expediente, cfg)
    policy = UrlPolicy.load(settings.allowed_hosts_file)
    # Se abre la dirección APROBADA (la que quedó en el registro de aprobación), no la que diga hoy el archivo.
    apr = _aprobacion(settings, cfg["perfil"]) or {}
    aprobada = apr.get("url_completa") if url_limpia(apr.get("url_completa")) == apr.get("url") else apr.get("url")
    if not aprobada or url_limpia(aprobada) != url_limpia(cfg["url"]):
        raise HTTPException(409, "La dirección del perfil no es la que se aprobó: revíselo y apruébelo de nuevo.")
    try:
        url = policy.check(aprobada, body.autorizado)
    except UrlNotAllowed as exc:
        raise HTTPException(403, f"URL no autorizada: {exc}")
    s = ws.browser()

    # E15: las consultas de lectura aprobadas (p. ej. horas disponibles) pueden salir; nada más
    s.consultas_lectura = set(cfg.get("consultas_lectura") or [])

    def abrir():
        s.open_url(url, policy.guard(body.autorizado))
        return s.inspect()

    def en_la_pagina():
        # E16: la persona eligió fecha, hora y demás condiciones en la ventana (aplicaciones cuya sesión las guarda, sin
        # API de disponibilidad): se prepara SOBRE esa página, sin abrir otra vez la dirección (se perdería la sesión).
        # Tiene que ser el mismo sitio y la misma ruta que el perfil aprobado.
        from urllib.parse import urlsplit
        if not s.loaded or s.page is None or s.page.is_closed():
            raise LookupError("No hay ninguna página abierta en la ventana de Forms.")
        a, b = urlsplit(s.page.url), urlsplit(url)
        if (a.scheme, a.hostname, a.port, a.path.rstrip("/")) != (b.scheme, b.hostname, b.port, b.path.rstrip("/")):
            raise LookupError("La página abierta no es la del perfil aprobado (otro sitio u otra ruta).")
        if s.solo_lectura_red:
            raise LookupError("La página abierta se analizó en solo lectura: no se prepara sobre ella.")
        s._url = s.page.url
        s.settle()
        return s.inspect()
    from ..page_inspector import AccesoRestringido
    try:
        with ws.lock:
            analisis = ws.worker.run(en_la_pagina if body.continuar_en_pagina else abrir)
    except AccesoRestringido as exc:
        raise HTTPException(409, str(exc))
    except LookupError as exc:
        raise HTTPException(409, str(exc))
    ws.analysis = analisis
    ws.lectura_publica = False
    if analisis.safety.blocked:
        raise HTTPException(409, "La página exige intervención humana (CAPTCHA o uso humano): Forms no la rellena.")
    from ..lectura_publica import restriccion_de_perfil
    restringido = restriccion_de_perfil(analisis, cfg["campos_formulario"].values(), policy.registrado)
    if restringido:
        raise HTTPException(409, f"Destino de envío restringido ({restringido}): Forms no prepara este expediente.")
    est = comparar_estructura(analisis, settings, cfg)
    if est["coincide"] is False:
        raise HTTPException(409, json.dumps({"detalle": "La estructura del formulario cambió desde que se aprobó el perfil: "
                                             "analícelo de nuevo, revise y apruebe otra vez.",
                                             "cambios": est["cambios"]}, ensure_ascii=False))
    # E16 · condiciones de la reservación (fecha, hora, personas…): se leen ANTES de escribir nada. Ilegibles o distintas
    # de las esperadas → no se rellena. Después se vuelven a comprobar en cada etapa y justo antes de ENVIAR.
    from .. import contexto_reserva as CX
    contexto_leido: dict = {}
    spec = cfg.get("contexto")
    if spec:
        try:
            esperado = CX.esperado_de(body.expediente, body.contexto_esperado, spec)
        except CX.ContextoInvalido as exc:
            raise HTTPException(400, str(exc))
        with ws.lock:
            contexto_leido, ilegibles = ws.worker.run(lambda: CX.leer(s.page, spec))
        if ilegibles:
            raise HTTPException(409, json.dumps({
                "motivo": "CONTEXTO_ILEGIBLE", "dimensiones": ilegibles,
                "detalle": "La página no muestra (o no se entiende) alguna condición de la reservación: no se rellena. "
                           "Elija la fecha y la hora en la ventana y prepare «continuando en la página abierta»."},
                ensure_ascii=False))
        dif = CX.diferencias(esperado, contexto_leido)
        if dif:
            raise HTTPException(409, json.dumps({
                "motivo": "CONTEXTO_DISTINTO", "dimensiones": dif, "leido": contexto_leido, "esperado": esperado,
                "detalle": "La reservación de la página no es la que se pide: no se rellena."}, ensure_ascii=False))
        s.contexto_reserva = {"spec": dict(spec), "inicial": dict(contexto_leido)}
    elif body.contexto_esperado:
        raise HTTPException(409, "El perfil aprobado no declara dónde se leen las condiciones de la reservación: no se "
                                 "puede comprobar el contexto pedido.")
    ws.comparar_cita = (cfg.get("verificacion") or {}).get("comparar")     # E15: del perfil APROBADO
    ws.rows = [dict(valores)]
    mapping = {cfg["campos_formulario"][l]: l for l in valores}
    # E14: los campos que el perfil aprobado declara de captura manual o «vacío» están REVISADOS (sin dato de Monitor).
    # Sin esto, en un formulario de varias etapas un campo así que aparece en una etapa posterior contaba como «campo
    # nuevo que nadie revisó» y el recorrido se detenía aunque el perfil aprobado lo contemplaba.
    for l, ruta in cfg["campos_expediente"].items():
        if ruta in (P.MANUAL, P.VACIO) and l in cfg["campos_formulario"]:
            mapping.setdefault(cfg["campos_formulario"][l], None)
    # E16: solo el formulario del perfil (aprobado desde E16 sobre un único formulario); los demás de la página
    # (boletín, buscador) ni se rellenan ni detienen el recorrido
    rep = rellenar(mapping, 0, body.delay_ms, False, info.get("formulario_clave"), por_etapas=body.por_etapas)
    if spec and rep.get("ok"):
        with ws.lock:
            motivo_ctx = ws.worker.run(lambda: CX.comprobar(s.page, s.contexto_reserva))
        if motivo_ctx:
            s.relleno_ok = False
            rep = dict(rep, ok=False)
            avisos = list(avisos) + [f"Las condiciones de la reservación {motivo_ctx}: no se envía."]
    # E15: un formulario de varias etapas preparado como de una sola queda «verificado» en su primera etapa, pero sin botón
    # de envío a la vista Forms no lo enviará. Se dice ya, como una diferencia, en lugar de descubrirlo al confirmar.
    def _boton_visible() -> bool:
        loc = s.page.locator("button[type=submit], input[type=submit], form button:not([type])")
        return loc.count() > 0 and loc.first.is_visible()
    if rep.get("ok") and not body.por_etapas:
        try:
            with ws.lock:
                visible = ws.worker.run(_boton_visible)
        except Exception:  # noqa: BLE001 - si no se puede comprobar, decide el envío (que lo vuelve a comprobar)
            visible = True
        if not visible:
            s.relleno_ok = False
            rep = dict(rep, ok=False)
            aviso = "Botón de envío no visible: ¿formulario de varias etapas? Prepárelo marcando «Varias etapas»."
            ws.ultimo_relleno = dict(ws.ultimo_relleno or {}, ok=False,
                                     campos_con_diferencias=list((ws.ultimo_relleno or {}).get("campos_con_diferencias") or []) + [aviso])
            avisos = list(avisos) + [aviso]
    if faltan:
        # Datos que el expediente no trae: la persona los completa. Sin ellos no hay envío por Forms.
        s.relleno_ok = False
        ws.ultimo_relleno = dict(ws.ultimo_relleno or {}, ok=False, faltan=faltan)
    from ..operaciones import es_campo_referencia
    # referencia estable: el valor que va a un campo de expediente del formulario (o un nombre lógico de ese tipo)
    ref = next((str(v) for l, v in valores.items() if es_campo_referencia(cfg["campos_formulario"][l]) or
                es_campo_referencia(l)), None)
    # E15: si la página no tiene campo de expediente, Monitor da la referencia aparte (solo enlaza la operación)
    if ref is None and body.referencia and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,39}", body.referencia):
        ref = body.referencia
    ws.expediente_actual = {"perfil": cfg["perfil"], "referencia": ref, "faltan": faltan}
    if body.solo_verificar:
        # E15 · Ventanilla: Forms comprueba con la página real que los datos del expediente encajan en sus campos; el
        # envío lo hace después Monitor con su propio flujo (día elegido y confirmado por el operador). Aquí no queda
        # NINGUNA aprobación de envío: ni ENVIAR, ni la Cola, ni la automática pueden enviar este relleno.
        s.submit_armed = False
        ws.fila_rellenada = None
        ws.expediente_actual = dict(ws.expediente_actual, solo_verificacion=True)
    out = {"report": rep, "faltan": faltan, "avisos": avisos, "perfil": cfg["perfil"], "estructura": est,
           "envio_permitido": bool(rep["ok"]) and not faltan and not body.solo_verificar,
           "solo_verificacion": bool(body.solo_verificar), "verificado_sin_diferencias": bool(rep["ok"]),
           "contexto": contexto_leido, "formulario": info.get("formulario_clave")}
    if getattr(ws, "ultimas_etapas", None):
        from ..etapas import publico
        out["etapas"] = publico(ws.ultimas_etapas)
    return out


# ------------------------------------------------------------------------------- E15 · conciliación por consulta de lectura
class ConciliarIn(BaseModel):
    perfil: str
    expediente: dict


def conciliar(ws: Any, oid: str, body: ConciliarIn) -> dict:
    """Concilia una operación INCIERTA con la consulta de solo lectura del perfil aprobado. No abre el formulario ni
    reenvía nada: comprueba que el expediente es el de la operación (misma huella) y pregunta al sistema de destino."""
    from .. import verificacion_lectura as VL
    from ..operaciones import INCIERTA
    settings = ws.settings
    o = ws.registro.get(oid)
    if o is None:
        raise HTTPException(404, "Operación inexistente.")
    if o["estado"] != INCIERTA:
        return {"operacion": o["id"], "estado": o["estado"], "cambio": False}
    cfg = _cargar(settings, body.perfil)
    if estado(cfg, settings)["estado"] != "aprobado":
        raise HTTPException(409, "El perfil no está aprobado: no se usa para conciliar.")
    if o.get("perfil") and o["perfil"] != cfg["perfil"]:
        raise HTTPException(409, "La operación es de otro perfil.")
    verif = cfg.get("verificacion")
    if not verif:
        raise HTTPException(409, "El perfil no declara una consulta de verificación de solo lectura.")
    token = VL._leer_credencial(settings.data_dir, cfg["perfil"])
    if not token:
        raise HTTPException(409, "Falta la credencial de consulta de este perfil en el puesto.")
    info = P.info_perfil(cfg, settings) or {}
    cfg = {**cfg, "equivalencias": info.get("equivalencias") or cfg.get("equivalencias") or {},
           "formatos_fecha": info.get("formatos_fecha") or cfg.get("formatos_fecha") or {}}
    valores, _faltan = P.extraer_campos(body.expediente, cfg)
    if ws.registro.huella(dict(valores)) != o.get("huella"):
        raise HTTPException(409, "Ese expediente no es el de la operación: no se concilia.")
    logico = next((l for l, r in cfg["campos_expediente"].items() if r == verif["dato"]), None)
    valor = valores.get(logico) if logico else None
    if not valor:
        raise HTTPException(409, f"El expediente no trae «{verif['dato']}» para buscar.")
    apr = _aprobacion(settings, cfg["perfil"]) or {}
    # E15: además del correo, identidad, teléfono, servicio, fecha y hora cuando hay dato en ambos lados
    rutas = {l: r for l, r in cfg["campos_expediente"].items()}
    esperado = {r: valores[l] for l, r in rutas.items() if l in valores}
    esperado.setdefault("nombre", body.expediente.get("nombre"))
    r = VL.buscar(apr.get("url_completa") or cfg["url"], verif, str(valor), token, desde=o.get("creada"),
                  esperado=esperado, cita=o.get("cita"))
    comp = {k: r.get(k) or [] for k in ("comprobado", "discrepancias", "no_disponible", "ausentes")}
    if r["resultado"] == "una":
        ws.registro.anotar_conciliacion(oid, comp)
        op = ws.registro.confirmar_por_consulta(oid, r["folio"])
        return {"operacion": op["id"], "estado": op["estado"], "folio": op["folio"], "cambio": True,
                "coincidencias": 1, **comp}
    motivo = {"ninguna": "sin_constancia", "varias": "varias_coincidencias", "discrepancia": "discrepancia",
              # E16: el registro existe pero no consta un dato enviado (p. ej. el teléfono): sigue incierta; lo revisa
              # una persona (y el duplicado sigue bloqueado)
              "incompleta": "dato_ausente_en_servidor"}.get(r["resultado"], r.get("error"))
    ws.registro.anotar_conciliacion(oid, {"motivo": motivo, **comp})
    return {"operacion": oid, "estado": o["estado"], "cambio": False, "coincidencias": r.get("coincidencias", 0),
            "motivo": motivo, **({"folio_candidato": r["folio_candidato"]} if r.get("folio_candidato") else {}), **comp}