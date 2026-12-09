# Seguimiento de tratamientos: propuesta de migración

`20261209000000_seguimiento_tratamientos.sql` es una migración candidata independiente del borrador QR `20261208000000`. No está registrada en `manifest.json`, en el runner ni en el ledger, y no se ejecutó en una base tenant ni compartida. Debe coordinarse con Miguel antes de incorporarla a las migraciones compartidas.

## Modelo

- `seguimiento_tratamiento`: una fila por detalle de receta, fechas explícitas, zona IANA y versión optimista.
- `seguimiento_horario`: historial de horarios con vigencia delimitada; los reemplazos conservan la vigencia pasada.
- `aplicacion_programada`: ocurrencias materializadas con instante UTC, hora local, estado y versión.
- Las aplicaciones anuladas permanecen como evidencia y se excluyen del índice único parcial. Una FK compuesta asegura que el horario pertenece al mismo seguimiento.
- La duración máxima es 90 días calendario inclusivos (`fecha_fin - fecha_inicio <= 89`). La API valida además zona IANA, DST y valores configurables.
- `RECORDATORIO_MEDICAMENTO` tiene consentimiento independiente y desactivado por defecto.
- Las asignaciones RBAC aceptan los nombres de rol acentuados y no acentuados; la selección elimina duplicados antes del `ON CONFLICT`.

## Validación local

El SQL se ejecutó en un esquema temporal de `clinica_tratamientos_sprint5_test`, con tablas base mínimas para simular las dependencias del tenant. Se verificaron las tres tablas, seis funciones RBAC, las asignaciones, el valor por defecto `FALSE` y el nuevo tipo de notificación. El esquema temporal se eliminó al terminar. Esta verificación no sustituye la ejecución en un tenant completo.

## Próxima integración

La propuesta de manifiesto/checksum está en `20261209000000_manifest_proposal.json`. La versión asume que el borrador QR `20261208000000` se integra primero y deja el esquema en `v10-sprint5-turnos-digitales`; coordinar y confirmar este orden con Miguel. Recalcular el SHA-256 antes de registrar el SQL. No ejecutar directamente en bases compartidas.

La activación inicial materializa solo instantes futuros; no interpreta texto libre de receta. Los cambios de horario tienen efecto desde una fecha futura, anulan solo pendientes futuras afectadas y mantienen las ocurrencias pasadas. Suspender/finalizar anula futuras pendientes sin reactivación. Al pasar el día final, la respuesta efectiva es `FINALIZADO`; las aplicaciones pasadas siguen admitiendo corrección hasta 48 horas desde su instante.
