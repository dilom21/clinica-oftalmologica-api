"""Hooks transaccionales para conectar turnos con los servicios CU10/CU15.

Estos hooks no hacen commit. El servicio compartido que los invoque mantiene
la autoridad sobre la transacción de la cita y confirma o revierte ambos
registros en conjunto.
"""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.time import fecha_hora_utc
from app.modules.gestion_usuarios_seguridad.repositories.repository import (
    registrar_bitacora,
)
from app.modules.turnos_digitales.models.models import TurnoEstado
from app.modules.turnos_digitales.repositories import repository as repo


ESTADOS_CITA_CIERRE = {"CANCELADA", "NO_ASISTIO"}


def _cancelar_turno(
    db: Session,
    turno,
    usuario,
    *,
    motivo: str,
    ahora: datetime | None = None,
):
    if turno.estado == TurnoEstado.CANCELADO.value:
        return turno
    if turno.estado in {TurnoEstado.EN_ATENCION.value, TurnoEstado.ATENDIDO.value}:
        raise HTTPException(
            status_code=409,
            detail="No se puede cerrar una cita cuya atención ya comenzó",
        )

    marca = ahora or fecha_hora_utc()
    turno.estado = TurnoEstado.CANCELADO.value
    turno.codigo_qr_hash = None
    turno.codigo_qr_expira_at = None
    turno.cancelacion_at = marca
    turno.fecha_actualizacion = marca
    registrar_bitacora(
        db=db,
        usuario_id=getattr(usuario, "id", None),
        accion="CANCELAR_TURNO_POR_CIERRE_CITA",
        entidad_afectada="turno_digital",
        id_registro_afectado=turno.id,
        descripcion=f"Turno cancelado por cierre de cita: {motivo}",
    )
    db.flush()
    return turno


def sincronizar_cancelacion_cita(
    db: Session,
    cita,
    usuario,
    ahora: datetime | None = None,
    *,
    motivo: str = "CANCELADA",
):
    """Cancela QR/turno antes de atención; caller bloquea cita primero.

    No cambia la cita ni confirma la transacción. El caller debe adquirir el
    bloqueo de ``cita`` antes de invocar este hook para conservar el orden
    cita -> turno.
    """
    turno = repo.obtener_turno_por_cita(db, cita.id, bloquear=True)
    if turno is None:
        return turno
    return _cancelar_turno(
        db,
        turno,
        usuario,
        motivo=motivo,
        ahora=ahora,
    )


def sincronizar_cambio_estado_cita(
    db: Session,
    cita,
    estado_nuevo: str,
    usuario,
    ahora: datetime | None = None,
):
    """Protege transiciones genéricas sin duplicar reglas en los routers.

    Una cita que se marca ausente o cancelada cierra su turno. ATENDIDA desde
    el endpoint genérico solo puede cerrar un QR pendiente; los turnos que ya
    llegaron deben finalizar por CU15.
    """
    estado_nuevo = (estado_nuevo or "").strip().upper()
    if estado_nuevo in ESTADOS_CITA_CIERRE:
        return sincronizar_cancelacion_cita(
            db,
            cita,
            usuario,
            ahora,
            motivo=estado_nuevo,
        )
    turno = repo.obtener_turno_por_cita(db, cita.id, bloquear=True)
    if turno is None:
        return turno
    if turno.estado == TurnoEstado.CANCELADO.value:
        return turno
    if turno.estado == TurnoEstado.ATENDIDO.value:
        if estado_nuevo == "ATENDIDA":
            return turno
        raise HTTPException(
            status_code=409,
            detail="No se puede reabrir una cita cuyo turno ya fue atendido",
        )
    if (
        turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value
        and estado_nuevo == "ATENDIDA"
    ):
        return _cancelar_turno(
            db,
            turno,
            usuario,
            motivo="ATENDIDA_SIN_CHECKIN",
            ahora=ahora,
        )
    if turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value:
        if estado_nuevo in {"PROGRAMADA", "CONFIRMADA"}:
            return turno
        raise HTTPException(
            status_code=409,
            detail="El estado EN_ESPERA requiere registrar el check-in digital",
        )
    if turno.estado in {
        TurnoEstado.EN_ESPERA.value,
        TurnoEstado.LLAMADO.value,
        TurnoEstado.EN_ATENCION.value,
    }:
        if estado_nuevo == "EN_ESPERA" and cita.estado == "EN_ESPERA":
            return turno
        raise HTTPException(
            status_code=409,
            detail="No se puede cambiar el estado de una cita con turno activo; use el flujo de turnos",
        )
    raise HTTPException(
        status_code=409,
        detail="El turno no admite este cambio genérico de estado",
    )


def sincronizar_reprogramacion_cita(
    db: Session,
    cita,
    usuario,
    ahora: datetime | None = None,
):
    """Invalida QR y mueve solo turnos pendientes; caller bloquea cita primero."""
    turno = repo.obtener_turno_por_cita(db, cita.id, bloquear=True)
    if turno is None:
        return None
    if turno.estado != TurnoEstado.PENDIENTE_CHECKIN.value:
        raise HTTPException(
            status_code=409,
            detail="No se puede reprogramar ordinariamente una cita con llegada registrada",
        )

    turno.fecha = cita.fecha
    turno.oftalmologo_id = cita.oftalmologo_id
    turno.codigo_qr_hash = None
    turno.codigo_qr_expira_at = None
    turno.codigo_qr_usado_at = None
    marca = ahora or fecha_hora_utc()
    turno.fecha_actualizacion = marca
    registrar_bitacora(
        db=db,
        usuario_id=getattr(usuario, "id", None),
        accion="INVALIDAR_QR_POR_REPROGRAMACION_CITA",
        entidad_afectada="turno_digital",
        id_registro_afectado=turno.id,
        descripcion="QR invalidado y turno pendiente sincronizado con la nueva cita",
    )
    db.flush()
    return turno


def finalizar_turno_por_consulta(
    db: Session,
    cita_id: int,
    usuario,
    ahora: datetime | None = None,
):
    """Sincroniza el turno desde CU15 sin crear ni confirmar otra transacción.

    Una cita antigua sin turno digital devuelve None y sigue el flujo CU15
    existente sin cambios. El caller bloquea cita antes de que este hook
    bloquee el turno. Un QR pendiente se cierra sin inventar check-in;
    EN_ESPERA y LLAMADO deben pasar primero por iniciar_atencion.
    """
    turno = repo.obtener_turno_por_cita(db, cita_id, bloquear=True)
    if turno is None:
        return None
    if turno.estado == TurnoEstado.PENDIENTE_CHECKIN.value:
        return _cancelar_turno(
            db,
            turno,
            usuario,
            motivo="CU15_SIN_CHECKIN",
            ahora=ahora,
        )
    if turno.estado == TurnoEstado.CANCELADO.value:
        return turno
    if turno.estado != TurnoEstado.EN_ATENCION.value:
        raise HTTPException(
            status_code=409,
            detail="La consulta clínica solo puede finalizar un turno EN_ATENCION",
        )

    marca = ahora or fecha_hora_utc()
    turno.estado = TurnoEstado.ATENDIDO.value
    turno.finalizacion_at = marca
    turno.fecha_actualizacion = marca
    registrar_bitacora(
        db=db,
        usuario_id=getattr(usuario, "id", None),
        accion="FINALIZAR_TURNO_POR_CONSULTA_CLINICA",
        entidad_afectada="turno_digital",
        id_registro_afectado=turno.id,
        descripcion="Turno finalizado por el registro exitoso de CU15",
    )
    db.flush()
    return turno
