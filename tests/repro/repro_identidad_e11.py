"""E11 · Límites de la identidad común de expedientes de Forms (interfaz ↔ preparar), solo LECTURA de su código.

Uso:  python -I repro_identidad_e11.py RUTA_A_FORMS [salida.json]
Datos ficticios, sin red, sin navegador. Usa RegistroOperaciones.destino()/comprobar() tal como los usan las dos
modalidades. Cada caso dice qué se esperaba según CONSOLIDACION_FORMS_RC2.md §15 y qué pasó:
  BLOQUEA   Forms impide volver a enviar (lo seguro cuando es el mismo expediente)
  PERMITE   Forms deja enviar (correcto si es otro expediente; LÍMITE si es el mismo escrito de otra forma)
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

FORMS = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(FORMS))
import cauce_form_connector.operaciones as OPS  # noqa: E402
from cauce_form_connector.operaciones import CONFIRMADA, INCIERTA, OperacionBloqueada, RegistroOperaciones  # noqa: E402

commit = subprocess.run(["git", "-C", str(FORMS), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
out = {"forms_commit": commit, "nota": "datos ficticios, sin red; repro de LECTURA (Forms no se modifica)", "casos": {}}
URL = "http://127.0.0.1:9170/tramite"
BASE = {"expediente": "EXP-77001", "nombre": "Persona Ficticia Uno", "telefono": "5550001111", "prioridad": "Alta"}


def probar(nombre, primera, segunda, esperado, que_es, url1=URL, url2=URL, estado=INCIERTA, previas=0):
    d = Path(tempfile.mkdtemp(prefix="id-"))
    reg = RegistroOperaciones(d, dueno=True)
    d1 = reg.destino(url1, primera)
    o = reg.iniciar(reg.huella({"modalidad": "preparar", **primera}), "preparar", None, None, destino=d1)
    reg.cerrar(o["id"], estado, "portal_sin_constancia" if estado == INCIERTA else "acuse_verificado",
               **({} if estado == INCIERTA else {"folio": "LAB-77001-AAAA"}))
    for i in range(previas):                    # cerradas posteriores para forzar el archivo (límite 500)
        oo = reg.iniciar(reg.huella({"x": f"EXP-Z{i:05d}"}), "interfaz", None, None,
                         destino=reg.destino(URL, {"expediente": f"EXP-Z{i:05d}"}))
        reg.cerrar(oo["id"], CONFIRMADA, "acuse_verificado", folio=f"LAB-Z{i:05d}")
    d2 = reg.destino(url2, segunda)
    try:
        reg.comprobar(reg.huella({"modalidad": "interfaz", **segunda}), d2)   # huella propia distinta: solo casa por destino
        r = "PERMITE"
    except OperacionBloqueada as e:
        r = "BLOQUEA:" + e.codigo
    reg.soltar()
    ok = r.startswith(esperado)
    out["casos"][nombre] = {"resultado": r, "esperado_segun_documentacion": esperado, "coincide": ok, "que_es": que_es}
    print(f"[{'OK' if ok else 'DIFIERE'}] {nombre}: {r} (esperado {esperado}) · {que_es}")


# Controles: lo que la identidad común SÍ debe cubrir
probar("mismo_expediente_mismos_campos", BASE, dict(BASE), "BLOQUEA", "control")
probar("interfaz_escribe_menos_campos", BASE, {k: BASE[k] for k in ("expediente", "nombre")}, "BLOQUEA",
       "una modalidad escribe un subconjunto: casa (documentado)")
probar("consulta_de_url_distinta", BASE, dict(BASE), "BLOQUEA", "la consulta (?a=b) no cuenta",
       url2=URL + "?origen=interfaz")
probar("servidor_en_mayusculas", BASE, dict(BASE), "BLOQUEA", "servidor sin distinguir mayúsculas",
       url1="http://localhost:9170/tramite", url2="http://LocalHost:9170/tramite")
probar("otro_expediente", BASE, {**BASE, "expediente": "EXP-77002", "nombre": "Persona Ficticia Dos",
                                 "telefono": "5550002222"}, "PERMITE", "otro expediente: correcto que permita")
probar("otro_formulario", BASE, dict(BASE), "PERMITE", "otra ruta de formulario: correcto que permita",
       url2="http://127.0.0.1:9170/otro_tramite")
probar("confirmada_y_archivada_tras_501", BASE, dict(BASE), "BLOQUEA", "sobrevive al archivo de cerradas",
       estado=CONFIRMADA, previas=OPS.MAX_CERRADAS + 1)
# Límites documentados (§15 «Lo que no cubre»)
probar("LIMITE_campos_no_contenidos", BASE, {k: BASE[k] for k in ("expediente", "nombre", "telefono")} | {"correo": "x@ejemplo.invalid"},
       "PERMITE", "cada modalidad escribe un campo que la otra no: NO casan (límite documentado)")
probar("LIMITE_mayusculas_en_valor", BASE, {**BASE, "prioridad": "alta"}, "PERMITE",
       "«Alta» frente a «alta»: NO casan (límite documentado)")
probar("LIMITE_telefono_con_espacios", BASE, {**BASE, "telefono": "555 000 1111"}, "PERMITE",
       "teléfono con y sin espacios: NO casan (límite documentado)")
probar("LIMITE_espacio_final", BASE, {**BASE, "nombre": "Persona Ficticia Uno "}, "PERMITE",
       "espacio al final de un valor: NO casan (variante del mismo límite)")
probar("LIMITE_acentos", {**BASE, "nombre": "José Ficticio"}, {**BASE, "nombre": "Jose Ficticio"}, "PERMITE",
       "con y sin acento: NO casan (variante del mismo límite)")
probar("RIESGO_INVERSO_formulario_de_un_campo", {"expediente": "COMUN-1"}, {"expediente": "COMUN-1"}, "BLOQUEA",
       "formulario de un solo campo con valor compartido: bloquea a otro expediente (conservador, documentado)")

Path(sys.argv[2] if len(sys.argv) > 2 else "repro_identidad_e11.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=1), "utf-8")
