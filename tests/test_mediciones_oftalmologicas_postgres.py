"""Dos bases PostgreSQL desechables con el esquema clínico de prueba y v10 real."""
import os
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.administracion_saas.tenant_migrator import TenantTarget, build_plan, execute_plan, load_bundle
from app.modules.gestion_historial_clinico.models import models
from app.modules.gestion_historial_clinico.models.mediciones import MedicionOftalmologica, MedicionOperacion
from app.modules.gestion_historial_clinico.schemas.mediciones import Correccion, Lote, Visibilidad
from app.modules.gestion_historial_clinico.services import mediciones as servicio
from app.modules.gestion_usuarios_seguridad.models.models import Funcion, Modulo, RolFuncion, Usuario
from scripts.saas.migrate_active_tenants import PsycopgTenantDatabase
from tests.lista_espera_support import crear_esquema, sembrar
from tests.test_cu31_tenant_migrator import FakeControlPlane
from tests.test_lista_espera_postgres import correr
from tests.test_mediciones_oftalmologicas import PIO, SNELLEN, lote

ROOT = Path(__file__).resolve().parents[1] / "database/tenant_migrations"
V10 = "v10-sprint5-lista-espera"
BASES = ("si2_sprint5_mediciones_a_test", "si2_sprint5_mediciones_b_test")


@pytest.fixture(scope="module")
def bases_mediciones():
    dsn = os.getenv("LISTA_ESPERA_TEST_DATABASE_URL")
    if os.getenv("LISTA_ESPERA_TEST_ALLOW") != "1" or not dsn:
        pytest.skip("PostgreSQL temporal no habilitado")
    url = make_url(dsn)
    if url.host != "127.0.0.1" or url.database != "si2_sprint5_test" or url.port != 55439 or url.query:
        pytest.fail("Los ensayos requieren el clúster desechable en 127.0.0.1:55439")
    opciones = url.translate_connect_args(username="user", database="dbname")

    def abrir(database, *, autocommit=False):
        return psycopg.connect(**{**opciones, "dbname": database}, autocommit=autocommit,
                               options="-c lock_timeout=8000 -c statement_timeout=15000")

    bundle = load_bundle(ROOT)

    class Factory:
        def open(self, target):
            assert target.database_name in BASES
            return PsycopgTenantDatabase(abrir(target.database_name, autocommit=True),
                                         target.database_name, bundle.runner_version)

    engines = {}
    creadas = []
    with abrir(url.database, autocommit=True) as admin:
        assert admin.execute("SELECT current_database()").fetchone()[0] == url.database
        try:
            for tenant, nombre in enumerate(BASES, start=1):
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(nombre)))
                creadas.append(nombre)
                engine = create_engine("postgresql+psycopg://", creator=lambda name=nombre: abrir(name))
                engines[tenant] = engine
                crear_esquema(engine, espera=False, push=False)
                with engine.begin() as conn:
                    for modelo in (models.HistorialClinico, models.AntecedenteClinico,
                                  models.ConsultaClinica, models.ExamenOftalmologico,
                                  models.ResultadoExamen, models.Diagnostico, models.Tratamiento,
                                  models.Indicacion, models.Receta, models.DetalleReceta):
                        modelo.__table__.create(conn)
                    from app.modules.gestion_historial_clinico.models.controles import ControlMedico
                    ControlMedico.__table__.create(conn)
                    conn.exec_driver_sql("ALTER TABLE examen_oftalmologico DROP COLUMN tipo_registro")
                    conn.exec_driver_sql("CREATE TABLE servicios_oftalmologicos (id bigint primary key)")
                with Session(engine) as db:
                    sembrar(db)
                    modulo = Modulo(id=2, nombre="Pacientes e Historial Clínico", estado=True)
                    db.add(modulo)
                    db.flush()
                    lectura = Funcion(modulo_id=modulo.id, nombre="Consultar historial clínico", estado=True)
                    cu18 = Funcion(modulo_id=modulo.id, nombre="Registrar resultados de exámenes oftalmológicos", estado=True)
                    db.add_all([lectura, cu18])
                    db.flush()
                    db.add_all([RolFuncion(rol_id=2, funcion_id=lectura.id, accion_id=1),
                                RolFuncion(rol_id=2, funcion_id=cu18.id, accion_id=2)])
                    db.commit()
                target = TenantTarget(tenant, f"TEST-{tenant}", nombre, V10)
                factory = Factory()
                adapter = factory.open(target)
                try:
                    adapter.bootstrap_ledger(bundle.bootstrap_sql)
                    # Emula el baseline histórico previo a push, sin conectar a ningún tenant real.
                    with adapter._connection.cursor() as cursor:
                        for artifact in bundle.migrations[:6]:
                            adapter._record(cursor, artifact, 0)
                        for artifact in bundle.external_migrations:
                            cursor.execute("""INSERT INTO app_migrations.schema_migration
                                 (version,nombre,checksum_sha256,duracion_ms,runner_version)
                                 VALUES (%s,%s,%s,0,%s)""",
                                 (artifact.version, artifact.name, artifact.checksum, bundle.runner_version))
                    for artifact in bundle.migrations[6:10]:
                        adapter.apply_transactional(artifact, bundle.runner_version)
                    assert adapter.ledger_state().as_dict()["20261208000000"] == (
                        "8f5a521b1544a9ddccf2990228ec2753ecc2c38d9b282a2b101f02b409531376"
                    )
                finally:
                    adapter.close()
                plan = build_plan((target,), bundle, factory)
                control = FakeControlPlane()
                resultado = execute_plan(plan, plan.plan_hash, bundle, factory, control)[0]
                assert resultado.applied == ("20261209000000",)
                assert control.updates == [(nombre, bundle.schema_version)]
                with Session(engine) as db:
                    ahora = datetime.now(timezone.utc)
                    db.add_all(models.HistorialClinico(id=i, paciente_id=p, fecha_apertura=ahora, estado=True)
                               for i,p in ((1,101),(2,102)))
                    db.flush()
                    db.add_all(models.ConsultaClinica(id=i, historial_clinico_id=h, oftalmologo_id=o,
                                  fecha_consulta=ahora, estado=True)
                               for i,h,o in ((1,1,1),(2,1,1),(3,1,2),(4,2,2),(5,1,1)))
                    db.flush()
                    db.add(models.ExamenOftalmologico(consulta_clinica_id=1, nombre_examen="Examen histórico",
                                                     fecha_solicitud=ahora, estado=True))
                    db.commit()
            yield engines
        finally:
            for engine in engines.values():
                engine.dispose()
            for nombre in reversed(creadas):
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(nombre)))


@pytest.fixture
def bases_limpias(bases_mediciones):
    for engine in bases_mediciones.values():
        with engine.begin() as conn:
            conn.exec_driver_sql("TRUNCATE medicion_operacion_registro, medicion_operacion, medicion_oftalmologica RESTART IDENTITY")
            conn.exec_driver_sql("DELETE FROM examen_oftalmologico WHERE tipo_registro='MEDICIONES_ESTRUCTURADAS'")
    return bases_mediciones


def registrar(db, clave, *valores, consulta=1):
    respuesta, repetida = servicio.registrar_lote(db, db.get(Usuario, 2), consulta,
                                                Lote.model_validate(lote(*valores)), clave)
    return respuesta.mediciones[0].id, respuesta.examen_id, repetida


def test_misma_clave_y_agrupador_concurrentes(bases_limpias):
    engine = bases_limpias[1]
    a, b = correr(engine, lambda db: registrar(db,"retry",PIO), lambda db: registrar(db,"retry",PIO))
    assert a[0] == b[0] == "ok"
    assert a[1][:2] == b[1][:2]
    assert sorted([a[1][2], b[1][2]]) == [False, True]
    a, b = correr(engine, lambda db: registrar(db,"OD",PIO,consulta=2),
                  lambda db: registrar(db,"OI",SNELLEN,consulta=2))
    assert a[0] == b[0] == "ok" and a[1][1] == b[1][1]


def test_duplicados_nulos_y_rollback_sin_agrupador(bases_limpias):
    engine = bases_limpias[1]
    with Session(engine) as db:
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            registrar(db, "duplicado", PIO, PIO)
        assert error.value.status_code == 409
        assert db.scalar(select(models.ExamenOftalmologico.id).where(
            models.ExamenOftalmologico.tipo_registro != "GENERAL")) is None
        assert db.scalar(select(MedicionOperacion.id)) is None
    a, b = correr(engine, lambda db: registrar(db,"k1",PIO), lambda db: registrar(db,"k2",PIO))
    assert sorted((a[0], b[0])) == ["http", "ok"]
    assert ("http", 409) in (a, b)


def test_correcciones_simultaneas_y_publicacion(bases_limpias):
    engine = bases_limpias[1]
    with Session(engine) as db:
        ident, _, _ = registrar(db, "inicial", PIO)
    nueva = Correccion.model_validate({"revision_esperada": 1, "motivo": "Error de captura",
                                      "nueva_medicion": {**PIO,"valor_numerico":"16","valor_original":{"valor":"16"}}})

    def corregir(db, key):
        resultado, _ = servicio.corregir_medicion(db, db.get(Usuario,2), ident, nueva, key)
        return resultado.mediciones[0].id

    a, b = correr(engine, lambda db: corregir(db,"c1"), lambda db: corregir(db,"c2"))
    assert sorted((a[0], b[0])) == ["http", "ok"]
    assert ("http",409) in (a,b)
    vigente = next(item[1] for item in (a,b) if item[0] == "ok")
    nueva.revision_esperada = 1
    visibilidad = Visibilidad(visible_paciente=True, motivo="Revisado", revision_esperada=1)

    def publicar(db):
        return servicio.cambiar_visibilidad(db, db.get(Usuario,2), vigente, visibilidad).visible_paciente

    def corregir_vigente(db):
        resultado, _ = servicio.corregir_medicion(db, db.get(Usuario,2), vigente, nueva, "c3")
        return resultado.mediciones[0].id

    r = correr(engine, publicar, corregir_vigente)
    assert ("http",409) in r and any(item[0]=="ok" for item in r)
    with Session(engine) as db:
        filas = db.scalars(select(MedicionOftalmologica).order_by(MedicionOftalmologica.numero_version)).all()
        assert [row.numero_version for row in filas] == list(range(1,len(filas)+1))
        assert sum(row.estado == "VIGENTE" for row in filas) == 1
        assert filas[0].valor_original == PIO["valor_original"] and not filas[0].visible_paciente
        if len(filas) == 3:
            assert not filas[-1].visible_paciente


def test_integridad_sql_y_preflight_parcial(bases_limpias):
    engine = bases_limpias[1]
    with Session(engine) as db:
        ident, examen, _ = registrar(db, "inicial", PIO)
        for consulta, params in (
            ("UPDATE medicion_oftalmologica SET visible_paciente=true WHERE id=:id", {"id":ident}),
            ("UPDATE medicion_oftalmologica SET valor_numerico='NaN' WHERE id=:id", {"id":ident}),
            ("DELETE FROM examen_oftalmologico WHERE id=:id", {"id":examen}),
            ("UPDATE examen_oftalmologico SET tipo_registro='GENERAL' WHERE id=:id", {"id":examen}),
            ("UPDATE medicion_oftalmologica SET numero_version=2 WHERE id=:id", {"id":ident}),
        ):
            with pytest.raises(IntegrityError):
                db.execute(text(consulta), params)
            db.rollback()
        db.execute(text("ALTER TABLE medicion_operacion_registro RENAME TO registro_incompleto"))
        preflight = (ROOT/"000_preflight_mediciones.sql").read_text(encoding="utf8")
        bloque = preflight[preflight.index("DO $$"):preflight.rindex("COMMIT;")]
        from sqlalchemy.exc import DBAPIError
        with pytest.raises(DBAPIError, match="Instalación parcial"):
            db.connection().exec_driver_sql(bloque)
        db.rollback()
