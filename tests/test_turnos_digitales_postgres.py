"""Concurrencia real; requiere TURNOS_TEST_POSTGRES_URL a una BD local *_test."""

import hashlib
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core import config
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo
from app.modules.gestion_agenda_citas.services import citas as citas_service
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import (
    Bitacora,
    Rol,
    Usuario,
)
from app.modules.turnos_digitales.services.service import llamar_siguiente
from app.modules.turnos_digitales.models.models import (
    TurnoContador,
    TurnoDigital,
    TurnoEstado,
)
from app.modules.turnos_digitales.services.service import PREFIJO_QR, registrar_llegada
from app.modules.turnos_digitales.repositories import repository as turno_repo


TABLAS_TURNO = [
    Rol.__table__,
    Usuario.__table__,
    Paciente.__table__,
    Oftalmologo.__table__,
    Cita.__table__,
    Bitacora.__table__,
    TurnoContador.__table__,
    TurnoDigital.__table__,
]


@pytest.fixture
def postgres_local_test():
    dsn = os.environ.get("TURNOS_TEST_POSTGRES_URL")
    if not dsn:
        pytest.skip("No se configuró TURNOS_TEST_POSTGRES_URL; no se intenta conexión externa")

    url = make_url(dsn)
    host = (url.host or "").lower()
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    if (
        url.drivername.split("+")[0] not in {"postgres", "postgresql"}
        or host not in local_hosts
        or "test" not in (url.database or "").lower()
    ):
        pytest.fail(
            "TURNOS_TEST_POSTGRES_URL debe apuntar a PostgreSQL local con nombre de BD que contenga 'test'; "
            "el valor se mantiene oculto"
        )

    schema = f"turnos_test_{secrets.token_hex(8)}"
    admin_engine = create_engine(url)
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    test_engine = create_engine(
        url,
        connect_args={
            "options": (
                f"-csearch_path={schema} "
                "-clock_timeout=5000 -cstatement_timeout=10000"
            ),
        },
        pool_size=4,
        max_overflow=0,
    )
    try:
        for table in TABLAS_TURNO:
            table.create(test_engine)
        with Session(test_engine) as db:
            ahora = datetime.now(timezone.utc)
            zona = ZoneInfo(config.APP_TIMEZONE)
            ahora_local = ahora.astimezone(zona)
            inicio_cita = ahora_local + timedelta(minutes=30)
            db.add_all([
                Rol(id=1, nombre="Recepcionista", estado=True, protegido=False,
                    fecha_creacion=ahora),
                Rol(id=2, nombre="Paciente", estado=True, protegido=False,
                    fecha_creacion=ahora),
                Rol(id=3, nombre="Oftalmólogo", estado=True, protegido=False,
                    fecha_creacion=ahora),
            ])
            db.flush()
            db.add_all([
                Usuario(id=1, correo="recepcion@test.local", password_hash="x",
                        estado=True, fecha_creacion=ahora, rol_id=1),
                Usuario(id=2, correo="paciente@test.local", password_hash="x",
                        estado=True, fecha_creacion=ahora, rol_id=2),
                Usuario(id=3, correo="medico@test.local", password_hash="x",
                        estado=True, fecha_creacion=ahora, rol_id=3),
            ])
            db.flush()
            db.add_all([
                Paciente(id=1, usuario_id=2, nombres="Test", apellidos="Paciente",
                         fecha_registro=ahora, estado=True),
                Oftalmologo(id=1, usuario_id=3, matricula="TEST-1", nombres="Test",
                            apellidos="Medico", estado=True, fecha_registro=ahora),
            ])
            db.flush()
            db.add(
                Cita(
                    id=1, paciente_id=1, oftalmologo_id=1,
                    fecha=inicio_cita.date(),
                    hora_inicio=inicio_cita.time().replace(second=0, microsecond=0),
                    hora_fin=(inicio_cita + timedelta(minutes=30)).time().replace(
                        second=0, microsecond=0,
                    ),
                    estado="CONFIRMADA", canal="MOVIL", creado_por_usuario_id=2,
                    fecha_registro=ahora, fecha_actualizacion=ahora,
                )
            )
            token = secrets.token_urlsafe(32)
            fecha_checkin = (inicio_cita - timedelta(minutes=30)).astimezone(timezone.utc)
            db.flush()
            db.add(TurnoDigital(
                cita_id=1,
                oftalmologo_id=1,
                fecha=inicio_cita.date(),
                estado="PENDIENTE_CHECKIN",
                codigo_qr_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
                codigo_qr_expira_at=fecha_checkin + timedelta(minutes=5),
            ))
            db.commit()

        payload = f"{PREFIJO_QR}{token}"
        actor = type("Actor", (), {
            "id": 1,
            "rol": type("RolActor", (), {"nombre": "Recepcionista"})(),
        })()

        yield {
            "engine": test_engine,
            "payload": payload,
            "actor": actor,
            "fecha_checkin": fecha_checkin,
        }
    finally:
        test_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def test_dos_escaneos_concurrentes_asignan_un_solo_numero(postgres_local_test):
    engine = postgres_local_test["engine"]
    payload = postgres_local_test["payload"]
    actor = postgres_local_test["actor"]
    fecha_checkin = postgres_local_test["fecha_checkin"]

    barrera = Barrier(2, timeout=10)

    def escanear():
        with Session(engine) as db:
            barrera.wait()
            return registrar_llegada(db, payload, actor, fecha_checkin)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futuros = [executor.submit(escanear) for _ in range(2)]
        resultados = [futuro.result(timeout=15) for futuro in futuros]

    assert resultados[0]["id"] == resultados[1]["id"]
    assert resultados[0]["numero"] == resultados[1]["numero"] == 1
    assert resultados[0]["llegada_at"] == resultados[1]["llegada_at"]
    with Session(engine) as db:
        turnos_cita = db.scalar(
            select(func.count()).select_from(TurnoDigital).where(TurnoDigital.cita_id == 1)
        )
        turno = db.scalar(select(TurnoDigital).where(TurnoDigital.cita_id == 1))
        contador = db.scalar(select(TurnoContador))
        assert turnos_cita == 1
        assert turno.llegada_at == resultados[0]["llegada_at"]
        assert contador.ultimo_numero == 1


def test_checkin_concurrente_con_cancelacion_no_deja_turnos_inconsistentes(
    postgres_local_test, monkeypatch,
):
    engine = postgres_local_test["engine"]
    payload = postgres_local_test["payload"]
    actor = postgres_local_test["actor"]
    fecha_checkin = postgres_local_test["fecha_checkin"]
    barrera = Barrier(2, timeout=10)
    monkeypatch.setattr(
        citas_service.eventos_cita_notificaciones,
        "registrar_evento_cita_estado",
        lambda *_args, **_kwargs: None,
    )

    def escanear():
        with Session(engine) as db:
            barrera.wait()
            try:
                return ("checkin", registrar_llegada(db, payload, actor, fecha_checkin))
            except HTTPException as error:
                return ("rechazado", error.status_code)

    def cancelar():
        with Session(engine) as db:
            barrera.wait()
            citas_service.cancelar_cita(db, 1, actor)
            return "cancelada"

    with ThreadPoolExecutor(max_workers=2) as executor:
        futuro_checkin = executor.submit(escanear)
        futuro_cancelacion = executor.submit(cancelar)
        resultado_checkin = futuro_checkin.result(timeout=15)
        resultado_cancelacion = futuro_cancelacion.result(timeout=15)

    # Las dos operaciones terminan en un orden válido: cita/turno cerrados;
    # el check-in puede quedar rechazado o asignado antes del cierre.
    if resultado_checkin[0] == "rechazado":
        assert resultado_checkin[1] == 404
    else:
        assert resultado_checkin[0] == "checkin"
        assert resultado_checkin[1]["numero"] == 1
    assert resultado_cancelacion == "cancelada"
    with Session(engine) as db:
        cita = db.get(Cita, 1)
        turno = db.scalar(select(TurnoDigital).where(TurnoDigital.cita_id == 1))
        assert cita.estado == "CANCELADA"
        assert turno.estado == TurnoEstado.CANCELADO.value
        assert turno.codigo_qr_hash is None
        if turno.numero is None:
            assert turno.llegada_at is None
            assert db.scalar(select(TurnoContador)) is None
        else:
            assert turno.numero == 1
            assert turno.llegada_at is not None
            assert turno.codigo_qr_usado_at is not None
            assert db.scalar(select(TurnoContador)).ultimo_numero == 1
        assert turno_repo.listar_turnos_fila(db, turno.fecha, turno.oftalmologo_id) == []


def test_llamadas_concurrentes_toman_turnos_en_orden(postgres_local_test):
    engine = postgres_local_test["engine"]
    actor = postgres_local_test["actor"]
    zona = ZoneInfo(config.APP_TIMEZONE)
    ahora_utc = datetime.now(timezone.utc)
    with Session(engine) as db:
        fecha = db.get(Cita, 1).fecha
    hora_checkin_2 = datetime.combine(fecha, datetime.min.time(), tzinfo=zona).replace(
        hour=10,
        minute=30,
    )
    inicio_cita_2 = hora_checkin_2 + timedelta(minutes=30)
    token_2 = secrets.token_urlsafe(32)
    with Session(engine) as db:
        db.add(Cita(
            id=2,
            paciente_id=1,
            oftalmologo_id=1,
            fecha=fecha,
            hora_inicio=inicio_cita_2.time(),
            hora_fin=(inicio_cita_2 + timedelta(minutes=30)).time(),
            estado="CONFIRMADA",
            canal="MOVIL",
            creado_por_usuario_id=2,
            fecha_registro=ahora_utc,
            fecha_actualizacion=ahora_utc,
        ))
        db.add(TurnoDigital(
            cita_id=2,
            oftalmologo_id=1,
            fecha=fecha,
            estado=TurnoEstado.PENDIENTE_CHECKIN.value,
            codigo_qr_hash=hashlib.sha256(token_2.encode("utf-8")).hexdigest(),
            codigo_qr_expira_at=hora_checkin_2.astimezone(timezone.utc) + timedelta(minutes=5),
        ))
        db.commit()

    # El primer ticket ya está listo en la ventana que conserva el fixture.
    with Session(engine) as db:
        cita_1 = db.get(Cita, 1)
        payload_1 = postgres_local_test["payload"]
        llegada_1 = postgres_local_test["fecha_checkin"]
        fecha_turnos = cita_1.fecha
    with Session(engine) as db:
        llegada_1_resultado = registrar_llegada(
            db, payload_1, actor, llegada_1,
        )
    with Session(engine) as db:
        llegada_2_resultado = registrar_llegada(
            db,
            f"{PREFIJO_QR}{token_2}",
            actor,
            hora_checkin_2.astimezone(timezone.utc),
        )
    assert llegada_1_resultado["numero"] == 1
    assert llegada_2_resultado["numero"] == 2

    barrera = Barrier(2, timeout=10)

    def llamar():
        with Session(engine) as db:
            barrera.wait()
            return llamar_siguiente(db, fecha_turnos, 1, actor)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futuros = [executor.submit(llamar) for _ in range(2)]
        respuestas = [futuro.result(timeout=15)["turno"] for futuro in futuros]

    assert {respuesta["numero"] for respuesta in respuestas} == {1, 2}
    assert all(respuesta["estado"] == TurnoEstado.LLAMADO.value for respuesta in respuestas)
    with Session(engine) as db:
        turnos = db.scalars(
            select(TurnoDigital).order_by(TurnoDigital.numero)
        ).all()
        assert [turno.numero for turno in turnos] == [1, 2]
        assert [turno.estado for turno in turnos] == [
            TurnoEstado.LLAMADO.value,
            TurnoEstado.LLAMADO.value,
        ]
        assert all(turno.llamado_at is not None for turno in turnos)
        assert turnos[0].llamado_at <= turnos[1].llamado_at
