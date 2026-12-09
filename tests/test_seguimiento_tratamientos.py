"""Pruebas funcionales del dominio de seguimiento y cálculo de adherencia."""
from datetime import date, datetime, time, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.database.base import Base
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo
from app.modules.gestion_historial_clinico.models.models import (
    ConsultaClinica, DetalleReceta, HistorialClinico, Receta,
)
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import Bitacora, Rol, Usuario
from app.modules.notificaciones_push.models.models import PreferenciaNotificacion
from app.modules.notificaciones_push.services.preferencias import push_permitido
from app.modules.notificaciones_push.services.preferencias import _respuesta as preferencias_respuesta
from app.modules.seguimiento_tratamientos.models.models import (
    AplicacionProgramada, SeguimientoHorario, SeguimientoTratamiento,
)
from app.modules.seguimiento_tratamientos.schemas.schemas import (
    AplicacionActualizar, HorarioEntrada, HorariosActualizar, SeguimientoCrear,
)
from app.modules.seguimiento_tratamientos.services import service


@pytest.fixture
def db_test(monkeypatch):
    eventos = []
    monkeypatch.setattr(service, "registrar_bitacora", lambda *args, **kwargs: eventos.append(kwargs))
    engine = create_engine("sqlite:///:memory:")
    tablas = [
        Rol.__table__, Usuario.__table__, Paciente.__table__, Oftalmologo.__table__,
        Cita.__table__, HistorialClinico.__table__, ConsultaClinica.__table__,
        Receta.__table__, DetalleReceta.__table__,
        SeguimientoTratamiento.__table__, SeguimientoHorario.__table__,
        AplicacionProgramada.__table__,
    ]
    Base.metadata.create_all(engine, tables=tablas)
    db = Session(engine, expire_on_commit=False)
    ahora = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    db.add(Rol(id=1, nombre="Oftalmólogo", estado=True, protegido=False, fecha_creacion=ahora))
    db.add(Rol(id=2, nombre="Paciente", estado=True, protegido=False, fecha_creacion=ahora))
    db.flush()
    db.add_all([
        Usuario(id=1, correo="medico@example.test", password_hash="x", estado=True,
                fecha_creacion=ahora, rol_id=1),
        Usuario(id=2, correo="paciente@example.test", password_hash="x", estado=True,
                fecha_creacion=ahora, rol_id=2),
        Usuario(id=3, correo="otro@example.test", password_hash="x", estado=True,
                fecha_creacion=ahora, rol_id=2),
    ])
    db.flush()
    db.add_all([
        Paciente(id=1, usuario_id=2, nombres="Paciente", apellidos="Prueba",
                 fecha_registro=ahora, estado=True),
        Paciente(id=2, usuario_id=3, nombres="Otra", apellidos="Persona",
                 fecha_registro=ahora, estado=True),
        Oftalmologo(id=1, usuario_id=1, matricula="TEST-1", nombres="Médico",
                    apellidos="Prueba", estado=True, fecha_registro=ahora),
    ])
    db.flush()
    db.add(HistorialClinico(id=1, paciente_id=1, fecha_apertura=ahora, estado=True))
    db.add(ConsultaClinica(
        id=1, historial_clinico_id=1, cita_id=None, oftalmologo_id=1,
        fecha_consulta=ahora, estado=True,
    ))
    db.flush()
    db.add(Receta(id=1, consulta_clinica_id=1, fecha_emision=ahora,
                  observaciones="", estado=True))
    db.add(DetalleReceta(
        id=1, receta_id=1, medicamento="Timolol", presentacion="Gotas",
        dosis="1 gota", frecuencia="texto libre", duracion="texto libre",
        indicaciones="Según indicación profesional",
    ))
    db.commit()
    try:
        yield db, ahora, eventos
    finally:
        db.close()
        engine.dispose()


def _crear(db, ahora, *, fin=date(2026, 12, 11)):
    datos = SeguimientoCrear(
        detalle_receta_id=1, fecha_inicio=date(2026, 12, 10), fecha_fin=fin,
        zona_horaria="America/La_Paz",
        horarios=[
            HorarioEntrada(dia_semana=4, hora_local=time(8, 0)),
            HorarioEntrada(dia_semana=5, hora_local=time(8, 0)),
        ],
    )
    return service.crear_seguimiento(
        db, datos=datos, usuario=db.get(Usuario, 1), reloj=lambda: ahora,
    )


def test_creacion_materializa_solo_aplicaciones_futuras_y_no_duplica(db_test):
    db, ahora, eventos = db_test
    seguimiento = _crear(db, ahora)
    assert seguimiento.estado == "ACTIVO"
    assert seguimiento.receta.detalle.medicamento == "Timolol"
    assert db.scalar(select(func.count()).select_from(AplicacionProgramada)) == 2
    assert len(eventos) == 1
    with pytest.raises(HTTPException) as error:
        _crear(db, ahora)
    assert error.value.status_code == 409
    assert db.scalar(select(func.count()).select_from(SeguimientoTratamiento)) == 1


@pytest.mark.parametrize("fin", [date(2027, 3, 10)])
def test_schema_rechaza_duracion_mayor_a_90_dias(fin):
    with pytest.raises(ValueError, match="90"):
        SeguimientoCrear(
            detalle_receta_id=1, fecha_inicio=date(2026, 12, 10), fecha_fin=fin,
            zona_horaria="America/La_Paz",
            horarios=[HorarioEntrada(dia_semana=4, hora_local=time(8, 0))],
        )


def test_schema_rechaza_horarios_duplicados():
    with pytest.raises(ValueError, match="duplicados"):
        SeguimientoCrear(
            detalle_receta_id=1, fecha_inicio=date(2026, 12, 10), fecha_fin=date(2026, 12, 11),
            horarios=[
                HorarioEntrada(dia_semana=4, hora_local=time(8, 0)),
                HorarioEntrada(dia_semana=4, hora_local=time(8, 0)),
            ],
        )


def test_schema_no_acepta_identidad_de_paciente_desde_el_cliente():
    datos = {
        "detalle_receta_id": 1,
        "fecha_inicio": date(2026, 12, 10),
        "fecha_fin": date(2026, 12, 11),
        "horarios": [{"dia_semana": 4, "hora_local": "08:00"}],
        "paciente_id": 99,
    }
    with pytest.raises(ValueError):
        SeguimientoCrear.model_validate(datos)


def test_suspension_anula_ocurrencias_futuras_y_no_reactiva(db_test):
    db, ahora, eventos = db_test
    seguimiento = _crear(db, ahora)
    respuesta = service.actualizar_estado(
        db, seguimiento.id, estado="SUSPENDIDO", version=1,
        usuario=db.get(Usuario, 1), reloj=lambda: ahora,
    )
    assert respuesta.estado == "SUSPENDIDO"
    aplicaciones = list(db.scalars(select(AplicacionProgramada)))
    assert len(aplicaciones) == 2
    assert all(app.estado == "ANULADA" for app in aplicaciones)
    with pytest.raises(HTTPException) as error:
        service.actualizar_estado(
            db, seguimiento.id, estado="ACTIVO", version=2,
            usuario=db.get(Usuario, 1), reloj=lambda: ahora,
        )
    assert error.value.status_code == 409


def test_calculo_adherencia_excluye_futuras_anuladas_y_pendientes_en_gracia():
    from app.modules.seguimiento_tratamientos.models.models import AplicacionProgramada

    ahora = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    base = dict(
        id=1, seguimiento_id=1, horario_id=1, fecha_local=date(2026, 12, 10),
        hora_local=time(8, 0), instante_programado=ahora - timedelta(hours=2),
        registrado_por_usuario_id=2, actualizado_en=ahora, version=1,
    )
    aplicaciones = [
        AplicacionProgramada(**{**base, "id": 1, "estado": "REALIZADA", "registrado_en": ahora}),
        AplicacionProgramada(**{**base, "id": 2, "estado": "OMITIDA", "registrado_en": ahora}),
        AplicacionProgramada(**{**base, "id": 3, "estado": "PENDIENTE", "instante_programado": ahora - timedelta(minutes=30), "registrado_en": None}),
        AplicacionProgramada(**{**base, "id": 4, "estado": "PENDIENTE", "instante_programado": ahora - timedelta(minutes=90), "registrado_en": None}),
        AplicacionProgramada(**{**base, "id": 5, "estado": "PENDIENTE", "instante_programado": ahora + timedelta(hours=1), "registrado_en": None}),
        AplicacionProgramada(**{**base, "id": 6, "estado": "ANULADA", "registrado_en": None}),
    ]
    respuesta = service.calcular_adherencia(
        aplicaciones, seguimiento_id=1, fecha_desde=date(2026, 12, 10),
        fecha_hasta=date(2026, 12, 10), zona_horaria="America/La_Paz",
        agrupacion="DIA", ahora=ahora,
    )
    assert respuesta.totales.total_aplicaciones == 6
    assert respuesta.totales.total_evaluable == 3
    assert respuesta.totales.porcentaje == pytest.approx(33.33)
    assert respuesta.totales.pendientes == 1
    assert respuesta.totales.vencidas_sin_confirmacion == 1
    assert respuesta.totales.futuras == 1
    assert respuesta.totales.anuladas == 1


def test_porcentaje_null_sin_aplicaciones_evaluables():
    respuesta = service.calcular_adherencia(
        [], seguimiento_id=1, fecha_desde=date(2026, 12, 10),
        fecha_hasta=date(2026, 12, 10), zona_horaria="America/La_Paz",
        agrupacion="DIA", ahora=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    assert respuesta.totales.porcentaje is None
    assert respuesta.serie[0].totales.porcentaje is None


def test_paciente_solo_consulta_seguimiento_propio(db_test):
    db, ahora, _ = db_test
    seguimiento = _crear(db, ahora)
    propio = service.obtener_seguimiento(
        db, seguimiento.id, usuario=db.get(Usuario, 2), paciente_solo=True,
    )
    assert propio.receta.detalle.medicamento == "Timolol"
    with pytest.raises(HTTPException) as error:
        service.obtener_seguimiento(
            db, seguimiento.id, usuario=db.get(Usuario, 3), paciente_solo=True,
        )
    assert error.value.status_code == 404


def test_profesional_obtiene_solo_detalles_de_receta_elegibles_y_seguimientos(db_test):
    db, ahora, _ = db_test
    elegibles = service.listar_elegibles(
        db, usuario=db.get(Usuario, 1), pagina=1, tamano=20,
    )
    assert elegibles.total == 1
    assert elegibles.items[0].receta.detalle.medicamento == "Timolol"
    seguimiento = _crear(db, ahora)
    propios = service.listar_seguimientos_profesional(
        db, usuario=db.get(Usuario, 1), pagina=1, tamano=20,
    )
    assert propios.total == 1 and propios.items[0].id == seguimiento.id


def test_profesional_no_puede_configurar_receta_de_otro_oftalmologo(db_test):
    db, ahora, _ = db_test
    otro = Usuario(
        id=4, correo="otro.medico@example.test", password_hash="x", estado=True,
        fecha_creacion=ahora, rol_id=1,
    )
    db.add(otro)
    db.flush()
    db.add(Oftalmologo(
        id=2, usuario_id=4, matricula="TEST-2", nombres="Otro", apellidos="Médico",
        estado=True, fecha_registro=ahora,
    ))
    db.commit()
    datos = SeguimientoCrear(
        detalle_receta_id=1, fecha_inicio=date(2026, 12, 10),
        fecha_fin=date(2026, 12, 11), zona_horaria="America/La_Paz",
        horarios=[HorarioEntrada(dia_semana=4, hora_local=time(8, 0))],
    )
    with pytest.raises(HTTPException) as error:
        service.crear_seguimiento(
            db, datos=datos, usuario=otro, reloj=lambda: ahora,
        )
    assert error.value.status_code == 404
    assert db.scalar(select(func.count()).select_from(SeguimientoTratamiento)) == 0


def test_paciente_registra_y_corrige_solo_con_version_actual(db_test):
    db, ahora, eventos = db_test
    seguimiento = _crear(db, ahora)
    aplicacion = db.scalar(select(AplicacionProgramada).order_by(AplicacionProgramada.id))
    aplicacion.instante_programado = ahora - timedelta(minutes=15)
    db.commit()
    paciente = db.get(Usuario, 2)
    primera = service.registrar_aplicacion(
        db, aplicacion.id, estado="REALIZADA", version=1, usuario=paciente,
        reloj=lambda: ahora,
    )
    segunda = service.registrar_aplicacion(
        db, aplicacion.id, estado="OMITIDA", version=2, usuario=paciente,
        reloj=lambda: ahora,
    )
    assert primera.version == 2
    assert segunda.estado == "OMITIDA" and segunda.version == 3
    assert len(eventos) == 3  # alta + declaración + corrección
    with pytest.raises(HTTPException) as error:
        service.registrar_aplicacion(
            db, aplicacion.id, estado="REALIZADA", version=2, usuario=paciente,
            reloj=lambda: ahora,
        )
    assert error.value.status_code == 409


def test_rechaza_aplicacion_futura_y_registro_fuera_de_48_horas(db_test):
    db, ahora, _ = db_test
    _crear(db, ahora)
    aplicacion = db.scalar(select(AplicacionProgramada).order_by(AplicacionProgramada.id))
    paciente = db.get(Usuario, 2)
    with pytest.raises(HTTPException) as futura:
        service.registrar_aplicacion(
            db, aplicacion.id, estado="REALIZADA", version=1, usuario=paciente,
            reloj=lambda: ahora,
        )
    assert futura.value.status_code == 409
    aplicacion.instante_programado = ahora - timedelta(hours=49)
    db.commit()
    with pytest.raises(HTTPException) as vencida:
        service.registrar_aplicacion(
            db, aplicacion.id, estado="OMITIDA", version=1, usuario=paciente,
            reloj=lambda: ahora,
        )
    assert vencida.value.status_code == 409


def test_cambio_horario_conserva_historia_y_anula_solo_futuras(db_test):
    db, ahora, _ = db_test
    seguimiento = _crear(db, ahora, fin=date(2026, 12, 15))
    respuesta = service.actualizar_horarios(
        db, seguimiento.id,
        datos=HorariosActualizar(
            vigencia_desde=date(2026, 12, 11), version=1,
            horarios=[HorarioEntrada(dia_semana=5, hora_local=time(9, 0))],
        ), usuario=db.get(Usuario, 1), reloj=lambda: ahora,
    )
    assert respuesta.version == 2
    horarios = list(db.scalars(select(SeguimientoHorario).order_by(SeguimientoHorario.id)))
    assert horarios[0].vigencia_hasta == date(2026, 12, 10)
    assert horarios[0].anulada_en is None
    aplicaciones = list(db.scalars(select(AplicacionProgramada)))
    assert any(x.estado == "ANULADA" and x.fecha_local == date(2026, 12, 11) for x in aplicaciones)
    assert any(x.estado == "PENDIENTE" and x.fecha_local == date(2026, 12, 11)
               and x.hora_local == time(9, 0) for x in aplicaciones)


def test_fallo_durante_materializacion_revierte_el_seguimiento(db_test, monkeypatch):
    db, ahora, _ = db_test
    monkeypatch.setattr(service, "_crear_aplicaciones", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("fallo de prueba")))
    with pytest.raises(RuntimeError, match="fallo de prueba"):
        _crear(db, ahora)
    assert db.scalar(select(func.count()).select_from(SeguimientoTratamiento)) == 0
    assert db.scalar(select(func.count()).select_from(SeguimientoHorario)) == 0
    assert db.scalar(select(func.count()).select_from(AplicacionProgramada)) == 0


def test_recordatorio_medicamento_exige_preferencia_independiente():
    respuesta = preferencias_respuesta(None)
    assert respuesta.recordatorios is True
    assert respuesta.recordatorios_medicamentos is False
    assert push_permitido(None, "RECORDATORIO_CITA") is True
    assert push_permitido(None, "RECORDATORIO_MEDICAMENTO") is False
    preferencia = PreferenciaNotificacion(
        push_habilitado=True, recordatorios=False, recordatorios_medicamentos=True,
    )
    assert push_permitido(preferencia, "RECORDATORIO_CITA") is False
    assert push_permitido(preferencia, "RECORDATORIO_MEDICAMENTO") is True
