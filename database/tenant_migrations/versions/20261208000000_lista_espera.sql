-- Sprint 5: lista de espera. Runner owns the transaction.
SET LOCAL search_path = public, pg_catalog;

-- Fail closed: do not choose an arbitrary homonymous module.
DO $$ BEGIN
    IF (SELECT count(*) FROM modulo WHERE nombre='Agenda y Citas') <> 1 THEN
        RAISE EXCEPTION 'Lista de espera requiere un modulo Agenda y Citas unico';
    END IF;
END $$;

CREATE TABLE lista_espera (
	id BIGINT GENERATED ALWAYS AS IDENTITY,
	paciente_id BIGINT NOT NULL,
	oftalmologo_id BIGINT NOT NULL,
	fecha_preferida DATE NOT NULL,
	hora_inicio_preferida TIME WITHOUT TIME ZONE NOT NULL,
	hora_fin_preferida TIME WITHOUT TIME ZONE NOT NULL,
	motivo VARCHAR(255),
	fecha_solicitud TIMESTAMP WITH TIME ZONE NOT NULL,
	fecha_expiracion TIMESTAMP WITH TIME ZONE NOT NULL,
	fecha_actualizacion TIMESTAMP WITH TIME ZONE NOT NULL,
	estado VARCHAR(20) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_lista_espera_estado CHECK (estado IN ('ACTIVA','CUMPLIDA','CANCELADA','EXPIRADA')),
	CONSTRAINT ck_lista_espera_horas CHECK (hora_inicio_preferida < hora_fin_preferida),
	CONSTRAINT ck_lista_espera_duracion CHECK (hora_fin_preferida - hora_inicio_preferida >= interval '30 minutes'),
	CONSTRAINT ck_lista_espera_precision CHECK (extract(second from hora_inicio_preferida) = 0 AND extract(second from hora_fin_preferida) = 0),
	CONSTRAINT ck_lista_espera_expiracion CHECK (fecha_expiracion > fecha_solicitud),
	FOREIGN KEY(paciente_id) REFERENCES paciente (id) ON DELETE RESTRICT,
	FOREIGN KEY(oftalmologo_id) REFERENCES oftalmologo (id) ON DELETE RESTRICT
);

CREATE INDEX ix_lista_espera_fifo ON lista_espera (oftalmologo_id, fecha_preferida, fecha_solicitud, id) WHERE estado = 'ACTIVA';

CREATE INDEX ix_lista_espera_paciente ON lista_espera (paciente_id, fecha_solicitud, id);

CREATE UNIQUE INDEX uq_lista_espera_activa ON lista_espera (paciente_id, oftalmologo_id, fecha_preferida) WHERE estado = 'ACTIVA';

CREATE TABLE vacante_cita (
	id BIGINT GENERATED ALWAYS AS IDENTITY,
	cita_evento_id BIGINT NOT NULL,
	oftalmologo_id BIGINT NOT NULL,
	fecha DATE NOT NULL,
	hora_inicio TIME WITHOUT TIME ZONE NOT NULL,
	hora_fin TIME WITHOUT TIME ZONE NOT NULL,
	fecha_creacion TIMESTAMP WITH TIME ZONE NOT NULL,
	fecha_cierre TIMESTAMP WITH TIME ZONE,
	estado VARCHAR(20) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_vacante_cita_estado CHECK (estado IN ('ABIERTA','ASIGNADA','LIBERADA','INVALIDADA')),
	CONSTRAINT ck_vacante_cita_horas CHECK (hora_inicio < hora_fin),
	CONSTRAINT ck_vacante_cita_duracion CHECK (hora_fin - hora_inicio = interval '30 minutes'),
	CONSTRAINT ck_vacante_cita_precision CHECK (extract(second from hora_inicio) = 0 AND extract(second from hora_fin) = 0),
	CONSTRAINT ck_vacante_cita_cierre CHECK ((estado = 'ABIERTA' AND fecha_cierre IS NULL) OR (estado <> 'ABIERTA' AND fecha_cierre IS NOT NULL)),
	UNIQUE (cita_evento_id),
	FOREIGN KEY(cita_evento_id) REFERENCES cita_evento (id) ON DELETE RESTRICT,
	FOREIGN KEY(oftalmologo_id) REFERENCES oftalmologo (id) ON DELETE RESTRICT
);

CREATE INDEX ix_vacante_cita_agenda ON vacante_cita (oftalmologo_id, fecha, estado);

CREATE UNIQUE INDEX uq_vacante_cita_abierta ON vacante_cita (oftalmologo_id, fecha, hora_inicio) WHERE estado = 'ABIERTA';

CREATE TABLE oferta_cita (
	id BIGINT GENERATED ALWAYS AS IDENTITY,
	lista_espera_id BIGINT NOT NULL,
	vacante_cita_id BIGINT NOT NULL,
	fecha_generacion TIMESTAMP WITH TIME ZONE NOT NULL,
	fecha_expiracion TIMESTAMP WITH TIME ZONE NOT NULL,
	fecha_respuesta TIMESTAMP WITH TIME ZONE,
	fecha_cierre TIMESTAMP WITH TIME ZONE,
	estado VARCHAR(20) NOT NULL,
	cita_generada_id BIGINT,
	PRIMARY KEY (id),
	CONSTRAINT ck_oferta_cita_estado CHECK (estado IN ('PENDIENTE','ACEPTADA','RECHAZADA','EXPIRADA','CANCELADA','INVALIDADA')),
	CONSTRAINT ck_oferta_cita_expiracion CHECK (fecha_expiracion > fecha_generacion),
	CONSTRAINT ck_oferta_cita_cierre CHECK ((estado = 'PENDIENTE' AND fecha_cierre IS NULL) OR (estado <> 'PENDIENTE' AND fecha_cierre IS NOT NULL)),
	CONSTRAINT ck_oferta_cita_aceptacion CHECK ((estado = 'ACEPTADA' AND cita_generada_id IS NOT NULL AND fecha_respuesta IS NOT NULL) OR (estado <> 'ACEPTADA' AND cita_generada_id IS NULL)),
	CONSTRAINT ck_oferta_cita_respuesta CHECK (estado <> 'RECHAZADA' OR fecha_respuesta IS NOT NULL),
	CONSTRAINT uq_oferta_cita_intento UNIQUE (vacante_cita_id, lista_espera_id),
	FOREIGN KEY(lista_espera_id) REFERENCES lista_espera (id) ON DELETE RESTRICT,
	FOREIGN KEY(vacante_cita_id) REFERENCES vacante_cita (id) ON DELETE RESTRICT,
	UNIQUE (cita_generada_id),
	FOREIGN KEY(cita_generada_id) REFERENCES cita (id) ON DELETE RESTRICT
);

CREATE INDEX ix_oferta_cita_expiracion ON oferta_cita (fecha_expiracion, id) WHERE estado = 'PENDIENTE';

CREATE INDEX ix_oferta_cita_solicitud ON oferta_cita (lista_espera_id, fecha_generacion, id);

CREATE UNIQUE INDEX uq_oferta_cita_solicitud_pendiente ON oferta_cita (lista_espera_id) WHERE estado = 'PENDIENTE';

CREATE UNIQUE INDEX uq_oferta_cita_vacante_pendiente ON oferta_cita (vacante_cita_id) WHERE estado = 'PENDIENTE';

-- Expose only through FastAPI, never through anonymous Supabase Data API.
DO $$
DECLARE t text; r text; seq text;
BEGIN
 FOREACH t IN ARRAY ARRAY['lista_espera','vacante_cita','oferta_cita'] LOOP
  EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC',t);
  seq := pg_get_serial_sequence('public.'||t,'id');
  EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM PUBLIC',seq);
  FOREACH r IN ARRAY ARRAY['anon','authenticated'] LOOP
   IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=r) THEN
    EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %I',t,r);
    EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM %I',seq,r);
   END IF;
  END LOOP;
 END LOOP;
END $$;

INSERT INTO funcion(modulo_id,nombre,descripcion,estado)
SELECT id,'Gestionar lista de espera','Solicitudes, ofertas y reasignaciones de citas',true
FROM modulo WHERE nombre='Agenda y Citas';

INSERT INTO rol_funcion(rol_id,funcion_id,accion_id)
SELECT r.id,f.id,a.id FROM rol r CROSS JOIN accion a CROSS JOIN funcion f
JOIN modulo m ON m.id=f.modulo_id
WHERE m.nombre='Agenda y Citas' AND f.nombre='Gestionar lista de espera'
AND lower(r.nombre) IN ('administrador','admin','recepcionista') AND r.estado
AND a.nombre='AMBAS' AND a.estado;

DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM accion WHERE nombre='AMBAS' AND estado) THEN
  RAISE EXCEPTION 'Lista de espera requiere la accion AMBAS';
 END IF;
END $$;
