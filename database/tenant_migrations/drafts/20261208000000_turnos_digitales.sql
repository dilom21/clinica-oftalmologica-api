-- ASIGNACIÓN PROVISIONAL: 20261208000000 (pendiente de coordinar con Miguel).
-- Artefacto de diseño; todavía no está registrado en manifest.json ni en el
-- runner y no se debe aplicar a ninguna base hasta su integración aprobada.
-- La transacción pertenece al runner de tenant_migrations.

CREATE TABLE turno_contador (
    id BIGSERIAL PRIMARY KEY,
    fecha DATE NOT NULL,
    oftalmologo_id BIGINT NOT NULL
        REFERENCES oftalmologo(id) ON DELETE RESTRICT,
    ultimo_numero INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT uq_turno_contador_fecha_oftalmologo
        UNIQUE (fecha, oftalmologo_id),
    CONSTRAINT ck_turno_contador_no_negativo
        CHECK (ultimo_numero >= 0)
);

CREATE TABLE turno_digital (
    id BIGSERIAL PRIMARY KEY,
    cita_id BIGINT NOT NULL
        REFERENCES cita(id) ON DELETE RESTRICT,
    oftalmologo_id BIGINT NOT NULL
        REFERENCES oftalmologo(id) ON DELETE RESTRICT,
    fecha DATE NOT NULL,
    numero INTEGER,
    estado VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE_CHECKIN',
    codigo_qr_hash VARCHAR(64),
    codigo_qr_expira_at TIMESTAMPTZ,
    codigo_qr_usado_at TIMESTAMPTZ,
    llegada_at TIMESTAMPTZ,
    llamado_at TIMESTAMPTZ,
    inicio_at TIMESTAMPTZ,
    finalizacion_at TIMESTAMPTZ,
    cancelacion_at TIMESTAMPTZ,
    fecha_registro TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    fecha_actualizacion TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_turno_digital_cita_id UNIQUE (cita_id),
    CONSTRAINT uq_turno_digital_fecha_oftalmologo_numero
        UNIQUE (fecha, oftalmologo_id, numero),
    CONSTRAINT uq_turno_digital_codigo_qr_hash UNIQUE (codigo_qr_hash),
    CONSTRAINT ck_turno_digital_estado CHECK (
        estado IN (
            'PENDIENTE_CHECKIN', 'EN_ESPERA', 'LLAMADO', 'EN_ATENCION',
            'ATENDIDO', 'CANCELADO'
        )
    ),
    CONSTRAINT ck_turno_digital_codigo_qr_hash CHECK (
        codigo_qr_hash IS NULL OR length(codigo_qr_hash) = 64
    ),
    CONSTRAINT ck_turno_digital_numero CHECK (numero IS NULL OR numero > 0)
);

CREATE INDEX ix_turno_digital_fila
    ON turno_digital (fecha, oftalmologo_id, estado, numero);

-- RBAC mínimo del módulo. No se insertan IDs manuales: se reutilizan las
-- secuencias existentes y las restricciones naturales del catálogo.
INSERT INTO modulo (nombre, descripcion, estado)
SELECT 'Turnos Digitales', 'Registro y seguimiento de turnos presenciales', TRUE
WHERE NOT EXISTS (
    SELECT 1 FROM modulo WHERE nombre = 'Turnos Digitales'
);

INSERT INTO funcion (modulo_id, nombre, descripcion, estado)
SELECT m.id, f.nombre, f.descripcion, TRUE
FROM modulo AS m
CROSS JOIN (VALUES
    ('Generar QR de turno propio', 'Emitir o renovar el QR de una cita propia'),
    ('Consultar turnos propios', 'Consultar los turnos del paciente autenticado'),
    ('Registrar llegada de turno', 'Validar QR y registrar check-in'),
    ('Consultar fila de atención', 'Consultar la fila por fecha y oftalmólogo'),
    ('Llamar siguiente turno', 'Llamar el siguiente turno en espera'),
    ('Iniciar atención de turno', 'Iniciar la atención del turno asignado'),
    ('Cancelar turno digital', 'Cancelar un turno antes de iniciar atención'),
    ('Consultar pantalla de sala de espera', 'Consultar solo los números llamados')
) AS f(nombre, descripcion)
WHERE m.nombre = 'Turnos Digitales'
  AND NOT EXISTS (
      SELECT 1 FROM funcion existente
      WHERE existente.modulo_id = m.id AND existente.nombre = f.nombre
  );

WITH permisos(rol_nombre, funcion_nombre, accion_nombre) AS (
    VALUES
      ('Paciente', 'Generar QR de turno propio', 'ESCRITURA'),
      ('Paciente', 'Consultar turnos propios', 'LECTURA'),
      ('Recepcionista', 'Registrar llegada de turno', 'ESCRITURA'),
      ('Administrador', 'Registrar llegada de turno', 'ESCRITURA'),
      ('Recepcionista', 'Consultar fila de atención', 'LECTURA'),
      ('Administrador', 'Consultar fila de atención', 'LECTURA'),
      ('Oftalmologo', 'Consultar fila de atención', 'LECTURA'),
      ('Oftalmólogo', 'Consultar fila de atención', 'LECTURA'),
      ('Recepcionista', 'Llamar siguiente turno', 'ESCRITURA'),
      ('Administrador', 'Llamar siguiente turno', 'ESCRITURA'),
      ('Oftalmologo', 'Iniciar atención de turno', 'ESCRITURA'),
      ('Oftalmólogo', 'Iniciar atención de turno', 'ESCRITURA'),
      ('Recepcionista', 'Cancelar turno digital', 'ESCRITURA'),
      ('Administrador', 'Cancelar turno digital', 'ESCRITURA'),
      ('Recepcionista', 'Consultar pantalla de sala de espera', 'LECTURA'),
      ('Administrador', 'Consultar pantalla de sala de espera', 'LECTURA'),
      ('Oftalmologo', 'Consultar pantalla de sala de espera', 'LECTURA'),
      ('Oftalmólogo', 'Consultar pantalla de sala de espera', 'LECTURA')
)
INSERT INTO rol_funcion (rol_id, funcion_id, accion_id)
SELECT r.id, f.id, a.id
FROM permisos AS p
JOIN rol AS r ON lower(trim(r.nombre)) = lower(trim(p.rol_nombre))
JOIN modulo AS m ON m.nombre = 'Turnos Digitales'
JOIN funcion AS f ON f.modulo_id = m.id AND f.nombre = p.funcion_nombre
JOIN accion AS a ON upper(trim(a.nombre)) = p.accion_nombre
WHERE r.estado IS TRUE AND m.estado IS TRUE AND f.estado IS TRUE AND a.estado IS TRUE
ON CONFLICT (rol_id, funcion_id)
DO UPDATE SET accion_id = EXCLUDED.accion_id;
