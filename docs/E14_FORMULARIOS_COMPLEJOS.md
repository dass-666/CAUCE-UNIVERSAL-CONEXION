# E14 · Formularios complejos: cuándo puede continuar y cuándo necesita a una persona

Solo laboratorio (`lab_forms/14…23`, 127.0.0.1) y datos ficticios. Base `1e573ce`.

## Qué cambia

Forms ya rellenaba y verificaba una página. Ahora además:

1. **Da un veredicto explícito.** Cada etapa termina en `PUEDE_CONTINUAR` o `NECESITA_PERSONA`, con un `motivo`
   codificado, las claves de los campos afectados y la etapa. Ante la duda, `NECESITA_PERSONA`.
2. **Recorre formularios de varias etapas** (`etapas.rellenar_por_etapas`): rellena la etapa visible con el motor de
   siempre (`engine.fill_form`), la evalúa y, solo si puede continuar, pulsa «Siguiente». Se detiene en la última
   etapa, antes de enviar, igual que antes.
3. **No elige entre campos ambiguos**, ni en las propuestas (`matcher.match_fields`), ni al rellenar campos que nadie
   revisó, ni en el informe del analizador.
4. **Espera a las listas dependientes** (provincia → municipio) antes de dar el campo por imposible.

No hay arquitectura nueva: un módulo (`cauce_form_connector/etapas.py`) que usa `fill_form`, el clasificador de
controles del analizador (`CONTROLES_JS`), la firma de estructura v2 y `enviar_protegido`. El envío sigue teniendo una
sola puerta.

## El veredicto

```json
{"veredicto": "NECESITA_PERSONA", "motivo": "CAMPO_OBLIGATORIO_NUEVO_SIN_DATO",
 "detalle": "Apareció un campo obligatorio que nadie revisó y para el que no hay un dato seguro.",
 "campos": ["tardios::numero_socio"], "etapa": 2}
```

| Motivo (`NECESITA_PERSONA`) | Cuándo |
|---|---|
| `CAMPO_AMBIGUO` | Dos o más campos casan igual de bien con el mismo dato. No se escribe en ninguno. |
| `CAMPO_OBLIGATORIO_NUEVO_SIN_DATO` | Un obligatorio que apareció después (otra etapa, una condición, una validación) y nadie revisó, sin dato inequívoco. |
| `CAMPO_OBLIGATORIO_SIN_DATO` | Un obligatorio revisado para el que la fila o el expediente no trae dato. |
| `CAMPO_NUEVO_SIN_CORRESPONDENCIA` | Un campo opcional que apareció después y nadie revisó. |
| `ESTRUCTURA_CAMBIO` | La etapa no tiene la firma del recorrido aprobado. No se escribe nada en ella. |
| `ERROR_DE_VALIDACION` | La página marca un campo como no válido, muestra un error visible, o no avanza y explica por qué. También si el portal rechaza los datos tras enviar. |
| `SESION_CADUCADA` | La página dice que la sesión caducó (o redirige a un inicio que lo dice), o el portal rechaza el envío por eso. |
| `VALORES_PERDIDOS_AL_VOLVER` | Tras «Anterior», la etapa ya no conserva lo escrito; o un valor ya escrito cambió al avanzar. |
| `LISTA_DEPENDIENTE_SIN_OPCION` | La lista que depende de otro campo no ofrece la opción del dato, quedó vacía o no terminó de cargar. |
| `CAPTCHA_O_CONTROL_DE_SEGURIDAD` | CAPTCHA o marca de uso humano, en la etapa en que aparezca. No se automatiza ni se intenta evitar. |
| `RESULTADO_INCIERTO` | No se sabe qué pasó: un envío sin acuse verificable, o un «Siguiente» que envió datos al servidor. No se repite nada. |
| `RELLENO_CON_DIFERENCIAS` | Algún campo no quedó como se esperaba, o una confirmación no coincide. |
| `ETAPA_NO_AVANZA` | Se pulsó «Siguiente» y la página no cambió ni dio un error. |
| `SIGUIENTE_PODRIA_ENVIAR` | El botón para continuar es un botón de envío del formulario. No se pulsa. |
| `SIN_BOTON_DE_ENVIO`, `DEMASIADAS_ETAPAS`, `ERROR_INESPERADO` | No hay cómo seguir; más de 12 etapas; la página no se pudo leer. |
| `ERROR_TRAS_ENVIAR`, `ENVIO_NO_REALIZADO` | Tras `enviar_protegido`: el portal respondió que no lo recibió; o no salió nada. |

`PUEDE_CONTINUAR` lleva `ETAPA_COMPLETA` (etapa intermedia), `LISTO_PARA_ENVIAR` (última etapa verificada),
`ENVIO_CONFIRMADO` (acuse verificado) o `ANALISIS_SIN_BLOQUEOS` (informe de solo lectura).

Dónde aparece:
- `rellenar_por_etapas(...)` → `(FillReport, informe)`; `informe["veredicto"]`, uno por etapa en `informe["etapas"]`,
  `informe["lista_para_envio"]` e `informe["ruta"]` (firma y claves de cada etapa, sin valores).
- `enviar_protegido(...)` añade `"veredicto"` a su resultado (`etapas.veredicto_de_envio`).
- El informe del analizador añade `"complejidad"` y `"veredicto"`.
- La sesión guarda `veredicto_etapas`. Con `NECESITA_PERSONA`, `enviar_protegido` y `submit_with_human_confirmation`
  se niegan antes de abrir ninguna operación.

## Los diez casos

| # | Caso | Laboratorio | Qué hace Forms |
|---|---|---|---|
| 1 | Varias etapas | `14_asistente_etapas.html` | Recorre las tres etapas; «Siguiente» no es un envío; se detiene con el botón de envío a la vista. |
| 2 | Campos condicionales | `15_campos_condicionales.html` | Rellena lo que aparece si el dato es inequívoco; un obligatorio condicional sin dato detiene. |
| 3 | Listas dependientes | `16_listas_dependientes.html` | Espera a que cargue la segunda lista (con indicador «Cargando…»/`aria-busy`, o sin él hasta 6 s). |
| 4 | Validaciones dinámicas | `17_validaciones_dinamicas.html` | Detecta el error al salir del campo y el que aparece al pulsar «Siguiente». |
| 5 | Obligatorios que aparecen después | `18_obligatorios_tardios.html` | Tras una etapa y tras una validación: continúa solo con dato inequívoco. |
| 6 | Estructura que cambia entre etapas | `19_estructura_cambiante.html` | Compara cada etapa con el recorrido aprobado; si difiere, no escribe en ella. |
| 7 | Navegación hacia atrás | `20_navegacion_atras.html` | Con `comprobar_vuelta`, pulsa «Anterior», compara y vuelve; si se perdieron valores, se detiene. |
| 8 | Mensajes de error | `21_mensajes_de_error.html` + portal | Error general del formulario; error de validación y error interno del portal tras enviar. |
| 9 | Caducidad de sesión | `22_caducidad_sesion.html` + portal | Aviso en la página, redirección al inicio, caducidad durante el relleno, y rechazo del portal al enviar. |
| 10 | Campos ambiguos | `23_campos_ambiguos.html` | «Nombre» en dos secciones y «Teléfono» / «Teléfono de contacto»: no se elige. |

El portal ficticio (`lab_portal/servidor.py`) sirve estos archivos en `/lab/<archivo>`, da un testigo por
`GET /api/lab/token`, y añade el fallo `error_validacion` (422) y `caducidad_s` (un testigo viejo recibe «sesión
caducada»). Sigue escuchando solo en 127.0.0.1.

## Cómo se usa

- **Biblioteca:** `etapas.rellenar_por_etapas(session, mapping, row, etapas_aprobadas=None, comprobar_vuelta=False)`.
- **API local:** `POST /api/fill` acepta `por_etapas`, `comprobar_vuelta` y `perfil_etapas` (todos opcionales) y añade
  `etapas` a la respuesta. `POST /api/expediente/preparar` acepta `por_etapas`. `GET /api/trabajo` añade `veredicto`
  dentro de `ultimo_relleno`. Sin el testigo de sesión de la interfaz, el `detalle` es el texto fijo del motivo, no el
  de la página.
- **Recorrido aprobado:** al guardar un perfil (`POST /api/profiles`) después de un recorrido que llegó verificado a
  la última etapa, el perfil guarda `etapas` (firma y claves de cada etapa). `perfil_etapas` lo usa para comparar.
- **Analizador:** sigue sin pulsar nada. `complejidad` dice qué se ve desde fuera (varias etapas, obligatorios
  ocultos, listas sin opciones, campos ambiguos, avisos de caducidad) y `veredicto.condiciones` lo que solo se sabrá
  al rellenar.

## Lo que no se ha debilitado

- **Duplicados.** `enviar_protegido` y el registro de operaciones no cambian sus reglas. Se añaden dos negativas
  previas al clic: con veredicto `NECESITA_PERSONA`, y con el botón de envío fuera de la vista (antes, sobre un
  asistente sin terminar, el clic agotaba su espera y dejaba una operación incierta). «Siguiente» no abre operación
  ni consume la aprobación; si al pulsarlo se observa un `submit` o una escritura al servidor, el recorrido se
  detiene con `RESULTADO_INCIERTO`.
- **Dominios.** No se añade ninguno. `url_policy.py` y `config/allowed_hosts.json` no se tocan.
- **CAPTCHA.** Se detecta en cada etapa, antes de escribir en ella.
- **Automática.** Sigue apagada por defecto y no recorre etapas: usa el relleno de una pasada y solo funciona en el
  portal propio idempotente.
- **Contrato con Monitor.** `cauce.conector.v1`, `esquema_monitor.py` y `puente_monitor.py` no cambian. Las
  adiciones a la API local son campos opcionales (ver `CONTRATO_CAUCE_MONITOR.md`, §2.2).
- **Datos.** El veredicto, el informe de etapas y la auditoría (`etapa_evaluada`, `etapas_fin`) llevan claves y
  códigos, no valores.

## Cambio de comportamiento que conviene conocer

`match_fields` marcaba «auto» al primero de dos campos que casaban igual con una columna y dejaba al segundo sin
datos. Ahora los dos quedan en «revisar» con el motivo «campo ambiguo»: el primero conserva la columna propuesta (una
columna se sigue proponiendo una sola vez) y el segundo queda sin columna. Un campo cuyo `name` o `id` es
igual a la columna sigue ganando (0,97 frente a 0,90).

## Limitaciones

1. **Asistentes que guardan cada etapa en el servidor.** Si «Siguiente» hace un POST o es un botón de envío, Forms
   no avanza (`SIGUIENTE_PODRIA_ENVIAR`) o se detiene al verlo (`RESULTADO_INCIERTO`). Solo se recorren asistentes
   cuyo «Siguiente» no escribe en el servidor. Muchos portales reales no son así.
2. **Reconocer «Siguiente» es heurístico** (texto del botón: siguiente, continuar, avanzar, next…). Un botón con
   icono y sin texto no se reconoce: `SIN_BOTON_DE_ENVIO` o se toma la etapa por la última.
3. **`enviar_protegido` pulsa el primer botón de envío del documento.** En un asistente con «Siguiente» sin
   `type="button"` dentro del `<form>`, ese botón cuenta como de envío. Los laboratorios usan `type="button"`.
4. **Sesión caducada: por texto.** Se reconoce por frases («sesión caducada/expirada», «session expired») o por la
   meta `cauce-sesion-caducada`. Una redirección silenciosa a una página de acceso sin ese texto se verá como
   `ESTRUCTURA_CAMBIO`, `ETAPA_NO_AVANZA` o campos nuevos, no como sesión caducada. Forms no inicia sesión.
5. **Vuelta atrás: solo si se pide** (`comprobar_vuelta`), y solo compara la etapa inmediatamente anterior. Sin
   pedirlo, solo se comprueba al final que los valores que siguen en el documento no cambiaron; en un asistente que
   quita del documento las etapas pasadas no hay nada que comparar.
6. **Recorrido aprobado: por camino.** La firma es la de un camino concreto. Otra rama legítima (persona en vez de
   empresa) da `ESTRUCTURA_CAMBIO` hasta que alguien apruebe ese camino. Se guarda en los perfiles de la interfaz
   (`/api/profiles`), no en los perfiles de formulario aprobados con huella (`formularios/`): esos siguen comparando
   la firma de la página al abrirla.
7. **Listas dependientes.** Se espera como mucho 8 s con indicador y 6 s sin él. Tres niveles encadenados funcionan
   por repetición, pero solo se ha probado uno. Las listas hechas con JavaScript (no `<select>`) no se han probado en
   dependencia.
8. **Errores visibles: conservador.** Cualquier elemento visible con `role="alert"`, `.error`, `.invalid-feedback`,
   `.alert-danger` o `aria-live="assertive"` detiene la etapa, aunque sea un aviso que no impide seguir.
9. **Ambigüedad: por puntuación.** Se detecta cuando dos campos puntúan a menos de 0,05 para la misma columna. Dos
   campos con significados distintos y etiquetas que el diccionario no relaciona no se ven como ambiguos.
10. **Modalidad automática y etapas.** No se ha integrado: un lote automático no recorre asistentes.
11. **Interfaz web.** La API acepta `por_etapas`; la página (`web/static`) no tiene todavía el control para pedirlo
    ni muestra el veredicto.
12. **iframes y Shadow DOM** siguen sin analizarse (limitación anterior).
13. **Nada de esto se ha probado contra un portal real.**

## Pruebas

`tests/test_formularios_complejos_e14.py` (Chromium real, marcador `browser`): los diez casos, el CAPTCHA a mitad de
recorrido, el envío final contra el portal ficticio (un POST, un folio, repetición bloqueada), el analizador y la
API local.
