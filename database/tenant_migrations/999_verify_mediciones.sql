BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE tabla text; objeto text; rol_db text; columna record;
BEGIN
    FOREACH tabla IN ARRAY ARRAY['medicion_oftalmologica','medicion_operacion','medicion_operacion_registro'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                       WHERE n.nspname='public' AND c.relname=tabla AND c.relkind='r' AND c.relrowsecurity) THEN
            RAISE EXCEPTION 'Tabla de mediciones ausente o sin RLS: %', tabla;
        END IF;
        FOREACH rol_db IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=rol_db) THEN
                IF has_table_privilege(rol_db, 'public.' || tabla, 'SELECT,INSERT,UPDATE,DELETE') THEN
                    RAISE EXCEPTION 'Permiso directo no autorizado en % para %', tabla, rol_db;
                END IF;
            END IF;
        END LOOP;
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public'
                   AND table_name='examen_oftalmologico' AND column_name='tipo_registro'
                   AND is_nullable='NO' AND column_default LIKE '%GENERAL%')
       OR NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public'
                   AND table_name='medicion_oftalmologica' AND column_name='valor_numerico'
                   AND data_type='numeric' AND numeric_scale=5) THEN
        RAISE EXCEPTION 'Columnas principales de mediciones no verificadas';
    END IF;
    FOR columna IN SELECT * FROM (VALUES
        ('medicion_oftalmologica','id','bigint'),
        ('medicion_oftalmologica','examen_id','bigint'),
        ('medicion_oftalmologica','registrado_por','bigint'),
        ('medicion_oftalmologica','autorizado_por','bigint'),
        ('medicion_oftalmologica','corrige_a_id','bigint'),
        ('medicion_oftalmologica','tipo_examen','character varying'),
        ('medicion_oftalmologica','tipo_medicion','character varying'),
        ('medicion_oftalmologica','ojo','character varying'),
        ('medicion_oftalmologica','unidad','character varying'),
        ('medicion_oftalmologica','formato','character varying'),
        ('medicion_oftalmologica','metodo','character varying'),
        ('medicion_oftalmologica','condicion_medicion','character varying'),
        ('medicion_oftalmologica','convencion_cilindro','character varying'),
        ('medicion_oftalmologica','estado','character varying'),
        ('medicion_oftalmologica','valor_numerico','numeric'),
        ('medicion_oftalmologica','distancia_cm','numeric'),
        ('medicion_oftalmologica','esfera','numeric'),
        ('medicion_oftalmologica','cilindro','numeric'),
        ('medicion_oftalmologica','valor_original','jsonb'),
        ('medicion_oftalmologica','eje','smallint'),
        ('medicion_oftalmologica','fecha_medicion','timestamp with time zone'),
        ('medicion_oftalmologica','fecha_autorizacion','timestamp with time zone'),
        ('medicion_oftalmologica','fecha_creacion','timestamp with time zone'),
        ('medicion_oftalmologica','fecha_actualizacion','timestamp with time zone'),
        ('medicion_oftalmologica','observaciones_profesionales','text'),
        ('medicion_oftalmologica','observaciones_paciente','text'),
        ('medicion_oftalmologica','motivo_correccion','text'),
        ('medicion_oftalmologica','visible_paciente','boolean'),
        ('medicion_oftalmologica','serie_version_id','uuid'),
        ('medicion_oftalmologica','numero_version','integer'),
        ('medicion_oftalmologica','revision','integer'),
        ('medicion_oftalmologica','version_anterior','integer'),
        ('medicion_operacion','id','uuid'),
        ('medicion_operacion','usuario_id','bigint'),
        ('medicion_operacion','consulta_id','bigint'),
        ('medicion_operacion','tipo','character varying'),
        ('medicion_operacion','clave','character varying'),
        ('medicion_operacion','solicitud_hash','character varying'),
        ('medicion_operacion','fecha_creacion','timestamp with time zone'),
        ('medicion_operacion_registro','operacion_id','uuid'),
        ('medicion_operacion_registro','medicion_id','bigint')
    ) esperado(tabla, campo, tipo) LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns c
            WHERE c.table_schema='public' AND c.table_name=columna.tabla
              AND c.column_name=columna.campo AND c.data_type=columna.tipo) THEN
            RAISE EXCEPTION 'Columna de mediciones ausente o incorrecta: %.%', columna.tabla, columna.campo;
        END IF;
    END LOOP;
    FOREACH objeto IN ARRAY ARRAY['fk_medicion_examen_estructurado','fk_medicion_correccion',
        'uq_medicion_version','uq_medicion_sucesor','ck_medicion_version','ck_medicion_visibilidad',
        'ck_medicion_estado','ck_medicion_finitos','ck_medicion_datos','ck_medicion_refraccion',
        'uq_medicion_operacion_clave','ck_examen_tipo_registro'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace
            WHERE n.nspname='public' AND c.conname=objeto AND c.convalidated
            AND c.conrelid IN ('public.medicion_oftalmologica'::regclass,'public.medicion_operacion'::regclass,
                               'public.examen_oftalmologico'::regclass)) THEN
            RAISE EXCEPTION 'Restricción de mediciones ausente: %', objeto;
        END IF;
    END LOOP;
    FOREACH objeto IN ARRAY ARRAY['uq_examen_mediciones_consulta','uq_medicion_serie_vigente',
                                  'uq_medicion_contexto_vigente','ix_medicion_publicada','ix_medicion_historial'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_index i ON i.indexrelid=c.oid
            WHERE n.nspname='public' AND c.relname=objeto AND i.indisvalid
              AND (objeto NOT LIKE 'uq_%' OR (i.indisunique AND i.indpred IS NOT NULL))) THEN
            RAISE EXCEPTION 'Índice de mediciones ausente o incorrecto: %', objeto;
        END IF;
    END LOOP;
    FOREACH objeto IN ARRAY ARRAY['Gestionar mediciones oftalmológicas','Consultar evolución oftalmológica'] LOOP
        IF (SELECT count(*) FROM public.funcion WHERE public.funcion.nombre=objeto) <> 1 THEN
            RAISE EXCEPTION 'Función de mediciones ausente o ambigua: %', objeto;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.funcion f JOIN public.funcion clinica ON clinica.modulo_id=f.modulo_id
                       WHERE f.nombre=objeto AND f.estado AND clinica.nombre='Consultar historial clínico'
                       AND clinica.estado) THEN
            RAISE EXCEPTION 'Función clínica mal configurada: %', objeto;
        END IF;
    END LOOP;
END $$;
COMMIT;
