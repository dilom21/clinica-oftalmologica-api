from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core import config
from app.database.base import Base
from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo
from app.modules.gestion_agenda_citas.services import citas as servicio_citas
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.gestion_usuarios_seguridad.models.models import (
    Accion,
    Funcion,
    Modulo,
    Rol,
    RolFuncion,
    Usuario,
)
from app.modules.turnos_digitales.models.models import (
    TurnoContador,
    TurnoDigital,
    TurnoEstado,
)
from app.modules.turnos_digitales.services import integraciones_citas, service


@pytest.fixture
def db_turnos():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    tablas = [
        Rol.__table__,
        Usuario.__table__,
        Paciente.__table__,
        Oftalmologo.__table__,
        Cita.__table__,
        TurnoContador.__table__,
        TurnoDigital.__table__,
    ]
    Base.metadata.create_all(engine, tables=tablas)
    # Bitacora usa INET y BIGINT; este DDL se limita a la BD SQLite temporal.
    with engine.begin() as conexion:
        conexion.exec_driver_sql(
            """CREATE TABLE bitacora (
                id INTEGER PRIMARY KEY,
                usuario_id BIGINT REFERENCES usuario(id) ON DELETE SET NULL,
                fecha_hora TIMESTAMP NOT NULL,
                ip VARCHAR(45),
                accion VARCHAR(100) NOT NULL,
                entidad_afectada VARCHAR(100),
                id_registro_afectado BIGINT,
                descripcion TEXT
            )"""
        )
    with Session(engine, expire_on_commit=False) as db:
        ahora = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        db.add_all([
            Rol(id=1, nombre="Recepcionista", estado=True, protegido=False,
                fecha_creacion=ahora),
            Rol(id=2, nombre="Paciente", estado=True, protegido=False,
                fecha_creacion=ahora),
            Rol(id=3, nombre="Oftalmólogo", estado=True, protegido=False,
                fecha_creacion=ahora),
            Usuario(id=20, correo="recepcion@example.test", password_hash="x",
                    estado=True, fecha_creacion=ahora, rol_id=1),
            Usuario(id=21, correo="paciente@example.test", password_hash="x",
                    estado=True, fecha_creacion=ahora, rol_id=2),
            Usuario(id=22, correo="otro@example.test", password_hash="x",
                    estado=True, fecha_creacion=ahora, rol_id=2),
            Usuario(id=23, correo="medico@example.test", password_hash="x",
                    estado=True, fecha_creacion=ahora, rol_id=3),
            Usuario(id=24, correo="medico2@example.test", password_hash="x",
                    estado=True, fecha_creacion=ahora, rol_id=3),
        ])
        db.flush()
        db.add_all([
            Paciente(
                id=31, usuario_id=21, nombres="Ana", apellidos="Pérez",
                fecha_registro=ahora, estado=True,
            ),
            Paciente(
                id=32, usuario_id=22, nombres="Luis", apellidos="Rojas",
                fecha_registro=ahora, estado=True,
            ),
            Oftalmologo(
                id=41, usuario_id=23, matricula="MAT-41", nombres="Marta",
                apellidos="Paz", estado=True, fecha_registro=ahora,
            ),
            Oftalmologo(
                id=42, usuario_id=24, matricula="MAT-42", nombres="Raúl",
                apellidos="Lima", estado=True, fecha_registro=ahora,
            ),
        ])
        db.flush()
        for cita_id, paciente_id, medico_id, cita_fecha, hora, estado in [
            (51, 31, 41, date(2026, 12, 8), time(8, 30), "PROGRAMADA"),
            (52, 31, 41, date(2026, 12, 8), time(9, 30), "CONFIRMADA"),
            (53, 31, 42, date(2026, 12, 8), time(8, 30), "PROGRAMADA"),
            (54, 31, 41, date(2026, 12, 9), time(8, 30), "PROGRAMADA"),
            (55, 32, 41, date(2026, 12, 8), time(8, 30), "PROGRAMADA"),
        ]:
            db.add(Cita(
                id=cita_id,
                paciente_id=paciente_id,
                oftalmologo_id=medico_id,
                fecha=cita_fecha,
                hora_inicio=hora,
                hora_fin=time(hour=(hora.hour + 1) % 24, minute=0),
                estado=estado,
                canal="MOVIL",
                creado_por_usuario_id=21,
                fecha_registro=ahora,
                fecha_actualizacion=ahora,
            ))
        db.commit()
        yield db
    engine.dispose()


def actor(usuario_id: int, rol: str):
    return SimpleNamespace(
        id=usuario_id,
        rol=SimpleNamespace(nombre=rol),
    )


def momento(hora: int, minuto: int = 0, dia: int = 8):
    return datetime(
        2026, 12, dia, hora, minuto,
        tzinfo=ZoneInfo(config.APP_TIMEZONE),
    )


def generar(db: Session, cita_id: int = 51, ahora=None):
    return service.emitir_qr(
        db, cita_id, actor(21, "Paciente"), ahora or momento(8),
    )


def test_genera_qr_opaco_sin_reservar_numero_y_solo_para_cita_propia(db_turnos):
    respuesta = generar(db_turnos)

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert respuesta["qr_payload"].startswith("tqr:v1:")
    assert len(turno.codigo_qr_hash) == 64
    assert respuesta["qr_payload"] not in turno.codigo_qr_hash
    assert turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
    assert turno.numero is None
    assert turno.llegada_at is None

    with pytest.raises(HTTPException) as error:
        service.emitir_qr(db_turnos, 55, actor(21, "Paciente"), momento(8))
    assert error.value.status_code == 404


@pytest.mark.parametrize("estado", ["CANCELADA", "ATENDIDA", "NO_ASISTIO"])
def test_rechaza_cita_no_elegible(db_turnos, estado):
    cita = db_turnos.get(Cita, 51)
    cita.estado = estado
    db_turnos.commit()

    with pytest.raises(HTTPException) as error:
        generar(db_turnos, ahora=momento(8))
    assert error.value.status_code == 409


@pytest.mark.parametrize("ahora", [momento(7, 59), momento(9, 30)])
def test_rechaza_qr_fuera_de_ventana(db_turnos, ahora):
    with pytest.raises(HTTPException) as error:
        generar(db_turnos, ahora=ahora)
    assert error.value.status_code == 409


def test_renueva_qr_expirado_dentro_de_ventana_e_invalida_el_anterior(db_turnos):
    primero = generar(db_turnos, ahora=momento(8))
    segundo = generar(db_turnos, ahora=momento(8, 6))
    assert primero["qr_payload"] != segundo["qr_payload"]

    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos,
            primero["qr_payload"],
            actor(20, "Recepcionista"),
            momento(8, 6),
        )
    assert error.value.status_code == 404

    llegada = service.registrar_llegada(
        db_turnos,
        segundo["qr_payload"],
        actor(20, "Recepcionista"),
        momento(8, 6),
    )
    assert llegada["estado"] == TurnoEstado.EN_ESPERA.value


def test_rechaza_qr_no_consumido_expirado(db_turnos):
    qr = generar(db_turnos, ahora=momento(8))
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos,
            qr["qr_payload"],
            actor(20, "Recepcionista"),
            momento(8, 6),
        )
    assert error.value.status_code == 410


def test_rechaza_payload_invalido_y_rol_no_autorizado(db_turnos):
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos,
            "tqr:v1:token-que-no-existe-12345678901234567890",
            actor(20, "Recepcionista"),
            momento(8),
        )
    assert error.value.status_code == 404

    qr = generar(db_turnos, ahora=momento(8))
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos,
            qr["qr_payload"],
            actor(23, "Oftalmólogo"),
            momento(8),
        )
    assert error.value.status_code == 403


def test_checkin_sincroniza_cita_y_reescaneo_es_idempotente(db_turnos):
    qr = generar(db_turnos, ahora=momento(8))
    recepcionista = actor(20, "Recepcionista")
    primero = service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8, 1))
    repetido = service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8, 8))

    assert primero["id"] == repetido["id"]
    assert primero["numero"] == repetido["numero"] == 1
    assert primero["llegada_at"] == repetido["llegada_at"]
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    assert db_turnos.query(TurnoContador).one().ultimo_numero == 1
    assert primero["pacientes_delante"] == 0


def test_reescaneo_de_turno_consumido_rechaza_cita_cancelada(db_turnos):
    qr = generar(db_turnos, ahora=momento(8))
    servicio_recepcion = actor(20, "Recepcionista")
    service.registrar_llegada(db_turnos, qr["qr_payload"], servicio_recepcion, momento(8))
    db_turnos.get(Cita, 51).estado = "CANCELADA"
    db_turnos.commit()

    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos, qr["qr_payload"], servicio_recepcion, momento(8, 1),
        )
    assert error.value.status_code == 409


def test_numeracion_se_reinicia_por_fecha_y_oftalmologo(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    qr1 = generar(db_turnos, 51, momento(8))
    qr2 = generar(db_turnos, 52, momento(9))
    qr3 = generar(db_turnos, 53, momento(8))
    qr4 = generar(db_turnos, 54, momento(8, dia=9))

    assert service.registrar_llegada(db_turnos, qr1["qr_payload"], recepcionista, momento(8))["numero"] == 1
    assert service.registrar_llegada(db_turnos, qr2["qr_payload"], recepcionista, momento(9))["numero"] == 2
    assert service.registrar_llegada(db_turnos, qr3["qr_payload"], recepcionista, momento(8))["numero"] == 1
    assert service.registrar_llegada(db_turnos, qr4["qr_payload"], recepcionista, momento(8, dia=9))["numero"] == 1


def test_llamar_siguiente_serializa_y_atiende_en_orden(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    qr1 = generar(db_turnos, 51, momento(8))
    qr2 = generar(db_turnos, 52, momento(9))
    service.registrar_llegada(db_turnos, qr1["qr_payload"], recepcionista, momento(8))
    service.registrar_llegada(db_turnos, qr2["qr_payload"], recepcionista, momento(9))

    primero = service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)
    segundo = service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)
    vacia = service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)

    assert primero["turno"]["numero"] == 1
    assert primero["turno"]["estado"] == TurnoEstado.LLAMADO.value
    assert segundo["turno"]["numero"] == 2
    assert vacia == {"turno": None}


def test_inicio_solo_por_oftalmologo_asignado_y_cancelacion_no_cancela_cita(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    qr = generar(db_turnos, 51, momento(8))
    service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8))
    turno = db_turnos.query(TurnoDigital).one()

    with pytest.raises(HTTPException) as error:
        service.iniciar_atencion(db_turnos, turno.id, actor(23, "Oftalmólogo"))
    assert error.value.status_code == 409

    with pytest.raises(HTTPException) as error:
        service.iniciar_atencion(db_turnos, turno.id, actor(24, "Oftalmólogo"))
    assert error.value.status_code == 403

    service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)
    iniciado = service.iniciar_atencion(db_turnos, turno.id, actor(23, "Oftalmólogo"))
    assert iniciado["estado"] == TurnoEstado.EN_ATENCION.value
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"

    with pytest.raises(HTTPException) as error:
        service.cancelar_turno(db_turnos, turno.id, recepcionista)
    assert error.value.status_code == 409


def test_cancelar_turno_revoca_qr_y_conserva_cita_y_numero(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    qr = generar(db_turnos, ahora=momento(8))
    service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8))
    turno = db_turnos.query(TurnoDigital).one()

    cancelado = service.cancelar_turno(db_turnos, turno.id, recepcionista)
    assert cancelado["estado"] == TurnoEstado.CANCELADO.value
    assert cancelado["numero"] == 1
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8, 2))
    assert error.value.status_code == 404


def test_panel_no_devuelve_datos_del_paciente(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    qr = generar(db_turnos, ahora=momento(8))
    service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8))
    service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)

    pantalla = service.consultar_pantalla(
        db_turnos, date(2026, 12, 8), 41, recepcionista,
    )
    assert pantalla[0]["numero"] == 1
    assert pantalla[0]["estado"] == TurnoEstado.LLAMADO.value
    assert "paciente_nombre" not in pantalla[0]
    assert "cita_id" not in pantalla[0]
    assert "codigo_qr_hash" not in pantalla[0]


def test_mis_turnos_cuenta_espera_llamado_y_atencion_como_delante(db_turnos):
    recepcionista = actor(20, "Recepcionista")
    paciente = actor(21, "Paciente")
    codigos = [generar(db_turnos, 51, momento(8)), generar(db_turnos, 52, momento(9))]
    primero = service.registrar_llegada(db_turnos, codigos[0]["qr_payload"], recepcionista, momento(8))
    segundo = service.registrar_llegada(db_turnos, codigos[1]["qr_payload"], recepcionista, momento(9))
    service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)

    propios = service.consultar_mis_turnos(db_turnos, paciente, date(2026, 12, 8))
    por_numero = {turno["numero"]: turno for turno in propios}
    assert por_numero[primero["numero"]]["pacientes_delante"] == 0
    assert por_numero[segundo["numero"]]["pacientes_delante"] == 1

    turno1 = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    turno1.estado = TurnoEstado.EN_ATENCION.value
    db_turnos.flush()
    propios = service.consultar_mis_turnos(db_turnos, paciente, date(2026, 12, 8))
    por_numero = {turno["numero"]: turno for turno in propios}
    assert por_numero[segundo["numero"]]["pacientes_delante"] == 1


def test_hooks_de_cita_invalidan_renovacion_y_finalizan_solo_en_atencion(db_turnos):
    paciente = actor(21, "Paciente")
    recepcionista = actor(20, "Recepcionista")
    medico = actor(23, "Oftalmólogo")
    qr = service.emitir_qr(db_turnos, 51, paciente, momento(8))
    cita = db_turnos.get(Cita, 51)

    cita.fecha = date(2026, 12, 9)
    integraciones_citas.sincronizar_reprogramacion_cita(
        db_turnos, cita, paciente, momento(8),
    )
    turno = db_turnos.query(TurnoDigital).one()
    assert turno.fecha == date(2026, 12, 9)
    assert turno.codigo_qr_hash is None
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(db_turnos, qr["qr_payload"], recepcionista, momento(8))
    assert error.value.status_code == 404

    cita.fecha = date(2026, 12, 8)
    nuevo = service.emitir_qr(db_turnos, 51, paciente, momento(8))
    service.registrar_llegada(db_turnos, nuevo["qr_payload"], recepcionista, momento(8))
    turno = db_turnos.query(TurnoDigital).one()
    service.llamar_siguiente(db_turnos, date(2026, 12, 8), 41, recepcionista)
    service.iniciar_atencion(db_turnos, turno.id, medico)

    finalizado = integraciones_citas.finalizar_turno_por_consulta(
        db_turnos, 51, medico, momento(9),
    )
    assert finalizado.estado == TurnoEstado.ATENDIDO.value
    assert finalizado.finalizacion_at == momento(9)
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"


def test_cambio_a_atencion_y_evento_auditoria_se_revierten_juntos(db_turnos, monkeypatch):
    qr = generar(db_turnos, ahora=momento(8))

    def fallar_auditoria(**_kwargs):
        raise RuntimeError("fallo controlado de prueba")

    monkeypatch.setattr(service, "registrar_bitacora", fallar_auditoria)
    with pytest.raises(RuntimeError, match="fallo controlado"):
        service.registrar_llegada(
            db_turnos,
            qr["qr_payload"],
            actor(20, "Recepcionista"),
            momento(8),
        )

    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == "PROGRAMADA"
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
    assert turno.numero is None
    assert db_turnos.query(TurnoContador).count() == 0


def test_rutas_principales_estan_registradas_en_openapi():
    from app.main import app

    rutas = set(app.openapi()["paths"])
    assert "/turnos/citas/{cita_id}/qr" in rutas
    assert "/turnos/check-in" in rutas
    assert "/turnos/mios" in rutas
    assert "/turnos/fila" in rutas
    assert "/turnos/llamar-siguiente" in rutas
    assert "/turnos/{turno_id}/iniciar" in rutas
    assert "/turnos/{turno_id}/cancelar" in rutas
    assert "/turnos/pantalla" in rutas


def test_dependencias_rbac_exigen_permiso_y_rol_correctos(db_turnos):
    Base.metadata.create_all(
        db_turnos.get_bind(),
        tables=[
            Modulo.__table__,
            Funcion.__table__,
            Accion.__table__,
            RolFuncion.__table__,
        ],
    )
    db_turnos.add_all([
        Modulo(id=81, nombre="Turnos Digitales", estado=True),
        Funcion(
            id=101,
            modulo_id=81,
            nombre="Generar QR de turno propio",
            estado=True,
        ),
        Accion(id=11, nombre="ESCRITURA", estado=True),
        RolFuncion(id=51, rol_id=2, funcion_id=101, accion_id=11),
    ])
    db_turnos.commit()

    from importlib import import_module

    permisos = import_module("app.modules.turnos_digitales.api.router")
    paciente = SimpleNamespace(
        id=21,
        rol_id=2,
        rol=SimpleNamespace(nombre="Paciente"),
    )
    recepcionista = SimpleNamespace(
        id=20,
        rol_id=1,
        rol=SimpleNamespace(nombre="Recepcionista"),
    )

    assert permisos.permiso_generar_qr(usuario=paciente, db=db_turnos) is paciente
    with pytest.raises(HTTPException) as error:
        permisos.permiso_generar_qr(usuario=recepcionista, db=db_turnos)
    assert error.value.status_code == 403


def test_endpoints_de_turno_respetan_contrato_y_no_exponen_paciente_en_pantalla(
    db_turnos, monkeypatch,
):
    from importlib import import_module

    from app.main import app
    rutas_turnos = import_module("app.modules.turnos_digitales.api.router")
    monkeypatch.setattr(service, "_ahora_local", lambda ahora=None: momento(8))

    permisos = {
        rutas_turnos.permiso_generar_qr: actor(21, "Paciente"),
        rutas_turnos.permiso_consultar_turnos_propios: actor(21, "Paciente"),
        rutas_turnos.permiso_registrar_llegada: actor(20, "Recepcionista"),
        rutas_turnos.permiso_consultar_fila: actor(20, "Recepcionista"),
        rutas_turnos.permiso_llamar_siguiente: actor(20, "Recepcionista"),
        rutas_turnos.permiso_iniciar_atencion: actor(23, "Oftalmólogo"),
        rutas_turnos.permiso_cancelar_turno: actor(20, "Recepcionista"),
        rutas_turnos.permiso_consultar_pantalla: actor(20, "Recepcionista"),
    }

    def obtener_db_local():
        yield db_turnos

    anteriores = app.dependency_overrides.copy()
    try:
        app.dependency_overrides[rutas_turnos.get_db] = obtener_db_local
        for dependencia, usuario in permisos.items():
            app.dependency_overrides[dependencia] = lambda usuario=usuario: usuario

        with TestClient(app) as cliente:
            qr = cliente.post("/turnos/citas/51/qr")
            assert qr.status_code == 200
            assert set(qr.json()) == {"cita_id", "qr_payload", "expira_en", "estado"}

            checkin = cliente.post(
                "/turnos/check-in",
                json={"qr_payload": qr.json()["qr_payload"]},
            )
            assert checkin.status_code == 200
            assert checkin.json()["numero"] == 1

            mios = cliente.get("/turnos/mios?fecha=2026-12-08")
            assert mios.status_code == 200
            assert mios.json()[0]["cita_id"] == 51

            fila = cliente.get("/turnos/fila?fecha=2026-12-08&oftalmologo_id=41")
            assert fila.status_code == 200
            assert fila.json()[0]["paciente_nombre"] == "Ana Pérez"

            llamada = cliente.post(
                "/turnos/llamar-siguiente",
                json={"fecha": "2026-12-08", "oftalmologo_id": 41},
            )
            assert llamada.status_code == 200
            assert llamada.json()["turno"]["estado"] == TurnoEstado.LLAMADO.value

            pantalla = cliente.get(
                "/turnos/pantalla?fecha=2026-12-08&oftalmologo_id=41",
            )
            assert pantalla.status_code == 200
            assert "paciente_nombre" not in pantalla.json()[0]
            assert "cita_id" not in pantalla.json()[0]
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(anteriores)


def test_oftalmologo_solo_consulta_su_fila_y_pantalla(db_turnos):
    qr = generar(db_turnos, ahora=momento(8))
    service.registrar_llegada(
        db_turnos,
        qr["qr_payload"],
        actor(20, "Recepcionista"),
        momento(8),
    )
    oftalmologo = actor(23, "Oftalmólogo")

    fila = service.consultar_fila(
        db_turnos,
        date(2026, 12, 8),
        41,
        oftalmologo,
    )
    assert len(fila) == 1
    assert fila[0]["cita_id"] == 51
    assert fila[0]["paciente_nombre"] == "Ana Pérez"
    assert set(fila[0]) == {
        "id", "cita_id", "numero", "estado", "fecha", "hora_cita",
        "oftalmologo_id", "oftalmologo_nombre", "paciente_nombre",
        "llegada_at", "llamado_at", "inicio_at",
    }

    with pytest.raises(HTTPException) as error:
        service.consultar_fila(
            db_turnos,
            date(2026, 12, 8),
            42,
            oftalmologo,
        )
    assert error.value.status_code == 403

    pantalla = service.consultar_pantalla(
        db_turnos,
        date(2026, 12, 8),
        41,
        oftalmologo,
    )
    assert pantalla == []
    with pytest.raises(HTTPException) as error:
        service.consultar_pantalla(
            db_turnos,
            date(2026, 12, 8),
            42,
            oftalmologo,
        )
    assert error.value.status_code == 403


@pytest.mark.parametrize("rol", ["Recepcionista", "Administrador", "Admin"])
def test_recepcion_y_administracion_conservan_acceso_autorizado_a_filas(
    db_turnos,
    rol,
):
    qr = generar(db_turnos, ahora=momento(8))
    service.registrar_llegada(
        db_turnos,
        qr["qr_payload"],
        actor(20, "Recepcionista"),
        momento(8),
    )

    fila = service.consultar_fila(
        db_turnos,
        date(2026, 12, 8),
        41,
        actor(20, rol),
    )

    assert len(fila) == 1
    assert fila[0]["cita_id"] == 51


def test_paciente_no_puede_consultar_fila_administrativa(db_turnos):
    with pytest.raises(HTTPException) as error:
        service.consultar_fila(
            db_turnos,
            date(2026, 12, 8),
            41,
            actor(21, "Paciente"),
        )
    assert error.value.status_code == 403


def test_fila_del_oftalmologo_se_resuelve_en_la_sesion_del_tenant_actual(db_turnos):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    tablas = [Rol.__table__, Usuario.__table__, Oftalmologo.__table__]
    Base.metadata.create_all(engine, tables=tablas)
    ahora = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    try:
        with Session(engine) as tenant_b:
            rol = Rol(
                id=1,
                nombre="Oftalmólogo",
                estado=True,
                protegido=False,
                fecha_creacion=ahora,
            )
            usuario = Usuario(
                id=23,
                correo="medico-tenant-b@example.test",
                password_hash="x",
                estado=True,
                fecha_creacion=ahora,
                rol=rol,
            )
            tenant_b.add_all([
                usuario,
                Oftalmologo(
                    id=99,
                    usuario_id=23,
                    matricula="MAT-B",
                    nombres="Médico",
                    apellidos="Tenant B",
                    estado=True,
                    fecha_registro=ahora,
                ),
            ])
            tenant_b.commit()

            with pytest.raises(HTTPException) as error:
                service.consultar_fila(
                    tenant_b,
                    date(2026, 12, 8),
                    41,
                    actor(23, "Oftalmólogo"),
                )
            assert error.value.status_code == 403
    finally:
        engine.dispose()


def test_endpoint_de_fila_rechaza_solicitud_sin_autenticacion(db_turnos):
    from importlib import import_module

    from app.main import app

    rutas_turnos = import_module("app.modules.turnos_digitales.api.router")

    def obtener_db_local():
        yield db_turnos

    anteriores = app.dependency_overrides.copy()
    try:
        app.dependency_overrides[rutas_turnos.get_db] = obtener_db_local
        with TestClient(app) as cliente:
            respuesta = cliente.get(
                "/turnos/fila?fecha=2026-12-08&oftalmologo_id=41",
            )
        assert respuesta.status_code in {401, 403}
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(anteriores)


def _silenciar_eventos_cita(monkeypatch):
    monkeypatch.setattr(
        servicio_citas.eventos_cita_notificaciones,
        "registrar_evento_cita_estado",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        servicio_citas.eventos_cita_notificaciones,
        "registrar_evento_cita_reprogramada",
        lambda *_args, **_kwargs: None,
    )


def _datos_reprogramacion(fecha):
    return SimpleNamespace(
        fecha=fecha,
        hora_inicio=time(9, 0),
        motivo=None,
        observaciones=None,
    )


def _preparar_disponibilidad(monkeypatch):
    monkeypatch.setattr(
        servicio_citas.service_cu09,
        "consultar_disponibilidad",
        lambda *_args, **_kwargs: SimpleNamespace(
            tiene_horario=True,
            intervalos_disponibles=[
                SimpleNamespace(hora_inicio=time(8, 0), hora_fin=time(12, 0)),
            ],
        ),
    )


def test_cancelar_cita_sin_turno_conserva_flujo_original(db_turnos, monkeypatch):
    _silenciar_eventos_cita(monkeypatch)

    cancelada = servicio_citas.cancelar_cita(
        db_turnos, 51, actor(20, "Recepcionista"),
    )

    assert cancelada.estado == "CANCELADA"
    assert db_turnos.query(TurnoDigital).count() == 0


def test_cancelar_cita_con_qr_revoca_codigo_y_no_asigna_numero(db_turnos, monkeypatch):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8))

    servicio_citas.cancelar_cita(db_turnos, 51, actor(20, "Recepcionista"))

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.CANCELADO.value
    assert turno.cancelacion_at is not None
    assert turno.codigo_qr_hash is None
    assert turno.codigo_qr_expira_at is None
    assert turno.numero is None
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 1),
        )
    assert error.value.status_code == 404


@pytest.mark.parametrize("estado_inicial", [TurnoEstado.EN_ESPERA.value, TurnoEstado.LLAMADO.value])
def test_cancelar_cita_cierra_turno_activo_sin_liberar_numero(
    db_turnos, monkeypatch, estado_inicial,
):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    llegada = service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    if estado_inicial == TurnoEstado.LLAMADO.value:
        service.llamar_siguiente(
            db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
        )

    servicio_citas.cancelar_cita(db_turnos, 51, actor(20, "Recepcionista"))

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.CANCELADO.value
    assert turno.numero == llegada["numero"] == 1
    assert turno.cancelacion_at is not None
    assert service.repo.listar_turnos_fila(db_turnos, date(2026, 12, 8), 41) == []

    qr_siguiente = generar(db_turnos, 52, momento(9, 30))
    siguiente = service.registrar_llegada(
        db_turnos, qr_siguiente["qr_payload"], actor(20, "Recepcionista"), momento(9, 30),
    )
    assert siguiente["numero"] == 2


def test_cancelacion_ordinaria_rechazada_despues_de_iniciar_turno(db_turnos, monkeypatch):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    service.llamar_siguiente(
        db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
    )
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    service.iniciar_atencion(db_turnos, turno.id, actor(23, "Oftalmólogo"))

    with pytest.raises(HTTPException) as error:
        servicio_citas.cancelar_cita(db_turnos, 51, actor(20, "Recepcionista"))

    assert error.value.status_code == 409
    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    assert db_turnos.query(TurnoDigital).filter_by(cita_id=51).one().estado == TurnoEstado.EN_ATENCION.value


def test_estado_generico_no_asistio_cierra_turno_y_revoca_qr(db_turnos, monkeypatch):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8))

    no_asistio = servicio_citas.cambiar_estado_cita(
        db_turnos, 51, "NO_ASISTIO", actor(20, "Recepcionista"),
    )

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert no_asistio.estado == "NO_ASISTIO"
    assert turno.estado == TurnoEstado.CANCELADO.value
    assert turno.codigo_qr_hash is None
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 1),
        )
    assert error.value.status_code == 404


@pytest.mark.parametrize("destino", ["CANCELADA", "NO_ASISTIO"])
@pytest.mark.parametrize("estado_turno", [TurnoEstado.EN_ESPERA.value, TurnoEstado.LLAMADO.value])
def test_estado_generico_cierra_turnos_activos(
    db_turnos, monkeypatch, destino, estado_turno,
):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    if estado_turno == TurnoEstado.LLAMADO.value:
        service.llamar_siguiente(
            db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
        )

    servicio_citas.cambiar_estado_cita(
        db_turnos, 51, destino, actor(20, "Recepcionista"),
    )

    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == destino
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.CANCELADO.value
    assert turno.codigo_qr_hash is None
    assert turno.numero == 1


@pytest.mark.parametrize("destino", ["CANCELADA", "NO_ASISTIO"])
def test_estado_generico_no_cierra_turno_con_atencion_iniciada(
    db_turnos, monkeypatch, destino,
):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    service.llamar_siguiente(
        db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
    )
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    service.iniciar_atencion(db_turnos, turno.id, actor(23, "Oftalmólogo"))

    with pytest.raises(HTTPException) as error:
        servicio_citas.cambiar_estado_cita(
            db_turnos, 51, destino, actor(20, "Recepcionista"),
        )

    assert error.value.status_code == 409
    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    assert db_turnos.query(TurnoDigital).filter_by(cita_id=51).one().estado == TurnoEstado.EN_ATENCION.value


@pytest.mark.parametrize(
    "estado_turno",
    [
        TurnoEstado.EN_ESPERA.value,
        TurnoEstado.LLAMADO.value,
        TurnoEstado.EN_ATENCION.value,
    ],
)
def test_estado_generico_no_puede_marcar_atendida_con_turno_con_llegada(
    db_turnos, monkeypatch, estado_turno,
):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    if estado_turno in {TurnoEstado.LLAMADO.value, TurnoEstado.EN_ATENCION.value}:
        service.llamar_siguiente(
            db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
        )
    if estado_turno == TurnoEstado.EN_ATENCION.value:
        service.iniciar_atencion(db_turnos, turno.id, actor(23, "Oftalmólogo"))

    with pytest.raises(HTTPException) as error:
        servicio_citas.cambiar_estado_cita(
            db_turnos, 51, "ATENDIDA", actor(20, "Recepcionista"),
        )

    assert error.value.status_code == 409
    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    assert db_turnos.query(TurnoDigital).filter_by(cita_id=51).one().estado == estado_turno


def test_estado_generico_atendida_cierra_qr_pendiente_sin_checkin(db_turnos, monkeypatch):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8))

    atendida = servicio_citas.cambiar_estado_cita(
        db_turnos, 51, "ATENDIDA", actor(20, "Recepcionista"),
    )

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert atendida.estado == "ATENDIDA"
    assert turno.estado == TurnoEstado.CANCELADO.value
    assert turno.codigo_qr_hash is None
    assert turno.numero is None
    assert turno.llegada_at is None
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 1),
        )
    assert error.value.status_code == 404


@pytest.mark.parametrize(
    ("estado_turno", "estado_destino"),
    [
        (TurnoEstado.PENDIENTE_CHECKIN.value, "EN_ESPERA"),
        (TurnoEstado.EN_ESPERA.value, "CONFIRMADA"),
        (TurnoEstado.LLAMADO.value, "PROGRAMADA"),
    ],
)
def test_estado_generico_no_omite_checkin_ni_reabre_fila_activa(
    db_turnos, monkeypatch, estado_turno, estado_destino,
):
    _silenciar_eventos_cita(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    if estado_turno != TurnoEstado.PENDIENTE_CHECKIN.value:
        service.registrar_llegada(
            db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
        )
        turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
        if estado_turno == TurnoEstado.LLAMADO.value:
            service.llamar_siguiente(
                db_turnos, date(2026, 12, 8), 41, actor(20, "Recepcionista"),
            )
    estado_original = db_turnos.get(Cita, 51).estado

    with pytest.raises(HTTPException) as error:
        servicio_citas.cambiar_estado_cita(
            db_turnos, 51, estado_destino, actor(20, "Recepcionista"),
        )

    assert error.value.status_code == 409
    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == estado_original
    assert db_turnos.query(TurnoDigital).filter_by(cita_id=51).one().estado == estado_turno


def test_reprogramar_cita_invalida_qr_y_permite_generar_otro_en_ventana(
    db_turnos, monkeypatch,
):
    _silenciar_eventos_cita(monkeypatch)
    _preparar_disponibilidad(monkeypatch)
    qr_anterior = generar(db_turnos, ahora=momento(8))
    nueva_fecha = date.today() + timedelta(days=10)

    servicio_citas.reprogramar_cita(
        db_turnos,
        51,
        _datos_reprogramacion(nueva_fecha),
        actor(20, "Recepcionista"),
    )

    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
    assert turno.fecha == nueva_fecha
    assert turno.codigo_qr_hash is None
    assert turno.codigo_qr_expira_at is None
    assert turno.numero is None
    with pytest.raises(HTTPException) as error:
        service.registrar_llegada(
            db_turnos, qr_anterior["qr_payload"], actor(20, "Recepcionista"),
            datetime.combine(nueva_fecha, time(8, 30), tzinfo=ZoneInfo(config.APP_TIMEZONE)),
        )
    assert error.value.status_code == 404

    abre_ventana = datetime.combine(
        nueva_fecha, time(8, 30), tzinfo=ZoneInfo(config.APP_TIMEZONE),
    )
    nuevo_qr = generar(db_turnos, ahora=abre_ventana)
    assert service.registrar_llegada(
        db_turnos, nuevo_qr["qr_payload"], actor(20, "Recepcionista"), abre_ventana,
    )["numero"] == 1


def test_reprogramar_cita_rechaza_turno_con_checkin_y_revierte_cita(
    db_turnos, monkeypatch,
):
    _silenciar_eventos_cita(monkeypatch)
    _preparar_disponibilidad(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8, 30))
    service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 30),
    )
    fecha_original = db_turnos.get(Cita, 51).fecha

    with pytest.raises(HTTPException) as error:
        servicio_citas.reprogramar_cita(
            db_turnos,
            51,
            _datos_reprogramacion(date.today() + timedelta(days=10)),
            actor(20, "Recepcionista"),
        )

    assert error.value.status_code == 409
    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).fecha == fecha_original
    assert db_turnos.get(Cita, 51).estado == "EN_ESPERA"
    assert db_turnos.query(TurnoDigital).filter_by(cita_id=51).one().estado == TurnoEstado.EN_ESPERA.value


def test_rollback_de_cancelacion_revierte_cita_y_turno_juntos(db_turnos, monkeypatch):
    qr = generar(db_turnos, ahora=momento(8))

    def fallar_evento(*_args, **_kwargs):
        raise RuntimeError("fallo de evento de cita")

    monkeypatch.setattr(
        servicio_citas.eventos_cita_notificaciones,
        "registrar_evento_cita_estado",
        fallar_evento,
    )
    with pytest.raises(RuntimeError, match="fallo de evento"):
        servicio_citas.cancelar_cita(db_turnos, 51, actor(20, "Recepcionista"))

    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).estado == "PROGRAMADA"
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
    assert turno.codigo_qr_hash is not None
    assert turno.cancelacion_at is None
    assert service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 1),
    )["numero"] == 1


def test_rollback_de_reprogramacion_revierte_cita_turno_y_qr(db_turnos, monkeypatch):
    _preparar_disponibilidad(monkeypatch)
    qr = generar(db_turnos, ahora=momento(8))
    fecha_original = date(2026, 12, 8)

    def fallar_evento(*_args, **_kwargs):
        raise RuntimeError("fallo de evento de cita")

    monkeypatch.setattr(
        servicio_citas.eventos_cita_notificaciones,
        "registrar_evento_cita_reprogramada",
        fallar_evento,
    )
    with pytest.raises(RuntimeError, match="fallo de evento"):
        servicio_citas.reprogramar_cita(
            db_turnos,
            51,
            _datos_reprogramacion(date.today() + timedelta(days=10)),
            actor(20, "Recepcionista"),
        )

    db_turnos.expire_all()
    assert db_turnos.get(Cita, 51).fecha == fecha_original
    turno = db_turnos.query(TurnoDigital).filter_by(cita_id=51).one()
    assert turno.fecha == fecha_original
    assert turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
    assert turno.codigo_qr_hash is not None
    assert service.registrar_llegada(
        db_turnos, qr["qr_payload"], actor(20, "Recepcionista"), momento(8, 1),
    )["numero"] == 1


\n