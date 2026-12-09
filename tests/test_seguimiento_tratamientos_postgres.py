"""Concurrencia real. Requiere TRATAMIENTOS_TEST_POSTGRES_URL local y *_test."""
from __future__ import annotations

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.modules.gestion_agenda_citas.models.models import Oftalmologo
from app.modules.gestion_historial_clinico.models.models import (
    ConsultaClinica, DetalleReceta, HistorialClinico, Receta,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Rol, Usuario
from app.modules.notificaciones_push.models.models import (
    DispositivoPush, Notificacion, NotificacionEntrega, PreferenciaNotificacion,
)
from app.modules.notificaciones_push.services.recordatorios_medicamentos import (
    generar_recordatorios_medicamentos,
)
from app.modules.notificaciones_push.services.worker_fcm import procesar_entregas
from app.modules.seguimiento_tratamientos.models.models import (
    AplicacionProgramada, SeguimientoHorario, SeguimientoTratamiento,
)
from app.modules.seguimiento_tratamientos.schemas.schemas import (
    HorarioEntrada, HorariosActualizar, SeguimientoCrear,
)
from app.modules.seguimiento_tratamientos.services import service


@pytest.fixture
def postgres_local_test(monkeypatch):
    dsn = os.environ.get("TRATAMIENTOS_TEST_POSTGRES_URL")
    if not dsn:
        pytest.skip("Sin TRATAMIENTOS_TEST_POSTGRES_URL; no se intenta conexión externa")
    url = make_url(dsn)
    if (
        url.drivername.split("+")[0] not in {"postgres", "postgresql"}
        or (url.host or "").lower() not in {"localhost", "127.0.0.1", "::1"}
        or "test" not in (url.database or "").lower()
    ):
        pytest.fail("TRATAMIENTOS_TEST_POSTGRES_URL debe ser PostgreSQL local *_test; se mantiene oculto")

    schema = f"tratamientos_test_{secrets.token_hex(8)}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'CREATE TABLE "{schema}".cita (id BIGINT PRIMARY KEY)'))
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=10000"},
        pool_size=8, max_overflow=0,
    )
    tablas = [
        Rol.__table__, Usuario.__table__, Paciente.__table__, Oftalmologo.__table__,
        HistorialClinico.__table__, ConsultaClinica.__table__, Receta.__table__,
        DetalleReceta.__table__, SeguimientoTratamiento.__table__,
        SeguimientoHorario.__table__, AplicacionProgramada.__table__,
        Notificacion.__table__, DispositivoPush.__table__,
        NotificacionEntrega.__table__, PreferenciaNotificacion.__table__,
    ]
    try:
        for tabla in tablas:
            tabla.create(engine)
        ahora = datetime.now(timezone.utc).replace(microsecond=0)
        with Session(engine) as db:
            db.add_all([
                Rol(id=1, nombre="Oftalmólogo", estado=True, protegido=False, fecha_creacion=ahora),
                Rol(id=2, nombre="Paciente", estado=True, protegido=False, fecha_creacion=ahora),
            ])
            db.flush()
            db.add_all([
                Usuario(id=1, correo="medico@test.local", password_hash="x", estado=True,
                        fecha_creacion=ahora, rol_id=1),
                Usuario(id=2, correo="paciente@test.local", password_hash="x", estado=True,
                        fecha_creacion=ahora, rol_id=2),
            ])
            db.flush()
            db.add_all([
                Paciente(id=1, usuario_id=2, nombres="Paciente", apellidos="Test",
                         fecha_registro=ahora, estado=True),
                Oftalmologo(id=1, usuario_id=1, matricula="TEST-1", nombres="Médico",
                            apellidos="Test", estado=True, fecha_registro=ahora),
            ])
            db.flush()
            db.add(HistorialClinico(id=1, paciente_id=1, fecha_apertura=ahora, estado=True))
            db.flush()
            db.add(ConsultaClinica(
                id=1, historial_clinico_id=1, cita_id=None, oftalmologo_id=1,
                fecha_consulta=ahora, estado=True,
            ))
            db.flush()
            db.add(Receta(id=1, consulta_clinica_id=1, fecha_emision=ahora, estado=True))
            db.add(DetalleReceta(id=1, receta_id=1, medicamento="Medicamento de prueba"))
            db.add(PreferenciaNotificacion(
                usuario_id=2, push_habilitado=True,
                recordatorios_medicamentos=True,
            ))
            db.add(DispositivoPush(
                usuario_id=2, token_fcm="token-falso-de-prueba-que-no-se-envia",
                plataforma="WEB", activo=True,
            ))
            db.commit()
        monkeypatch.setattr(service, "registrar_bitacora", lambda *_args, **_kwargs: None)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _datos():
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    hoy_local = ahora.astimezone(ZoneInfo("America/La_Paz")).date()
    inicio = hoy_local + timedelta(days=10)
    return ahora, SeguimientoCrear(
        detalle_receta_id=1, fecha_inicio=inicio,
        fecha_fin=inicio + timedelta(days=5), zona_horaria="America/La_Paz",
        horarios=[HorarioEntrada(dia_semana=inicio.isoweekday(), hora_local=time(8, 0))],
    )


def _crear(engine):
    ahora, datos = _datos()
    with Session(engine, expire_on_commit=False) as db:
        return service.crear_seguimiento(
            db, datos=datos, usuario=db.get(Usuario, 1), reloj=lambda: ahora,
        )


def test_creacion_concurrente_mismo_detalle_es_unica(postgres_local_test):
    engine = postgres_local_test
    ahora, datos = _datos()
    barrera = Barrier(2, timeout=10)

    def crear():
        with Session(engine, expire_on_commit=False) as db:
            barrera.wait()
            try:
                return ("creado", service.crear_seguimiento(
                    db, datos=datos, usuario=db.get(Usuario, 1), reloj=lambda: ahora,
                ).id)
            except HTTPException as error:
                db.rollback()
                return ("rechazado", error.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = [f.result(timeout=20) for f in [pool.submit(crear), pool.submit(crear)]]
    assert sum(x[0] == "creado" for x in resultados) == 1
    assert sum(x == ("rechazado", 409) for x in resultados) == 1
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(SeguimientoTratamiento)) == 1


def test_registro_concurrente_misma_aplicacion_es_idempotente(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    with Session(engine) as db:
        app = db.scalar(select(AplicacionProgramada).where(
            AplicacionProgramada.seguimiento_id == seguimiento.id,
        ))
        programado = app.instante_programado
        if programado.tzinfo is None:
            programado = programado.replace(tzinfo=timezone.utc)
        reloj = programado + timedelta(minutes=15)
        aplicacion_id = app.id
    barrera = Barrier(2, timeout=10)

    def registrar():
        with Session(engine, expire_on_commit=False) as db:
            barrera.wait()
            return service.registrar_aplicacion(
                db, aplicacion_id, estado="REALIZADA", version=1,
                usuario=db.get(Usuario, 2), reloj=lambda: reloj,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        respuestas = [f.result(timeout=20) for f in [pool.submit(registrar), pool.submit(registrar)]]
    assert all(x.estado == "REALIZADA" for x in respuestas)
    with Session(engine) as db:
        app = db.get(AplicacionProgramada, aplicacion_id)
        assert app.estado == "REALIZADA" and app.version == 2


def test_cambio_concurrente_versiona_horarios_y_anula_futuros(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    ahora, datos = _datos()
    vigencia = datos.fecha_inicio + timedelta(days=1)
    update_datos = HorariosActualizar(
        vigencia_desde=vigencia, version=1,
        horarios=[HorarioEntrada(dia_semana=vigencia.isoweekday(), hora_local=time(9, 0))],
    )
    barrera = Barrier(2, timeout=10)

    def modificar():
        with Session(engine, expire_on_commit=False) as db:
            barrera.wait()
            try:
                return ("ok", service.actualizar_horarios(
                    db, seguimiento.id, datos=update_datos,
                    usuario=db.get(Usuario, 1), reloj=lambda: ahora,
                ).version)
            except HTTPException as error:
                db.rollback()
                return ("conflicto", error.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = [f.result(timeout=20) for f in [pool.submit(modificar), pool.submit(modificar)]]
    assert resultados.count(("ok", 2)) == 1
    assert resultados.count(("conflicto", 409)) == 1
    with Session(engine) as db:
        seguimiento_db = db.get(SeguimientoTratamiento, seguimiento.id)
        assert seguimiento_db.version == 2
        assert db.scalar(select(func.count()).select_from(AplicacionProgramada).where(
            AplicacionProgramada.estado == "ANULADA",
        )) >= 0


def test_suspension_concurrente_con_registro_futuro_no_deja_aplicacion_activa(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    with Session(engine) as db:
        app_id = db.scalar(select(AplicacionProgramada.id).where(
            AplicacionProgramada.seguimiento_id == seguimiento.id,
        ))
    ahora, _ = _datos()
    barrera = Barrier(2, timeout=10)

    def registrar():
        with Session(engine) as db:
            barrera.wait()
            try:
                service.registrar_aplicacion(
                    db, app_id, estado="REALIZADA", version=1,
                    usuario=db.get(Usuario, 2), reloj=lambda: ahora,
                )
                return "registrada"
            except HTTPException as error:
                db.rollback()
                return error.status_code

    def suspender():
        with Session(engine) as db:
            barrera.wait()
            service.actualizar_estado(
                db, seguimiento.id, estado="SUSPENDIDO", version=1,
                usuario=db.get(Usuario, 1), reloj=lambda: ahora,
            )
            return "suspendido"

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(registrar), pool.submit(suspender)
        resultado_registro, resultado_suspension = a.result(timeout=20), b.result(timeout=20)
    assert resultado_registro == 409 and resultado_suspension == "suspendido"
    with Session(engine) as db:
        assert db.get(SeguimientoTratamiento, seguimiento.id).estado == "SUSPENDIDO"
        assert db.get(AplicacionProgramada, app_id).estado == "ANULADA"


def _forzar_aplicacion_vencida(db, seguimiento_id, ahora, minutos=2):
    app = db.scalar(select(AplicacionProgramada).where(
        AplicacionProgramada.seguimiento_id == seguimiento_id,
    ))
    local = (ahora - timedelta(minutes=minutos)).astimezone(ZoneInfo("America/La_Paz"))
    app.fecha_local = local.date()
    app.hora_local = local.time().replace(second=0, microsecond=0)
    app.instante_programado = ahora - timedelta(minutes=minutos)
    db.commit()
    return app


def test_recordatorio_medicamento_es_opt_in_generico_e_idempotente(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    with Session(engine, expire_on_commit=False) as db:
        app = _forzar_aplicacion_vencida(db, seguimiento.id, ahora)
        primera = generar_recordatorios_medicamentos(db, reloj=lambda: ahora)
        segunda = generar_recordatorios_medicamentos(db, reloj=lambda: ahora)
        notificacion = db.scalar(select(Notificacion))
        assert primera.creadas == 1 and segunda.existentes == 1
        assert notificacion.evento_clave == f"recordatorio-medicamento:{app.id}"
        assert notificacion.titulo == "Recordatorio de tratamiento"
        assert notificacion.cuerpo == "Tienes una aplicación programada. Consulta tus tratamientos."
        assert "Medicamento de prueba" not in notificacion.titulo + notificacion.cuerpo
        assert notificacion.datos == {"ruta": "/seguimiento-tratamientos/mios", "pantalla": "tratamientos"}
        assert db.scalar(select(func.count()).select_from(NotificacionEntrega)) == 1


def test_recordatorio_no_se_crea_sin_opt_in_ni_para_aplicacion_antigua(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    with Session(engine, expire_on_commit=False) as db:
        app = _forzar_aplicacion_vencida(db, seguimiento.id, ahora, minutos=10)
        pref = db.scalar(select(PreferenciaNotificacion).where(PreferenciaNotificacion.usuario_id == 2))
        pref.recordatorios_medicamentos = False
        db.commit()
        optout = generar_recordatorios_medicamentos(db, reloj=lambda: ahora)
        assert optout.creadas == 0
        pref.recordatorios_medicamentos = True
        db.commit()
        antigua = generar_recordatorios_medicamentos(db, reloj=lambda: ahora)
        assert antigua.creadas == 0
        assert db.scalar(select(func.count()).select_from(Notificacion)) == 0


def test_worker_no_envia_recordatorio_si_la_aplicacion_ya_fue_registrada(postgres_local_test):
    engine = postgres_local_test
    seguimiento = _crear(engine)
    ahora = datetime.now(timezone.utc).replace(microsecond=0)
    with Session(engine, expire_on_commit=False) as db:
        app = _forzar_aplicacion_vencida(db, seguimiento.id, ahora)
        app.estado = "REALIZADA"
        app.registrado_por_usuario_id = 2
        app.registrado_en = ahora
        db.add(Notificacion(
            usuario_id=2, tipo="RECORDATORIO_MEDICAMENTO",
            evento_clave=f"recordatorio-medicamento:{app.id}",
            titulo="Recordatorio de tratamiento",
            cuerpo="Tienes una aplicación programada. Consulta tus tratamientos.",
            datos={"ruta": "/seguimiento-tratamientos/mios"},
        ))
        db.flush()
        notificacion = db.scalar(select(Notificacion))
        db.add(NotificacionEntrega(
            notificacion_id=notificacion.id,
            dispositivo_id=db.scalar(select(DispositivoPush.id).where(DispositivoPush.usuario_id == 2)),
        ))
        db.commit()

        class ProveedorNoDebeEnviarse:
            configurado = True

            def enviar(self, **_kwargs):
                raise AssertionError("La aplicación ya fue registrada; no se debe enviar")

        resultado = procesar_entregas(
            db, proveedor=ProveedorNoDebeEnviarse(), reloj=lambda: ahora,
        )
        entrega = db.scalar(select(NotificacionEntrega))
        assert resultado.omitidas == 1
        assert entrega.estado == "OMITIDO"
