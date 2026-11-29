# E12 · Modalidades de Forms, robustez del relleno y análisis de solo lectura

Solo laboratorio y datos ficticios. Base `4b1bf7e` (PR #8).

## Robustez del relleno
- **Foco** (`4b1bf7e`): se comprueba antes de cada tecla. Si se pierde, se reescribe una vez y si no, se detiene con
  «no toque la ventana durante el relleno». Las teclas nunca van a otro campo.
- **Nuevo: con diferencias no se envía.** Antes, un relleno con diferencias (por ejemplo, el campo cortado de
  EXP-11001) dejaba armado ENVIAR, y una persona que escribiera ENVIAR lo habría enviado así. Ahora `enviar_protegido`
  se niega antes del clic, sin abrir ninguna operación: «El formulario no quedó como se esperaba…». La verificación
  sigue siendo de todos los campos, más una segunda pasada final.
- Otras ventanas del equipo no afectan al relleno: Playwright escribe en la página, no en la ventana activa del
  sistema. Lo que sí lo interrumpe es un clic **dentro** de la ventana de Chromium, que es justo lo que cubre la
  comprobación de foco.

## Modalidades (selector en el paso 5 de la interfaz)
| Modalidad | Quién envía | Notas |
|---|---|---|
| Manual | La persona, con el botón del portal | Forms rellena y verifica; `/api/submit` responde 409. El envío queda como resultado desconocido hasta comprobar el acuse. |
| Supervisada (por defecto) | Forms, tras escribir ENVIAR para ESE expediente | Se niega si el relleno tiene diferencias. |
| Automática | Forms, en lote, sin confirmar cada fila | **Apagada** salvo con `CAUCE_FORMS_AUTOMATICA=1` en el puesto. Además hay que elegirla y escribir `INICIAR AUTOMATICA` para cada lote. Solo funciona en el portal propio (127.0.0.1/localhost, con acuse verificable y la meta `cauce-portal-idempotente=1`). |

La automática se detiene, sin reintentar nunca, ante cualquiera de estas situaciones:
- diferencias en el relleno;
- un resultado distinto de «confirmada» (incierto, rechazado, 429, error 500, conexión cortada);
- un bloqueo del registro (duplicado, identidad ambigua);
- una operación por revisar o una revisión sin resultado;
- la marca GENERAL;
- Network Engine pidiendo revisión, no disponible, o con la conectividad perdida, degradada o desactualizada;
- una página que no sea el portal propio;
- la orden «Detener» de la persona.

Usa el mismo `enviar_protegido` y el mismo registro durable que la supervisada.

La interfaz muestra en todo momento:
- la modalidad activa;
- el expediente en proceso (fila y número de expediente);
- si el último relleno quedó verificado o qué campos difieren;
- si hay acuse verificable;
- el avance y el motivo de parada del lote.

Las operaciones que necesitan revisión siguen en la tabla «Pendientes» (A8).

API (local): `GET/POST /api/modalidad`, `GET /api/trabajo`, `POST /api/auto/iniciar`, `GET /api/auto/estado`,
`POST /api/auto/detener`.

## Perfiles de formulario y flujo integral en la interfaz
La sección «P · Expediente con un perfil de formulario aprobado» de la interfaz sustituye a los comandos de terminal:

1. **Importar** el perfil que se descargó en la vista previa (`perfil_….json`). Se valida con el mismo lector que usa el
   resto de Forms (`puente_monitor.cargar_formulario`), y su dominio debe estar en la lista autorizada del puesto. Si ya
   existe un perfil con ese nombre, no se sobrescribe salvo que se marque «reemplazar».
2. **Revisar y corregir** cada correspondencia (campo del formulario ↔ dato del modelo de Monitor). Solo se aceptan datos
   que existen en Monitor, `@manual` o `@fuente:…`. Cualquier cambio deja el perfil «pendiente».
3. **Aprobar** con una referencia `rev_…` y escribiendo el nombre del perfil. Por dentro es el mismo `aprobar_perfil`: abre
   el formulario sin ventana, comprueba campos y tablas de equivalencias, y guarda la firma de la estructura.
4. **Elegir** un perfil guardado. La lista muestra su estado: aprobado, pendiente de revisión, o cambió desde su aprobación.
   La carpeta es la misma que usa «Preparar» del lanzador (`CAUCE_FORMULARIOS_DIR` = `CauceForms\formularios`).
5. **Preparar un expediente** (JSON con el modelo plano de Monitor). Forms abre el formulario y compara su estructura con
   la aprobada; si cambió, se detiene y muestra los cambios por campo, y hay que revisar y aprobar de nuevo. Después
   rellena y verifica con el mismo motor de la interfaz.
   - Si falta un dato del expediente, el envío por Forms queda bloqueado.
6. **Enviar** según la modalidad del paso 5, con la misma protección contra duplicados y el mismo registro de operaciones.
   El resultado aparece en las tablas «Pendientes» y «Cerradas».

API local: `GET /api/perfiles-formulario`, `POST /api/perfiles-formulario/importar`, `GET /api/perfiles-formulario/{p}`,
`POST /api/perfiles-formulario/{p}/correspondencias`, `POST /api/perfiles-formulario/{p}/aprobar`,
`POST /api/expediente/preparar`. `GET /api/trabajo` añade `expediente_preparado` (perfil, referencia y datos que faltan,
sin valores).

**Contrato con Monitor y Network Engine: sin cambios.** El expediente se lee con el modelo plano que ya existía
(`esquema_monitor`). Forms solo añade rutas y campos a su propia API local.

### Correcciones tras la demo automatizada en la MSI (sobre c3a1acd)
- **Seguridad, perfil aprobado reemplazado.** Si se reemplazaba un perfil aprobado cambiando solo una ruta del
  expediente (p. ej. «correo» leyendo el nombre), seguía apareciendo como «aprobado». Ahora, al aprobar, se guarda la
  huella de `campos_formulario`, `campos_expediente`, `equivalencias` y `formatos_fecha` en
  `formularios/.aprobaciones/` (fuera del archivo del perfil, para que una importación no pueda traer su propia
  aprobación). Esa huella queda ligada al `perfil_sha256` aprobado. Con cualquier diferencia el perfil pasa a
  «requiere_nueva_aprobacion» y «Preparar» responde 409.
  - Consecuencia: un perfil aprobado fuera de la interfaz (con el lanzador o la terminal) aparece en la interfaz como
    «requiere nueva aprobación» hasta que alguien lo revise y lo apruebe aquí.
- **Interfaz.** Había dos elementos con `id="perfil-msg"`, y los mensajes de la sección P salían en el paso 3. El de la
  sección P ahora es `perfil-p-msg`.
- **Foco.** Cuando un campo se reescribe tras perder el foco, ahora queda constancia en el informe (`focus_retries` y el
  detalle «se reescribió tras perder el foco») y en la auditoría (`field_focus_lost` y `focus_retries` en
  `field_filled`), sin valores.

Corrección incluida: el recuadro de estado del paso 5 usaba la clase `panel`, la misma que las pestañas del paso 1. Al
cambiar de pestaña, el recuadro se ocultaba. Ahora usa la clase `cuadro`.

## Análisis de solo lectura (`cauce-forms analizar-formulario`)
El análisis añade al informe:
- `controles`: botones y controles con su tipo (envio, siguiente, atras, anadir, eliminar, limpiar, otro), sin pulsarlos;
- `etapas`: indicios de un formulario de varias etapas («Paso N de M», `aria-current="step"`, componentes de pasos,
  bloques con campos ocultos, botón «siguiente»), con un aviso de que solo se analizó la etapa visible.

Sigue sin rellenar, sin enviar y sin pulsar nada, y respeta la lista de dominios autorizados.

## Pruebas
- `tests/test_modalidades_e12.py`:
  - la automática está apagada por defecto;
  - en manual Forms no pulsa nada;
  - la supervisada se niega cuando hay diferencias;
  - un lote de 3 filas sale confirmado sin duplicados, y repetirlo queda bloqueado;
  - la automática se detiene ante un corte de conexión, un error 500, un 429 y diferencias en el relleno;
  - solo funciona en el portal propio y solo si es idempotente;
  - el análisis informa de etapas y controles sin hacer clics.
- `tests/test_perfiles_e12.py`:
  - importar, corregir y aprobar desde la API;
  - un perfil pendiente no se usa;
  - el mismo perfil sirve para dos expedientes, cada uno con su folio confirmado, y repetir el primero queda bloqueado;
  - si falta un dato no se envía;
  - un cambio de estructura o de correspondencias exige aprobar de nuevo;
  - se rechazan dominios no autorizados y perfiles o rutas no válidos.
- `tests/test_foco_perdido.py` (pérdida de foco) y `tests/test_envio_protegido.py`, donde la validación del navegador
  ahora se rechaza antes del clic.

## Siguiente etapa (no hecho)
- Una automática contra un entorno de pruebas propio que no sea 127.0.0.1 exigiría su propia lista blanca y una prueba
  de idempotencia de ese servidor. No se habilita contra portales externos.
