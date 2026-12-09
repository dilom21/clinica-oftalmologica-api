from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.gestion_agenda_citas.models.models import Cita, Oftalmologo
from app.modules.gestion_pacientes.models.models import Paciente
from app.modules.turnos_digitales.models.models import (
    TurnoContador,
    TurnoDigital,
    TurnoEstado,
)


def obtener_paciente_por_usuario(db: Session, usuario_id: int):
    return db.scalar(
        select(Paciente).where(
            Paciente.usuario_id == usuario_id,
            Paciente.estado.is_(True),
        )
    )


def obtener_cita(db: Session, cita_id: int, *, bloquear: bool = False):
    consulta = select(Cita).where(Cita.id == cita_id)
    if bloquear:
        consulta = consulta.with_for_update().execution_options(
            populate_existing=True,
        )
    return db.scalar(consulta)


def obtener_turno_por_cita(db: Session, cita_id: int, *, bloquear: bool = False):
    consulta = select(TurnoDigital).where(TurnoDigital.cita_id == cita_id)
    if bloquear:
        consulta = consulta.with_for_update().execution_options(
            populate_existing=True,
        )
    return db.scalar(consulta)


def obtener_turno_por_hash(db: Session, token_hash: str, *, bloquear: bool = False):
    consulta = select(TurnoDigital).where(TurnoDigital.codigo_qr_hash == token_hash)
    if bloquear:
        consulta = consulta.with_for_update().execution_options(
            populate_existing=True,
        )
    return db.scalar(consulta)


def obtener_turno_por_id(db: Session, turno_id: int, *, bloquear: bool = False):
    consulta = select(TurnoDigital).where(TurnoDigital.id == turno_id)
    if bloquear:
        consulta = consulta.with_for_update().execution_options(
            populate_existing=True,
        )
    return db.scalar(consulta)


def obtener_oftalmologo_por_usuario(db: Session, usuario_id: int):
    return db.scalar(
        select(Oftalmologo).where(
            Oftalmologo.usuario_id == usuario_id,
            Oftalmologo.estado.is_(True),
        )
    )


def obtener_contador(db: Session, fecha: date, oftalmologo_id: int, *, bloquear: bool = False):
    consulta = select(TurnoContador).where(
        TurnoContador.fecha == fecha,
        TurnoContador.oftalmologo_id == oftalmologo_id,
    )
    if bloquear:
        consulta = consulta.with_for_update().execution_options(
            populate_existing=True,
        )
    return db.scalar(consulta)


def bloquear_o_crear_contador(
    db: Session,
    fecha: date,
    oftalmologo_id: int,
):
    """Asegura y bloquea el contador antes de bloquear cita y turno.

    El orden global es contador -> cita -> turno en las operaciones que
    asignan/consumen números. La inserción inicial es parte de la transacción
    de check-in y se revierte si la cita o el QR dejan de ser elegibles.
    """
    dialecto = db.bind.dialect.name if db.bind is not None else None
    valores = {
        "fecha": fecha,
        "oftalmologo_id": oftalmologo_id,
        "ultimo_numero": 0,
    }
    if dialecto == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialecto == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError(f"Dialect no soportado para contador: {dialecto}")

    sentencia = insert(TurnoContador).values(**valores).on_conflict_do_nothing(
        index_elements=["fecha", "oftalmologo_id"],
    )
    db.execute(sentencia)
    consulta = (
        select(TurnoContador)
        .where(
            TurnoContador.fecha == fecha,
            TurnoContador.oftalmologo_id == oftalmologo_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    contador = db.scalar(consulta)
    if contador is None:
        raise RuntimeError("No se pudo bloquear el contador de turnos")
    return contador


def obtener_siguiente_en_espera(
    db: Session,
    fecha: date,
    oftalmologo_id: int,
    excluir_ids: set[int] | None = None,
):
    sentencia = (
        select(TurnoDigital.id, TurnoDigital.cita_id)
        .join(Cita, Cita.id == TurnoDigital.cita_id)
        .where(
            TurnoDigital.fecha == fecha,
            TurnoDigital.oftalmologo_id == oftalmologo_id,
            TurnoDigital.estado == TurnoEstado.EN_ESPERA.value,
            TurnoDigital.numero.is_not(None),
            Cita.estado == "EN_ESPERA",
        )
        .order_by(TurnoDigital.numero, TurnoDigital.id)
        .limit(1)
    )
    if excluir_ids:
        sentencia = sentencia.where(TurnoDigital.id.notin_(excluir_ids))
    return db.execute(sentencia).first()


def contar_pacientes_delante(db: Session, turno: TurnoDigital) -> int:
    if (
        turno.numero is None
        or turno.estado in {TurnoEstado.CANCELADO.value, TurnoEstado.ATENDIDO.value}
    ):
        return 0
    cantidad = db.scalar(
        select(func.count(TurnoDigital.id)).where(
            TurnoDigital.fecha == turno.fecha,
            TurnoDigital.oftalmologo_id == turno.oftalmologo_id,
            TurnoDigital.numero < turno.numero,
            TurnoDigital.estado.in_(
                (
                    TurnoEstado.EN_ESPERA.value,
                    TurnoEstado.LLAMADO.value,
                    TurnoEstado.EN_ATENCION.value,
                )
            ),
        )
    )
    return int(cantidad or 0)


def listar_turnos_paciente(db: Session, paciente_id: int, fecha: date):
    return db.execute(
        select(TurnoDigital, Oftalmologo)
        .join(Cita, Cita.id == TurnoDigital.cita_id)
        .join(Oftalmologo, Oftalmologo.id == TurnoDigital.oftalmologo_id)
        .where(Cita.paciente_id == paciente_id, TurnoDigital.fecha == fecha)
        .order_by(TurnoDigital.numero.is_(None), TurnoDigital.numero, TurnoDigital.id)
    ).all()


def listar_turnos_fila(db: Session, fecha: date, oftalmologo_id: int):
    return db.execute(
        select(TurnoDigital, Cita, Oftalmologo, Paciente)
        .join(Cita, Cita.id == TurnoDigital.cita_id)
        .join(Oftalmologo, Oftalmologo.id == TurnoDigital.oftalmologo_id)
        .join(Paciente, Paciente.id == Cita.paciente_id)
        .where(
            TurnoDigital.fecha == fecha,
            TurnoDigital.oftalmologo_id == oftalmologo_id,
            TurnoDigital.estado.in_(
                (
                    TurnoEstado.EN_ESPERA.value,
                    TurnoEstado.LLAMADO.value,
                    TurnoEstado.EN_ATENCION.value,
                )
            ),
            Cita.estado.notin_(("CANCELADA", "NO_ASISTIO")),
        )
        .order_by(TurnoDigital.numero, TurnoDigital.id)
    ).all()


def listar_turnos_pantalla(db: Session, fecha: date, oftalmologo_id: int):
    return db.execute(
        select(TurnoDigital, Oftalmologo)
        .join(Cita, Cita.id == TurnoDigital.cita_id)
        .join(Oftalmologo, Oftalmologo.id == TurnoDigital.oftalmologo_id)
        .where(
            TurnoDigital.fecha == fecha,
            TurnoDigital.oftalmologo_id == oftalmologo_id,
            TurnoDigital.estado.in_(
                (TurnoEstado.LLAMADO.value, TurnoEstado.EN_ATENCION.value)
            ),
            Cita.estado.notin_(("CANCELADA", "NO_ASISTIO")),
        )
        .order_by(TurnoDigital.numero)
    ).all()
