BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE tabla text; marcadores integer;
BEGIN
    FOREACH tabla IN ARRAY ARRAY['paciente','historial_clinico','consulta_clinica','examen_oftalmologico',
                                  'resultado_examen','oftalmologo','usuario','bitacora','rol_funcion'] LOOP
        IF to_regclass('public.' || tabla) IS NULL THEN
            RAISE EXCEPTION 'Mediciones requiere public.%', tabla;
        END IF;
    END LOOP;
    SELECT count(*) INTO marcadores
      FROM (VALUES ('medicion_oftalmologica'), ('medicion_operacion'), ('medicion_operacion_registro')) t(nombre)
      WHERE to_regclass('public.' || t.nombre) IS NOT NULL;
    IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='public'
               AND table_name='examen_oftalmologico' AND column_name='tipo_registro') THEN
        marcadores := marcadores + 1;
    END IF;
    IF marcadores NOT IN (0,4) THEN
        RAISE EXCEPTION 'Instalación parcial de mediciones';
    END IF;
    IF (SELECT count(*) FROM public.funcion f JOIN public.modulo m ON m.id=f.modulo_id
        WHERE f.nombre='Consultar historial clínico' AND f.estado AND m.estado) <> 1 THEN
        RAISE EXCEPTION 'No se pudo resolver de forma única el módulo clínico';
    END IF;
END $$;
COMMIT;
