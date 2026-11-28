# A8 e identidad v2 entre modalidades · Cauce Forms

Base: `e9f6672` (rama `claude/candidata-consolidada`, PR #7). Solo laboratorio y datos ficticios.

## A8 · «revisada» sin resultado no es una confirmación

Antes, la interfaz listaba todas las operaciones bajo «Operaciones confirmadas» y el indicador decía «Operación: ninguna
pendiente» en cuanto no quedaban `incierta`, aunque hubiera operaciones `revisada` con resultado `sin_determinar`
(que siguen bloqueando el expediente).

Ahora:

- `GET /api/operaciones`: cada operación trae `situacion` (`pendiente` | `sin_determinar` | `cerrada`) y
  `resultado_revision`; lo pendiente o sin determinar se devuelve siempre (aunque sea antiguo) y hay una lista
  `aclaraciones` (identidades por aclarar). Campos añadidos, ninguno quitado.
- `GET /api/diagnostico`: añade `operaciones_sin_determinar`, `identidades_por_revisar` y `pendientes_total`.
- Interfaz: la sección se llama «Operaciones de este puesto», con dos tablas: «Pendientes o sin resultado determinado»
  y «Cerradas». Una revisada sin resultado se lee «revisada: resultado sin determinar (sigue bloqueada)». El indicador
  solo dice «ninguna pendiente» si no hay inciertas, sin determinar, identidades por aclarar ni revisión general.
- `cauce-forms operaciones listar` añade `sin_determinar` e `identidades_por_aclarar`.

## Identidad v2 (interfaz ↔ `preparar`)

| Antes (`d_`, e9f6672) | Ahora (`e_`) |
| --- | --- |
| «Alta»/«alta», «555 000 1111»/«5550001111», «José»/«Jose», espacio final: **no casaban** (se podía repetir) | Valores normalizados (sin acentos, sin mayúsculas, solo letras y dígitos): **mismo expediente** |
| Sin referencia del expediente | Si la página tiene un campo de expediente (`expediente`, `expte`, `exp`, `num_exp`, …), su valor normalizado es la **referencia estable** y manda |
| Cada modalidad escribe un campo que la otra no: **permitía** | Comparten más de la mitad de los campos del menor: **ambiguo → revisión** |
| — | Misma referencia: mismo, aunque los demás campos difieran. Referencia distinta con todo lo demás igual: **ambiguo** (¿errata?) |

Identidad ambigua: no se envía (interfaz: 409; `preparar`: `detenido_intervencion_humana` /
`INTERVENCION_HUMANA_REQUERIDA`, sin abrir el navegador) y queda una aclaración `ac_…` (solo HMAC e ids). La decide un
operador en el puesto:

```
cauce-forms operaciones revisar ac_xxxxxxxxxxxx --resultado distinto --nota "comprobado: es otro expediente" --confirmar ac_xxxxxxxxxxxx
cauce-forms operaciones revisar ac_xxxxxxxxxxxx --resultado mismo    --nota "es el mismo expediente"         --confirmar ac_xxxxxxxxxxxx
```

`distinto` deja pasar solo ESE intento (misma identidad exacta); `mismo` lo bloquea como el expediente anterior. La
decisión no se puede cambiar. Si hay un expediente que es claramente el mismo, ese bloqueo manda sobre cualquier
ambigüedad. Las aclaraciones entran en el resumen SHA-256 del registro: editarlas a mano deja el registro ilegible y
activa la marca GENERAL.

Compatibilidad: los registros escritos por `e9f6672` (`d_`) se siguen leyendo y se comparan con la identidad v1 del
intento (`destino_v1`), así no pierden su protección.

## Contrato con Monitor y Network Engine

**Sin cambios.** La solicitud `cauce.conector.v1` y la respuesta no cambian (la ambigüedad sale con el estado y el
código que ya existían). Network Engine: nada cambia (una aclaración pendiente no pide marca nueva al motor).

Propuesta (no indispensable, para el responsable de Monitor): hoy la referencia estable solo existe si el perfil
escribe un campo de expediente en la página. Un campo opcional en la solicitud, p. ej. `expediente_ref`
(`^exp_[a-z0-9_]{1,40}$`, opaco, sin datos personales), permitiría usarla aunque el formulario no tenga ese campo.
Exige cambiar `solicitud.schema.json` en Monitor (el esquema es `additionalProperties: false`) y volver a fijarlo aquí.

## Lo que no cubre

- Normalizar es conservador en la dirección segura: dos valores distintos pueden quedar iguales (p. ej. un correo con
  y sin punto) → más bloqueos o revisiones, nunca menos.
- Fechas en formatos distintos (`01/12/2026` frente a `2026-12-01`) no se igualan: cuentan como campo distinto (puede
  acabar en ambiguo).
- Más revisiones manuales: un mismo titular con dos expedientes reales y todos los demás datos iguales pide aclaración.
- Probado en Linux (CI local de la nube) con Chromium sin ventana; no en Windows físico ni con portales reales.

Pruebas: `tests/test_a8_identidad_v2.py` (incluye el repro de E11 en `tests/repro/`).

## Incidencia de la demo física: EXP-11001 («Persona Ficticia Demo 1» → «Persona Fictic»)

- El portal propio no trunca: no tiene `maxlength` ni JavaScript que lo haga (diagnóstico del hilo de la MSI; allí
  salió completo 4 de 4).
- La causa reproducida es que el foco sale del campo a mitad del tecleo. `SequentialTyper.type_text` solo comprobaba
  el foco una vez, tras el clic, y seguía pulsando teclas a ciegas, que iban a otro elemento. Con el foco movido a los
  14 caracteres sale exactamente «Persona Fictic». Que en la demo lo moviera un clic de la persona es una
  **inferencia**, no está demostrado.
- Corrección: antes de **cada** tecla se comprueba que el foco sigue en el campo. Si se pierde, se para (no se pulsa
  ninguna tecla más), se vacía el campo y se reescribe **una** vez. Si vuelve a perderse, se detiene con «La página
  perdió el foco mientras se escribía; no toque la ventana durante el relleno». La verificación posterior y el
  bloqueo del envío no cambian.
- Regresión: `tests/test_foco_perdido.py`, que reproduce el fallo en `b9488d4` y pasa con la corrección.
