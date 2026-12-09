-- CANDIDATA 20261209000000. Artefacto de trabajo sujeto a coordinación con Miguel.
-- No está en manifest.json/runner y no debe ejecutarse en bases compartidas.

CREATE TABLE seguimiento_tratamiento (
    id BIGSERIAL PRIMARY KEY,
    detalle_receta_id BIGINT NOT NULL
        REFERENCES detalle_receta(id) ON DELETE RESTRICT,
    estado VARCHAR(16) NOT NULL DEFAULT 'ACTIVO',
    fecha_inicio DATE NOT NULL,
    fecha_fin DATE NOT NULL,
    zona_horaria VARCHAR(64) NOT NULL,
    creado_por_usuario_id BIGINT NOT NULL
        REFERENCES usuario(id) ON DELETE RESTRICT,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    version INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT uq_seguimiento_detalle_receta UNIQUE (detalle_receta_id),
    CONSTRAINT ck_seguimiento_estado
        CHECK (estado IN ('ACTIVO', 'SUSPENDIDO', 'FINALIZADO')),
    CONSTRAINT ck_seguimiento_rango_90_dias
        CHECK (fecha_fin >= fecha_inicio AND fecha_fin - fecha_inicio <= 89),
    CONSTRAINT ck_seguimiento_zona_no_vacia CHECK (length(trim(zona_horaria)) > 0),
    CONSTRAINT ck_seguimiento_version_positiva CHECK (version >= 1)
);

CREATE INDEX ix_seguimiento_estado_fin
    ON seguimiento_tratamiento (estado, fecha_fin);

CREATE TABLE seguimiento_horario (
    id BIGSERIAL PRIMARY KEY,
    seguimiento_id BIGINT NOT NULL
        REFERENCES seguimiento_tratamiento(id) ON DELETE RESTRICT,
    dia_semana SMALLINT NOT NULL,
    hora_local TIME WITHOUT TIME ZONE NOT NULL,
    vigencia_desde DATE NOT NULL,
    vigencia_hasta DATE NOT NULL,
    anulada_en TIMESTAMPTZ,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_seguimiento_horario_version
        UNIQUE (seguimiento_id, dia_semana, hora_local, vigencia_desde),
    CONSTRAINT uq_horario_id_seguimiento UNIQUE (id, seguimiento_id),
    CONSTRAINT ck_horario_dia_semana CHECK (dia_semana BETWEEN 1 AND 7),
    CONSTRAINT ck_horario_vigencia CHECK (vigencia_hasta >= vigencia_desde)
);

CREATE INDEX ix_horario_vigente_seguimiento
    ON seguimiento_horario (seguimiento_id, vigencia_desde, vigencia_hasta)
    WHERE anulada_en IS NULL;

CREATE TABLE aplicacion_programada (
    id BIGSERIAL PRIMARY KEY,
    seguimiento_id BIGINT NOT NULL,
    horario_id BIGINT NOT NULL,
    fecha_local DATE NOT NULL,
    hora_local TIME WITHOUT TIME ZONE NOT NULL,
    instante_programado TIMESTAMPTZ NOT NULL,
    estado VARCHAR(16) NOT NULL DEFAULT 'PENDIENTE',
    registrado_por_usuario_id BIGINT
        REFERENCES usuario(id) ON DELETE SET NULL,
    registrado_en TIMESTAMPTZ,
    actualizado_en TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    version INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT fk_aplicacion_seguimiento
        FOREIGN KEY (seguimiento_id) REFERENCES seguimiento_tratamiento(id) ON DELETE RESTRICT,
    CONSTRAINT fk_aplicacion_horario_mismo_seguimiento
        FOREIGN KEY (horario_id, seguimiento_id)
        REFERENCES seguimiento_horario(id, seguimiento_id) ON DELETE RESTRICT,
    CONSTRAINT ck_aplicacion_estado
        CHECK (estado IN ('PENDIENTE', 'REALIZADA', 'OMITIDA', 'ANULADA')),
    CONSTRAINT ck_aplicacion_version_positiva CHECK (version >= 1),
    CONSTRAINT ck_aplicacion_registro_coherente CHECK (
        (estado IN ('REALIZADA', 'OMITIDA') AND registrado_en IS NOT NULL)
        OR (estado IN ('PENDIENTE', 'ANULADA') AND registrado_en IS NULL)
    )
);

CREATE UNIQUE INDEX uq_aplicacion_programada_no_anulada
    ON aplicacion_programada (seguimiento_id, fecha_local, hora_local)
    WHERE estado <> 'ANULADA';
CREATE INDEX ix_aplicacion_seguimiento_fecha_estado
    ON aplicacion_programada (seguimiento_id, fecha_local, estado);
CREATE INDEX ix_aplicacion_estado_instante
    ON aplicacion_programada (estado, instante_programado);

-- Canal separado para el consentimiento de recordatorios de medicamentos.
ALTER TABLE preferencia_notificacion
    ADD COLUMN recordatorios_medicamentos BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE notificacion DROP CONSTRAINT ck_notificacion_tipo;
ALTER TABLE notificacion ADD CONSTRAINT ck_notificacion_tipo CHECK (
    tipo IN (
        'CITA_CREADA', 'CITA_CONFIRMADA', 'CITA_REPROGRAMADA',
        'CITA_CANCELADA', 'RECORDATORIO_CITA', 'RECORDATORIO_MEDICAMENTO',
        'ACTUALIZACION_OPERATIVA'
    )
);

-- RBAC. Se resuelven nombres naturales; no se fijan IDs ni se alteran roles existentes.
INSERT INTO modulo (nombre, descripcion, estado)
SELECT 'Seguimiento de Tratamientos', 'Seguimiento de aplicaciones y adherencia', TRUE
WHERE NOT EXISTS (SELECT 1 FROM modulo WHERE nombre = 'Seguimiento de Tratamientos');

INSERT INTO funcion (modulo_id, nombre, descripcion, estado)
SELECT m.id, f.nombre, f.descripcion, TRUE
FROM modulo m
CROSS JOIN (VALUES
    ('Configurar seguimiento de tratamientos', 'Activar un seguimiento sobre una receta vigente'),
    ('Consultar adherencia de pacientes', 'Consultar seguimientos e indicadores de pacientes autorizados'),
    ('Modificar horarios de seguimiento', 'Versionar y reemplazar horarios futuros'),
    ('Suspender o finalizar seguimiento', 'Suspender o cerrar un seguimiento'),
    ('Consultar tratamientos propios', 'Consultar seguimientos del paciente autenticado'),
    ('Registrar cumplimiento propio', 'Registrar o corregir una aplicación propia')
) AS f(nombre, descripcion)
WHERE m.nombre = 'Seguimiento de Tratamientos'
  AND NOT EXISTS (
      SELECT 1 FROM funcion x WHERE x.modulo_id = m.id AND x.nombre = f.nombre
  );

WITH permisos(rol_nombre, funcion_nombre, accion_nombre) AS (
    VALUES
      ('Oftalmologo', 'Configurar seguimiento de tratamientos', 'ESCRITURA'),
      ('Oftalmólogo', 'Configurar seguimiento de tratamientos', 'ESCRITURA'),
      ('Administrador', 'Configurar seguimiento de tratamientos', 'ESCRITURA'),
      ('Admin', 'Configurar seguimiento de tratamientos', 'ESCRITURA'),
      ('Oftalmologo', 'Consultar adherencia de pacientes', 'LECTURA'),
      ('Oftalmólogo', 'Consultar adherencia de pacientes', 'LECTURA'),
      ('Administrador', 'Consultar adherencia de pacientes', 'LECTURA'),
      ('Admin', 'Consultar adherencia de pacientes', 'LECTURA'),
      ('Oftalmologo', 'Modificar horarios de seguimiento', 'ESCRITURA'),
      ('Oftalmólogo', 'Modificar horarios de seguimiento', 'ESCRITURA'),
      ('Administrador', 'Modificar horarios de seguimiento', 'ESCRITURA'),
      ('Admin', 'Modificar horarios de seguimiento', 'ESCRITURA'),
      ('Oftalmologo', 'Suspender o finalizar seguimiento', 'ESCRITURA'),
      ('Oftalmólogo', 'Suspender o finalizar seguimiento', 'ESCRITURA'),
      ('Administrador', 'Suspender o finalizar seguimiento', 'ESCRITURA'),
      ('Admin', 'Suspender o finalizar seguimiento', 'ESCRITURA'),
      ('Paciente', 'Consultar tratamientos propios', 'LECTURA'),
      ('Paciente', 'Registrar cumplimiento propio', 'ESCRITURA')
)
INSERT INTO rol_funcion (rol_id, funcion_id, accion_id)
SELECT DISTINCT r.id, f.id, a.id
FROM permisos p
JOIN rol r ON lower(trim(r.nombre)) = lower(trim(p.rol_nombre))
JOIN modulo m ON m.nombre = 'Seguimiento de Tratamientos'
JOIN funcion f ON f.modulo_id = m.id AND f.nombre = p.funcion_nombre
JOIN accion a ON upper(trim(a.nombre)) = p.accion_nombre
WHERE r.estado IS TRUE AND m.estado IS TRUE AND f.estado IS TRUE AND a.estado IS TRUE
ON CONFLICT (rol_id, funcion_id) DO UPDATE SET accion_id = EXCLUDED.accion_id;
