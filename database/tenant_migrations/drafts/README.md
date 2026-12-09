# Turnos digitales: integración de migración pendiente

El artefacto `20261208000000_turnos_digitales.sql` y su versión están **propuestos, no asignados**. El último número registrado localmente es `20261123000000`; `20261208000000` es el siguiente candidato por orden cronológico, sujeto a coordinar con Miguel y revisar su rama antes de integrarlo.

El checksum actual y una entrada ilustrativa de registro están en `20261208000000_manifest_proposal.json`; hay que recalcularlo si cambia un solo byte del SQL.

La migración no se encuentra en `manifest.json`, no forma parte de `EXPECTED_VERSIONS`, no tiene una entrada aplicada al ledger y no se ejecutó.

Después de la coordinación, la integración tendrá que:

1. Mover el SQL sin cambiar sus bytes a `database/tenant_migrations/versions/` y confirmar su SHA-256.
2. Añadir la entrada de migración y checksum al manifiesto, mantener su orden y subir `schema_version`.
3. Agregar el número a `EXPECTED_VERSIONS` y registrar el ledger base `v9-sprint5-revocacion-global-push` en `BASELINE_LEDGER_VERSIONS`.
4. Añadir `v9-sprint5-revocacion-global-push` a `allowed_source_schema_versions`.
5. Actualizar las pruebas del migrador y verificar que el checksum coincida antes de cualquier ejecución.

No integrar esta versión ni ejecutar el SQL hasta la confirmación de Miguel.
