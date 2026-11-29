# E13 · Aislamiento de Forms (lado de Forms)

Solo laboratorio y datos ficticios. Base `3f178d7` (PR #8). `puede_lanzar()` está en Monitor y lo lleva el hilo de la
MSI, junto con la cuenta de Windows, las ACL y el Job Object. Este documento cubre lo que le toca a Forms para que
esa cuenta funcione y para que los datos de un expediente no salgan de donde deben.

## 1. Temporales y perfil de Chromium
- Cada proceso de Forms tiene su carpeta `<CAUCE_FORMS_DATA_DIR>/tmp/run_<pid>_<azar>`, y cada navegador una
  subcarpeta `s<azar>`. El controlador de Playwright arranca con TEMP, TMP y TMPDIR apuntando ahí, así que el perfil de
  Chromium, su caché y sus artefactos quedan dentro (`temporales.py`).
- Al cerrar el navegador se borra su subcarpeta, y al terminar el proceso, la carpeta entera.
- **Tras un cierre inesperado** (corte de luz, `kill -9`, Monitor que mata el árbol de procesos), el siguiente arranque
  de Forms borra las carpetas de los procesos que ya no existen. No toca las de procesos vivos de la misma cuenta.
- En Linux/macOS, si la carpeta de datos está muy anidada, se usa una carpeta privada (0700) en el temporal del sistema.
  El motivo: Chromium crea allí un socket y la ruta de un socket no puede pasar de 107 caracteres. Hallazgo de esta
  etapa: Chromium se cerraba con «Socket path too long». En Windows no aplica.
- Límite: borrar no es sobrescribir. En un SSD la sobrescritura no garantiza nada, y la protección en reposo es el
  cifrado del disco (BitLocker), fuera de Forms.

## 2. Datos personales en memoria y en la API local
- Los valores del expediente solo viven en memoria. Se descartan:
  - al **cancelar** (`POST /api/expediente/descartar`: cierra la ventana y olvida el expediente);
  - al terminar (`/api/close`);
  - al apagar el servidor;
  - al empezar a preparar otro expediente, aunque esa preparación falle.
- **Testigo de sesión de la interfaz.** Al abrir la interfaz, `cauce-forms ui` añade `#sesion=<testigo>` a la URL. El
  fragmento no viaja al servidor ni queda en registros. La página lo envía en la cabecera `X-Cauce-Sesion`.
  - Sin ese testigo, la API devuelve estados pero no valores: el informe de relleno llega sin
    `expected`/`actual`/mensajes del navegador (`valores_ocultos: true`), la vista previa de datos llega vacía y
    `/api/screenshot` responde 403.
  - Esto se aplica a cualquier otro proceso o cuenta del equipo, y también a Monitor, que no necesita los valores
    (los suyos ya los tiene).
  - Un lanzador que abra el navegador por su cuenta (`--no-open`) encuentra la URL con el testigo en
    `<CAUCE_FORMS_DATA_DIR>/interfaz_sesion.url`, o fija el testigo con `CAUCE_FORMS_SESION`.
- Lo que no cambia: el contrato con Monitor y Network Engine, y las rutas que usa Monitor.

## 3. Sin fugas entre expedientes
Cada preparación abre un contexto nuevo del navegador, sin cookies ni almacenamiento del anterior, y descarta los datos
del expediente anterior. La prueba prepara A y lo envía. Después prepara B sin correo y comprueba que:
- el campo de correo queda vacío;
- la respuesta no contiene nada de A.

## 4. Auditoría y disco sin datos personales
Tras preparar, enviar, preparar otro y cancelar, la prueba recorre todos los archivos del puesto: registro de
operaciones, auditoría, perfiles, formularios y temporales. Comprueba que no aparece ningún valor de los dos
expedientes.

## 5. Forms como otra cuenta del sistema
`cauce-forms comprobar-cuenta --debe-denegar <ruta>` se ejecuta COMO la cuenta del conector. Comprueba:
- que sus carpetas (datos, perfiles, formularios, auditoría y temporales) se pueden escribir y son absolutas;
- que el navegador es legible;
- que cada ruta de Monitor indicada da PERMISO DENEGADO. «No existe» no cuenta como denegado.

Devuelve JSON y el código 0 solo si todo está bien. Complementa la sonda de Monitor.

## 6. Conciliación con Monitor
Cada operación guarda el `perfil` y la referencia del expediente (por ejemplo `EXP-0041`). La referencia viene del
expediente preparado o, en el lote automático, del campo de expediente de la fila.
- **En disco la referencia no está en claro:** se guarda como HMAC (`rf_…`) con la clave local del registro. Se mantiene
  así la regla anterior de que el registro no contiene nada que identifique a la persona (la prueba
  `test_el_registro_no_contiene_datos_personales` lo exige).
- `GET /api/operaciones?referencia=EXP-0041` devuelve las operaciones de ese expediente, con `referencia` y `perfil`.
  Monitor concilia preguntando por cada expediente.
- Sin filtro, la lista no muestra la referencia.

## Pruebas (`tests/test_aislamiento_e13.py`)
- `test_chromium_usa_su_carpeta_propia_y_se_borra_al_cerrar`
- `test_tras_un_cierre_inesperado_el_siguiente_arranque_borra_los_temporales`: `kill -9` del proceso con Chromium
  abierto y barrido; respeta la carpeta de un proceso vivo.
- `test_la_api_sin_testigo_no_devuelve_valores`
- `test_sin_fuga_entre_expedientes_y_nada_personal_en_disco`
- `test_comprobar_cuenta`: con permisos POSIX; en Windows lo valida la MSI.
- `test_cada_folio_queda_asociado_a_su_referencia_y_perfil`

## Pendiente o fuera de Forms
- Ejecutar `comprobar-cuenta` como la cuenta real del conector en la MSI, con las rutas de Monitor. Lo hace el hilo de
  la MSI.
- `puede_lanzar()`, ACL, cortafuegos y firma del resultado A1–A11 están en Monitor. La firma requiere a una persona.

## 7. Salida a Internet por el proxy autenticado de Monitor (`proxy_salida.py`)
- Si existe `CAUCE_PROXY_URL` (solo `http://127.0.0.1:<puerto>` o `localhost`; cualquier otra forma se rechaza),
  `BrowserSession` lanza Chromium con `proxy={"server": URL, "username": "cauce", "password": clave,
  "bypass": "127.0.0.1,localhost"}`. Lo local (portal de laboratorio, API de Monitor, Network Engine) no pasa por él.
- La clave llega en `CAUCE_PROXY_CLAVE` o, en `preparar`, en la PRIMERA LÍNEA de stdin (el resto es la solicitud de
  siempre). Se retira del entorno al leerla, antes de arrancar el controlador de Playwright, y no está en `Settings`,
  registros, auditoría ni respuestas.
- Falla cerrado: con `CAUCE_PROXY_URL` y sin clave no se abre ningún navegador; `preparar` termina con código 1 y
  `PROXY_NO_DISPONIBLE` en stderr.
- Python: las únicas peticiones HTTP propias (acuse del portal propio en `envio.py` y Network Engine) son a direcciones
  locales y sin el proxy del sistema. Una petición futura a un host externo debe usar `proxy_salida.abridor_externo()`,
  que sin proxy autenticado no la hace.
- El contrato con Monitor y Network Engine no cambia: sin `CAUCE_PROXY_URL`, todo se comporta como antes.
- Pruebas (`tests/test_proxy_salida_e13.py`), con un proxy de prueba local que exige Basic `cauce:<clave>`:
  un dominio autorizado carga por HTTP y por CONNECT/HTTPS, uno no autorizado falla, lo local no pasa por el proxy,
  sin clave no arranca, y la clave no aparece en disco ni en la salida.
