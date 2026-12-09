from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.dependencies import (
    ACCION_ESCRITURA,
    ACCION_LECTURA,
    get_db,
    requerir_permiso,
)
from app.modules.turnos_digitales.schemas.schemas import (
    CheckInRequest,
    CheckInResponse,
    LlamarSiguienteRequest,
    LlamarSiguienteResponse,
    PantallaTurnoRespuesta,
    TurnoFilaRespuesta,
    TurnoMioRespuesta,
    TurnoQrRespuesta,
)
from app.modules.turnos_digitales.services import service


NOMBRE_MODULO = "Turnos Digitales"
router = APIRouter(prefix="/turnos", tags=["Turnos digitales"])

permiso_generar_qr = requerir_permiso(
    "Generar QR de turno propio", ACCION_ESCRITURA, modulo=NOMBRE_MODULO,
)
permiso_consultar_turnos_propios = requerir_permiso(
    "Consultar turnos propios", ACCION_LECTURA, modulo=NOMBRE_MODULO,
)
permiso_registrar_llegada = requerir_permiso(
    "Registrar llegada de turno", ACCION_ESCRITURA, modulo=NOMBRE_MODULO,
)
permiso_consultar_fila = requerir_permiso(
    "Consultar fila de atención", ACCION_LECTURA, modulo=NOMBRE_MODULO,
)
permiso_llamar_siguiente = requerir_permiso(
    "Llamar siguiente turno", ACCION_ESCRITURA, modulo=NOMBRE_MODULO,
)
permiso_iniciar_atencion = requerir_permiso(
    "Iniciar atención de turno", ACCION_ESCRITURA, modulo=NOMBRE_MODULO,
)
permiso_cancelar_turno = requerir_permiso(
    "Cancelar turno digital", ACCION_ESCRITURA, modulo=NOMBRE_MODULO,
)
permiso_consultar_pantalla = requerir_permiso(
    "Consultar pantalla de sala de espera", ACCION_LECTURA, modulo=NOMBRE_MODULO,
)


@router.post(
    "/citas/{cita_id}/qr",
    response_model=TurnoQrRespuesta,
)
def generar_qr_turno(
    cita_id: int,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_generar_qr),
):
    return service.emitir_qr(db, cita_id, usuario)


@router.post(
    "/check-in",
    response_model=CheckInResponse,
)
def registrar_check_in(
    datos: CheckInRequest,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_registrar_llegada),
):
    return service.registrar_llegada(db, datos.qr_payload, usuario)


@router.get(
    "/mios",
    response_model=list[TurnoMioRespuesta],
)
def consultar_mis_turnos(
    fecha: date | None = None,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_consultar_turnos_propios),
):
    return service.consultar_mis_turnos(db, usuario, fecha)


@router.get(
    "/fila",
    response_model=list[TurnoFilaRespuesta],
)
def consultar_fila(
    fecha: date,
    oftalmologo_id: int = Query(gt=0),
    db: Session = Depends(get_db),
    usuario=Depends(permiso_consultar_fila),
):
    return service.consultar_fila(db, fecha, oftalmologo_id, usuario)


@router.post(
    "/llamar-siguiente",
    response_model=LlamarSiguienteResponse,
)
def llamar_siguiente(
    datos: LlamarSiguienteRequest,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_llamar_siguiente),
):
    return service.llamar_siguiente(
        db, datos.fecha, datos.oftalmologo_id, usuario,
    )


@router.post(
    "/{turno_id}/iniciar",
    response_model=TurnoFilaRespuesta,
)
def iniciar_atencion(
    turno_id: int,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_iniciar_atencion),
):
    return service.iniciar_atencion(db, turno_id, usuario)


@router.post(
    "/{turno_id}/cancelar",
    response_model=TurnoFilaRespuesta,
)
def cancelar_turno(
    turno_id: int,
    db: Session = Depends(get_db),
    usuario=Depends(permiso_cancelar_turno),
):
    return service.cancelar_turno(db, turno_id, usuario)


@router.get(
    "/pantalla",
    response_model=list[PantallaTurnoRespuesta],
)
def consultar_pantalla(
    fecha: date,
    oftalmologo_id: int = Query(gt=0),
    db: Session = Depends(get_db),
    usuario=Depends(permiso_consultar_pantalla),
):
    return service.consultar_pantalla(db, fecha, oftalmologo_id, usuario)
