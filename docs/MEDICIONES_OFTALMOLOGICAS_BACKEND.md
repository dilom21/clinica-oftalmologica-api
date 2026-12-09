# Mediciones oftalmológicas y evolución visual

La API amplía CU18 con un agrupador de mediciones estructuradas por consulta. CU25
sigue mostrando los exámenes narrativos vigentes. Las mediciones del paciente se
cargan por separado y requieren publicación explícita de cada versión. El contrato
fuente está en OpenAPI y en los modelos Pydantic de
[`schemas/mediciones.py`](../app/modules/gestion_historial_clinico/schemas/mediciones.py).
Los [ejemplos HTTP](mediciones_oftalmologicas_contratos.json) se obtienen con
FastAPI TestClient, JWT firmados sintéticos y dos bases PostgreSQL temporales.

## Datos e integridad

| Estructura | Relación y función |
| --- | --- |
| `examen_oftalmologico.tipo_registro` | GENERAL por defecto. El índice parcial permite un MEDICIONES_ESTRUCTURADAS por consulta. |
| `medicion_oftalmologica` | BIGINT de identidad. FK al agrupador con discriminador. Consulta, oftalmólogo, historial y paciente se resuelven por relaciones clínicas existentes. |
| `medicion_operacion` | UUID, actor, consulta, operación, clave, SHA-256 y fecha. Clave única por usuario en cada tenant. |
| `medicion_operacion_registro` | Relaciones entre operación y mediciones creadas con FK RESTRICT. |

Una medición conserva el valor original, los componentes numéricos, el tipo,
ojo, método, condición, formato, distancia, convención, fecha de captura y
observaciones profesionales y publicables. Registra el usuario de captura, el
estado vigente de publicación, su actor y fecha, la cadena de versiones, la
revisión de concurrencia y las fechas del servidor.

Los índices parciales controlan versión vigente, agrupador y contexto vigente.
El contexto incluye tipo, ojo, método, condición, formato, distancia, convención
y numerador Snellen. Las expresiones con `coalesce` cierran el caso de NULL en
la unicidad. La unicidad de cadena/número y de sucesor, más la FK compuesta,
mantienen cada corrección en el mismo examen y cadena. Los índices de historial
y publicación ordenan por fecha e ID. Las FK RESTRICT conservan el examen
estructurado y las versiones vinculadas a operaciones. La API ofrece registro,
corrección, publicación y revocación. ANULADA queda reservado como estado de datos.

El registro de un lote crea el agrupador si hace falta, las mediciones, la
operación y la bitácora en una sola transacción. Las mutaciones bloquean usuario,
consulta, agrupador y medición en ese orden, cuando cada registro existe. Los
índices PostgreSQL deciden conflictos de unicidad incluso con sesiones
independientes. Una corrección conserva los valores anteriores, fecha clínica,
consulta y cadena. Enlaza la versión anterior, incrementa su revisión, la marca
REEMPLAZADA y crea otra versión privada. Motivo y actor quedan en la cadena y
en bitácora. Se continúa trabajando sobre consultas activas ligadas a citas
ATENDIDA, igual que CU18.

## Captura

- Enviar decimales como cadenas para conservar precisión. PIO, esfera y cilindro
  admiten hasta tres decimales efectivos y cinco dígitos enteros. Distancia
  admite hasta dos decimales en centímetros. El almacenamiento numérico común
  usa NUMERIC(12,5) y devuelve cadenas. Los decimales de refracción usan
  NUMERIC(8,3). La API rechaza precisión excesiva, NaN, infinitos y booleanos.
- **Agudeza visual.** OD/OI, formato SNELLEN o CUALITATIVO, condición
  CON_CORRECCION o SIN_CORRECCION y método. `valor_original.snellen` admite
  dos enteros positivos separados por una barra. logMAR se calcula con
  `log10(denominador/numerador)` a cinco decimales. 20/20 produce 0.00000,
  20/40 y 6/12 producen 0.30103. El original se conserva.
- **Agudeza cualitativa.** `valor_original.cualitativo` admite CONTAR_DEDOS,
  MOVIMIENTO_MANOS, PERCEPCION_LUMINOSA o SIN_PERCEPCION_LUMINOSA.
  `descripcion` y distancia son opcionales. El valor numérico queda nulo.
- **PIO.** `unidad: "mmHg"`, `valor_original.valor` y `valor_numerico` deben
  coincidir. Un valor positivo es una regla provisional de captura estructural.
- **Refracción.** `unidad: "D"`, componentes presentes tanto en
  `valor_original` como en los campos numéricos correspondientes. Esfera y
  cilindro admiten cero. Con cilindro distinto de cero se exige convención
  POSITIVO/NEGATIVO compatible y eje entero 1–180 grados. Cero y eje ausente
  se distinguen. Un eje 0 recibe 422. Se admite esfera sola o cilindro válido
  sin esfera. La convención original se conserva.
- **Métodos.** CARTILLA_SNELLEN, CARTILLA_LOGMAR, CUALITATIVO y DESCONOCIDO
  para agudeza según formato. GOLDMANN, AIRE, REBOTE, APLANACION_OTRA y
  DESCONOCIDO para PIO. SUBJETIVA, AUTOREFRACCION, RETINOSCOPIA y DESCONOCIDO
  para refracción. PIO/refracción usan NO_APLICA como condición y DECIMAL como
  formato. Cuando se omite el formato, la API lo deriva del tipo.
- Lotes de 1 a 30 entradas. Se permite un solo ojo y un solo tipo. La fecha
  clínica incluye zona horaria. Los campos adicionales en entradas y filtros
  se rechazan. Los clientes deben tratar `null` como ausencia.

## Identidad y publicación

| Actor | Lectura | Escritura |
| --- | --- | --- |
| Oftalmólogo activo, con permiso y una consulta activa propia del paciente | Historial y evolución del paciente atendido. | Sobre consultas propias activas, con permiso de escritura. |
| Paciente activo con JWT tenant | Exclusivamente versiones propias vigentes y publicadas, con autorización registrada y cadena clínica activa. | — |
| Administrador clínico, recepción, otros roles y administrador SaaS | — | — |

Las rutas requieren JWT tenant firmado. El servidor abre la sesión de la clínica
resuelta desde el token y carga usuario y rol actuales. Los permisos se resuelven
mediante las funciones Gestionar mediciones oftalmológicas y Consultar evolución
oftalmológica. La migración asigna AMBAS y LECTURA, respectivamente, al rol
Oftalmólogo activo. El servicio exige además perfil profesional y ámbito clínico.

Registrar o corregir deja la nueva versión privada. El PATCH de visibilidad usa
`revision_esperada` y motivo. Una revocación retira el registro de las respuestas
posteriores de historial, detalle, conteos y evolución. Las notas internas se
excluyen mediante un esquema explícito del paciente. Las respuestas de las rutas
nuevas usan `Cache-Control: private, no-store`. Cada cliente debe revalidar al
volver a una vista y limpiar los datos al cambiar sesión o tenant.

CU18 conserva sus endpoints narrativos. Su repositorio filtra GENERAL incluso
para el acceso por ID. Así también se impide añadir resultados narrativos a un
agrupador estructurado. CU25 mantiene su política histórica sobre texto y no
proyecta el agrupador nuevo ni sus observaciones.

## Reenvíos y series

Los POST de registro y corrección requieren `Idempotency-Key` de 1–128
caracteres ASCII de entre letras, números, punto, guion, guion bajo y dos puntos.
Conservar la misma clave para un reintento de la misma acción. El SHA-256 se
calcula sobre JSON validado con claves ordenadas, incluyendo operación, consulta,
destino y contenido. Para registro, la fecha se canoniza a UTC. El orden del
lote y los valores originales son parte del contenido. Un reenvío idéntico
responde 200 con las mediciones correspondientes y su estado **actual**, tras
revalidar acceso. El primer envío responde 201. Cambiar el contenido con la
misma clave produce 409. El servidor guarda referencias y no una copia de
la previa respuesta clínica.

Las series usan la misma consulta de base con el filtro de publicación cuando
el lector es paciente. Los parámetros son `tipo`, `ojo`, `metodo`, `condicion`,
`formato`, `distancia_cm`, `convencion`, `desde` y `hasta`. Los límites de
fecha son inclusivos. Las series separan el contexto conocido, incluido el
numerador Snellen. Los formatos cualitativos, métodos desconocidos, ausencia
de distancia en agudeza y componentes faltantes se informan sin punto.
EJE siempre devuelve historial tabular. No se transponen graduaciones.

Cada punto contiene medición, consulta, fecha, original y valor gráfico.
`ultimo_id` y `anterior_id` apuntan a los dos últimos puntos del **subconjunto
devuelto**. Los campos `ultimo` y `anterior` incluyen esos puntos completos. El servidor toma hasta los 500 registros filtrados más recientes,
incluidos los no graficables, y ordena cronológicamente los puntos de cada serie.
`truncado: true` indica que se debe reducir el rango. Un punto solo no tiene
anterior. La evolución representa datos capturados sin interpretaciones clínicas.

## Rutas

Todas bajo `/historial-clinico`. Los GET paginados devuelven
`items`, `total`, `page` y `page_size`. El tamaño predeterminado es 20
y el máximo es 100. Las listas ordenan de más reciente a más antigua por fecha/ID.

| Método y ruta | Uso |
| --- | --- |
| POST `/consultas/{id}/mediciones` | Lote con fecha y mediciones. Responde operación, consulta, agrupador y registros. |
| GET `/consultas/{id}/mediciones` | Lista profesional. `incluir_versiones=true` añade las versiones históricas. |
| GET `/pacientes/{id}/mediciones` | Historial profesional paginado, con filtros. |
| GET `/pacientes/{id}/evolucion-visual` | Series profesionales. |
| POST `/mediciones/{id}/correcciones` | `nueva_medicion`, `motivo` y `revision_esperada`. |
| GET `/mediciones/{id}/versiones` | Cadena paginada, localizable por cualquier versión. |
| PATCH `/mediciones/{id}/visibilidad` | `visible_paciente`, `motivo` y `revision_esperada`. |
| GET `/mis-mediciones` | Historial autorizado de la sesión del paciente. |
| GET `/mi-informacion/consultas/{id}/mediciones` | Mediciones autorizadas de una consulta propia. |
| GET `/mi-evolucion-visual` | Series autorizadas. |

Las listas admiten AGUDEZA_VISUAL, PRESION_INTRAOCULAR y REFRACCION como
`tipo`. Evolución admite AGUDEZA_VISUAL, PRESION_INTRAOCULAR, ESFERA, CILINDRO
y EJE. Los IDs de las rutas profesionales son relativos al tenant.

401 indica autenticación inválida. 403 indica rol, perfil o permiso
insuficiente. 404 indica objeto ausente, fuera de ámbito o padre clínico
inactivo. 409 indica revisión, duplicado o clave en conflicto. 422 indica
entrada inválida. 503 indica tenant no disponible.

## Migración y reproducción

`20261209000000_mediciones_oftalmologicas.sql` añade las estructuras y RBAC.
El manifiesto v11 conserva los artefactos históricos y valida también los
preflight/postflight de v10. El baseline explícito de v10 preserva su ledger
en el migrador y en restore. Los marcadores de aprovisionamiento abarcan el
discriminador y las tres tablas. Una instalación parcial se rechaza. La
verificación se exige antes de publicar la versión de esquema de la clínica.

Las tablas nuevas tienen RLS y los roles públicos de Data API quedan sin
permisos directos. El acceso local del backend usa el rol propietario, igual
que en la prueba aislada y el patrón del módulo. Si la infraestructura usa
un rol de ejecución separado del propietario, debe configurarse y verificarse
su acceso en staging antes de habilitar estas rutas.

Desde API, con el clúster desechable existente ya iniciado en 127.0.0.1:55439:

```powershell
$env:LISTA_ESPERA_TEST_ALLOW='1'
$env:LISTA_ESPERA_TEST_DATABASE_URL='postgresql+psycopg://sprint5_test@127.0.0.1:55439/si2_sprint5_test'
& venv/Scripts/python.exe -B scripts/run_backend_tests.py -q tests/test_mediciones_oftalmologicas.py tests/test_mediciones_oftalmologicas_postgres.py tests/test_mediciones_oftalmologicas_api.py
& venv/Scripts/python.exe -B scripts/run_backend_tests.py -q tests/test_lista_espera.py tests/test_lista_espera_api.py tests/test_lista_espera_postgres.py
```

Para regenerar el JSON a partir de HTTP, añadir
`$env:MEDICIONES_EXPORTAR_CONTRATOS='1'` antes de la primera ejecución.
Las pruebas crean dos bases sintéticas y las eliminan al finalizar. Usan
el runner real para v10 → v11 y simulan únicamente el registro de versión del
Control Plane. El arranque de FastAPI en TestClient emplea resolución de
conexiones de prueba y valida los JWT con las dependencias de producción.

Los archivos nuevos están en las capas `api`, `models`, `repositories`,
`schemas` y `services` del módulo clínico. Los cambios existentes se concentran
en el router, el discriminador de examen, las proyecciones CU18/CU25,
manifiesto, migrador, aprovisionamiento y fixtures/regresiones de la versión.
La numeración v11 y los cambios compartidos de RBAC, baseline y clínica
deben coordinarse con Salet. Distancia pupilar, PDF y notificaciones de
resultados quedan fuera del alcance de este bloque.

## Resultados verificados

| Ejecución | Aprobadas | Fallidas | Omitidas |
| --- | ---: | ---: | ---: |
| Suite general durante esta fase | 2923 | 0 | 53 |
| Ejecución focalizada final de mediciones, CU13, CU15, CU18, CU25, migrador, aprovisionamiento y restore | 536 | 0 | 0 |
| Regresión final de lista de espera | 48 | 0 | 0 |

La focalizada incluye 46 pruebas nuevas (38 de validación, 4 de PostgreSQL
y 4 de contratos y seguridad HTTP, con 3 recorridos HTTP que también usan
PostgreSQL). La regresión de lista de espera incluye sus 12 casos opt-in de
PostgreSQL. Las ejecuciones se superponen y sus conteos se informan por separado.
La suite general comenzó antes de los últimos ajustes de evolución y
verificación de columnas. La focalizada final cubrió la versión entregada.

## Corrección de integración profesional

Los GET de consultas clínicas incluyen es_consulta_propia, calculado en el
servidor con usuario/rol y perfil de oftalmólogo activos y coincidencia del
usuario responsable. Angular lo combina con los permisos de mediciones para
mostrar escrituras. La consulta de agenda deja de ser requisito accidental.
El indicador es contexto de presentación; los servicios de escritura siguen
validando perfil, permiso, propiedad y vigencia en cada operación.
La regresión CU13/CU15/CU18/CU25 aprobó 147 pruebas en esta corrección.
