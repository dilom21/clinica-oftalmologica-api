# Lista de espera — Sprint 5

Implementación local sobre `dev-jerez`, base `50f8411`. No se han aplicado
migraciones a Supabase/producción. Los clientes Angular y Flutter no se modifican.

## Ejecución

Desde la raíz del repositorio, con un `.env` del entorno que se desea ejecutar:

```powershell
& .\venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

La configuración local original usa una base remota. No sustituir una prueba
aislada por ese `.env`, ni ejecutar un procesador sobre esa conexión sin decidir
explícitamente el entorno de destino.

Procesador independiente de Firebase (un ciclo):

```powershell
& .\venv\Scripts\python.exe -m app.modules.gestion_agenda_citas.lista_espera_runner --empresa CODIGO_CLINICA --once
```

Procesamiento periódico (detener con Ctrl+C/SIGTERM):

```powershell
& .\venv\Scripts\python.exe -m app.modules.gestion_agenda_citas.lista_espera_runner --todas --intervalo 60
```

`--empresa` y `--todas` son excluyentes. El procesador resuelve las conexiones
mediante el Control Plane existente; no acepta DSN desde HTTP. No inicializa
Firebase. No requiere dispositivos, notificaciones habilitadas ni clientes
conectados. Cada ciclo reanuda trabajo persistente, no temporizadores en memoria.

El worker FCM existente también ejecuta esta etapa antes de recordatorios y
entregas. Puede coexistir con el procesador independiente: los locks y estados
persistidos evitan duplicar ofertas. No se cambió Docker ni el despliegue.
El launcher `scripts/dev.py` conserva sus procesos anteriores; iniciar el comando
independiente cuando se necesite lista de espera sin FCM.

Variables nuevas, idénticas en API y procesador:

| Variable | Predeterminado | Rango |
|---|---:|---:|
| `LISTA_ESPERA_HORIZONTE_DIAS` | 90 | 1–365 |
| `LISTA_ESPERA_OFERTA_MINUTOS` | 15 | 1–60 |

Un valor inválido impide iniciar. `APP_TIMEZONE` sigue siendo la zona validada
existente (predeterminada America/La_Paz). Los instantes se guardan en UTC; fecha
y hora de agenda representan hora local de la aplicación.

## Contratos

Prefijo `/agenda-citas/lista-espera`. OpenAPI disponible con la aplicación.
Los ejemplos de `lista_espera_contratos.json` se obtienen ejecutando TestClient
contra FastAPI con datos sintéticos, sin conexiones externas ni tokens guardados.

| Método | Ruta | Autorización |
|---|---|---|
| POST | `/solicitudes` | Paciente tenant |
| GET | `/mis-solicitudes` | Paciente tenant |
| PATCH | `/solicitudes/{id}/cancelar` | Propietario o personal con ESCRITURA |
| GET | `/mis-ofertas` | Paciente tenant |
| GET | `/ofertas/{id}` | Propietario |
| POST | `/ofertas/{id}/aceptar` | Propietario |
| POST | `/ofertas/{id}/rechazar` | Propietario |
| GET | `/solicitudes` | Personal con LECTURA |
| GET | `/ofertas` | Personal con LECTURA |
| GET | `/reasignaciones` | Personal con LECTURA |
| GET | `/indicadores` | Personal con LECTURA |

Función RBAC: `Gestionar lista de espera`, en `Agenda y Citas`. La migración
asigna AMBAS a los roles activos Administrador/Admin/Recepcionista por nombre;
otros roles se autorizan por el catálogo. Un administrador no acepta ofertas
en nombre del paciente. Los JWT legacy y SaaS se rechazan en todas estas rutas.

POST de solicitud: `oftalmologo_id`, `fecha_preferida`,
`hora_inicio_preferida`, `hora_fin_preferida`, `motivo` opcional. No acepta
`paciente_id`, tenant, estado ni vencimiento. Las horas deben tener precisión
de minutos, sin zona; franja mínima 30 minutos, dentro del horizonte y futura.
Una solicitud activa por paciente/médico/fecha. Si existe turno compatible
convencional responde 409; no crea una solicitud innecesaria.

Respuestas de operaciones: `{solicitud, servidor_ahora}` o
`{oferta, servidor_ahora}`. Aceptación: `{oferta, cita, servidor_ahora}`.
GET paginados: `{items,total,page,page_size,total_pages,servidor_ahora}`;
`page>=1`, `1<=page_size<=100`, predeterminado 20. Propias aceptan `estado`;
administrativas aceptan además médico y fecha/rango; indicadores y reasignaciones
aceptan médico/rango. Ofertas incluyen horario, estado y cita generada, sin revelar
la cita original cancelada. Páginas vacías tienen `total_pages=0`.

Errores: 400 regla temporal, 401 JWT/contexto, 403 rol/permiso/perfil inactivo,
404 recurso inexistente o ajeno, 409 duplicado/ocupación/estado, 422 contrato,
503 clínica sin migración o instalación parcial. Las dependencias existentes
conservan los errores de disponibilidad del tenant. Un conflicto que ya procesó
el vencimiento se emite después del commit; el avance válido no se revierte.

## Persistencia y estados

Tablas privadas de cada base tenant; sin columna tenant_id redundante:

* `lista_espera`: paciente, médico, día, franja, motivo, solicitud/expiración/
  actualización. ACTIVA -> CUMPLIDA/CANCELADA/EXPIRADA.
* `vacante_cita`: evento original único, médico e intervalo fotografiado.
  ABIERTA -> ASIGNADA/LIBERADA/INVALIDADA.
* `oferta_cita`: solicitud, vacante, vigencia/respuesta/cierre y cita generada
  única. PENDIENTE -> ACEPTADA/RECHAZADA/EXPIRADA/CANCELADA/INVALIDADA.

PK bigint identity; FK RESTRICT; CHECKs de estados, tiempos y aceptación;
unicidades parciales para solicitud activa, vacante abierta y ofertas pendientes;
unicidad del intento solicitud/vacante. No se borran filas ni se reactiva una
solicitud terminada. Rechazo/expiración de oferta conserva la solicitud vigente,
pero impide volver a ofrecerle esa misma vacante. `Cita.EN_ESPERA` no cambia.

El vencimiento de oferta es el mínimo entre plazo configurado e inicio de cita.
No se ofrece si resta menos de un minuto. La solicitud vence al fin de la franja.
El worker decide con reloj servidor y reanuda vacantes abiertas tras reinicios.

Las vacantes se crean dentro de la cancelación o reprogramación efectiva,
asociadas a su evento y solo si los 30 minutos anteriores quedaron libres.
Reprogramar una cita cancelada no libera otra vez. CU09 y CU10 descuentan las
vacantes ABIERTA, aunque su oferta haya vencido hasta que el ciclo avance.

## Transacciones y concurrencia

`reservas.coordinar` obtiene `pg_advisory_xact_lock(736205,1)` dentro de la base
tenant. Es una decisión conservadora: serializa escritores de agenda de una
clínica, incluso en médicos distintos, para estabilizar candidatos y prevenir
deadlocks entre pacientes compartidos. Después bloquea filas en orden:
oftalmólogo, pacientes identificados de antemano por ID, vacantes, solicitudes,
ofertas. Los conjuntos activos se refrescan con populate_existing; los recursos
leídos antes de esperar se refrescan explícitamente. No se adquieren nuevos
pacientes fuera de orden: una ampliación interna imprevista falla y revierte.

El mismo mecanismo cubre CU10, configuración CU11, consulta clínica CU15 y lista
de espera. No garantiza escrituras SQL externas que ignoren este protocolo.
SQLite permite pruebas funcionales, no demuestra concurrencia PostgreSQL.

`registrar_cita_interna` conserva validaciones, bitácora y eventos sin commit.
Su entrada pública conserva commit/rollback. Aceptar confirma cita + oferta +
solicitud + vacante + evento + bitácora + bandeja/outbox juntos. Repetir aceptación
devuelve la cita ya creada. Nunca se envía FCM bajo locks de negocio.

No se agregan exclusiones PostgreSQL sobre citas históricas ni se cambian
indiscriminadamente sus estados. La prevención de solapamientos de citas depende
de la coordinación común y revalidación, probadas con sesiones independientes.

## Notificaciones

Tipo existente ACTUALIZACION_OPERATIVA, título "Tienes una oferta de cita",
clave `oferta:{id}:generada`, navegación `{pantalla,oferta_id,seccion,accion}`.
`cita_id` es nulo; no contiene información de quien canceló ni motivo clínico.
Reutiliza `encolar_entregas`, preferencias, leases y reintentos. La bandeja existe
sin push. Finalizar una oferta marca su notificación cancelada y omite entregas
pendientes/reclamadas obsoletas. El worker revalida la oferta antes de enviar.
Un mensaje aceptado por el proveedor puede llegar tarde: el cliente debe consultar
el detalle actual. Flutter aún necesita integrar oferta_id; no se modificó aquí.

## Migraciones y coordinación

Nueva versión `v10-sprint5-lista-espera`, desde v9 y versiones anteriores
admitidas por el bundle, conservando sus baselines y checksums.

* `versions/20261208000000_lista_espera.sql` (transacción controlada por runner).
* `000_preflight_lista_espera.sql` y `999_verify_lista_espera.sql` conservan las
  comprobaciones anteriores y añaden las nuevas; SQL histórico intacto.
* Las nuevas tablas tienen RLS sin políticas públicas y revocación de grants a
  PUBLIC/anon/authenticated. FastAPI requiere un rol DB propietario/bypassRLS
  autorizado; no se depende de Supabase Auth. Verificar ese rol en staging.
* El aprovisionador comprueba tablas nuevas y etapas de push antes de estampar
  el ledger/versionar, y rechaza instalaciones parciales. La plantilla base
  protegida mantiene sus validaciones de estructura/conteos anteriores.
* Para migrar se sigue `scripts/saas/migrate_active_tenants.py`: plan, hash de
  confirmación y bandera existentes. No ejecutar contra producción durante esta
  fase. Es necesario revisar el catálogo real del módulo antes de aplicar.

Coordinar con Salet versión v10, orden/checksum del manifiesto, función RBAC,
locks de cambios de estado y la relación de QR con la cita definitiva. No se
implementan QR, adherencia, mediciones ni interfaces en este bloque.

## Pruebas reproducibles

```powershell
& .\venv\Scripts\python.exe -B scripts/run_backend_tests.py -q tests/test_lista_espera.py tests/test_lista_espera_api.py
```

El runner ignora `.env` y bloquea red externa/PostgreSQL no autorizado.
Para concurrencia real, crear una base desechable separada `si2_sprint5_test`
en loopback y habilitar explícitamente:

```powershell
$env:LISTA_ESPERA_TEST_DATABASE_URL='postgresql+psycopg://USUARIO@127.0.0.1:PUERTO/si2_sprint5_test'
$env:LISTA_ESPERA_TEST_ALLOW='1'
& .\venv\Scripts\python.exe -B scripts/run_backend_tests.py -q tests/test_lista_espera_postgres.py
```

ATENCIÓN: el fixture PostgreSQL recrea el esquema public de esa base desechable
en cada caso; no ejecutarlo con pytest-xdist ni en una base con datos que deban
conservarse. Rechaza host remoto, otro nombre o ausencia de opt-in.

Las pruebas aplican el SQL v10 real y usan conexiones independientes. La ejecución
realizada empleó PostgreSQL 18.6 temporal, usuario exclusivo sprint5_test y puerto
55439; no el servicio habitual de 5432. La instancia se detiene al terminar.

Pendiente antes de operación: aplicar plan en staging autorizado, validar esquema
físico/rol DB/grants de cada tenant y después integrar Angular/Flutter y probar FCM
en dispositivo. El código no activa por sí mismo ningún despliegue o migración.

## Resultados de esta fase

* Suite completa: 2853 aprobadas, 0 fallidas, 53 omitidas por las guardas/requisitos
  de las suites existentes. Se ejecutó con PostgreSQL de lista de espera habilitado.
* Comprobación final tras proteger el cruce de medianoche: 255 aprobadas, 0 fallidas,
  0 omitidas, incluyendo agenda, lista de espera, migrador y restauración.
* Hay 48 casos nuevos de lista de espera (incluidas parametrizaciones): 36
  funcionales/HTTP y 12 de PostgreSQL real. Los conjuntos anteriores se solapan;
  no sumar sus cantidades como si fueran pruebas distintas.
* PostgreSQL 18.6: SQL histórico push + v10, preflight/verificación completos,
  CHECK de duración, unicidad y carreras con sesiones independientes.
* Los cuatro SQL históricos normalizados tienen exactamente los bytes de HEAD
  y los checksums originales. Ninguno tiene cambios lógicos ni quedó preparado
  para commit. `git diff --check` correcto.
* JWT/RBAC/propiedad/aislamiento HTTP probados con bases SQLite independientes;
  resolución multitenant existente cubierta por la regresión. No se consultaron
  clínicas reales ni se validó FCM contra dispositivos.
* La suite completa emitió advertencias; no se trataron como fallos ni se
  eliminaron validaciones para pasar las pruebas.

## Inventario de archivos

Nuevos (18):

- `app/modules/gestion_agenda_citas/api/lista_espera.py`
- `app/modules/gestion_agenda_citas/lista_espera_runner.py`
- `app/modules/gestion_agenda_citas/models/lista_espera.py`
- `app/modules/gestion_agenda_citas/repositories/lista_espera.py`
- `app/modules/gestion_agenda_citas/schemas/lista_espera.py`
- `app/modules/gestion_agenda_citas/services/lista_espera.py`
- `app/modules/gestion_agenda_citas/services/lista_espera_notificaciones.py`
- `app/modules/gestion_agenda_citas/services/reservas.py`
- `database/tenant_migrations/000_preflight_lista_espera.sql`
- `database/tenant_migrations/999_verify_lista_espera.sql`
- `database/tenant_migrations/versions/20261208000000_lista_espera.sql`
- `docs/LISTA_ESPERA_BACKEND.md`
- `docs/lista_espera_contratos.json`
- `scripts/run_backend_tests.py`
- `tests/lista_espera_support.py`
- `tests/test_lista_espera.py`
- `tests/test_lista_espera_api.py`
- `tests/test_lista_espera_postgres.py`

Modificados (19):

- `.env.example`
- `.env.fcm-worker.example`
- `app/core/config.py`
- `app/main.py`
- `app/modules/administracion_saas/tenant_migrator.py`
- `app/modules/gestion_agenda_citas/services/citas.py`
- `app/modules/gestion_agenda_citas/services/configuracion.py`
- `app/modules/gestion_agenda_citas/services/service.py`
- `app/modules/gestion_historial_clinico/services/service.py`
- `app/modules/notificaciones_push/orquestacion.py`
- `app/modules/notificaciones_push/schemas/http.py`
- `app/modules/notificaciones_push/services/worker_fcm.py`
- `database/tenant_migrations/manifest.json`
- `scripts/saas/provision_tenant.py`
- `tests/test_cu31_tenant_migrator.py`
- `tests/test_cu36_i1_ledger_restore.py`
- `tests/test_cu3c52_revocacion_global_push.py`
- `tests/test_cu3c5_worker_fcm_push.py`
- `tests/test_notificaciones_push_persistence.py`
