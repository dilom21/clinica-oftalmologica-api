"""API REST de seguimiento de tratamientos y adherencia."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import (
    ACCION_ESCRITURA, ACCION_LECTURA, get_db, get_tenant_claims,
    nombre_rol_actual, obtener_usuario_actual, requerir_permiso,
)
from app.modules.seguimiento_tratamientos import config
from app.modules.seguimiento_tratamientos.schemas.schemas import (
    AdherenciaRespuesta, AplicacionActualizar, AplicacionRespuesta,
    AplicacionesPagina, HorariosActualizar, SeguimientoCrear,
    SeguimientoElegiblesPagina, SeguimientoEstadoActualizar,
    SeguimientoPagina, SeguimientoRespuesta,
)
from app.modules.seguimiento_tratamientos.services import service


router = APIRouter(prefix="/seguimiento-tratamientos", tags=["Seguimiento de tratamientos"])

_permiso_configurar = requerir_permiso(
    "Configurar seguimiento de tratamientos", ACCION_ESCRITURA,
    modulo="Seguimiento de Tratamientos",
)
_permiso_consultar_profesional = requerir_permiso(
    "Consultar adherencia de pacientes", ACCION_LECTURA,
    modulo="Seguimiento de Tratamientos",
)
_permiso_consultar_paciente = requerir_permiso(
    "Consultar tratamientos propios", ACCION_LECTURA,
    modulo="Seguimiento de Tratamientos",
)
_permiso_registrar_paciente = requerir_permiso(
    "Registrar cumplimiento propio", ACCION_ESCRITURA,
    modulo="Seguimiento de Tratamientos",
)
_permiso_horarios = requerir_permiso(
    "Modificar horarios de seguimiento", ACCION_ESCRITURA,
    modulo="Seguimiento de Tratamientos",
)
_permiso_estado = requerir_permiso(
    "Suspender o finalizar seguimiento", ACCION_ESCRITURA,
    modulo="Seguimiento de Tratamientos",
)


def _permiso_lectura_seguimiento(
    usuario=Depends(obtener_usuario_actual), db: Session = Depends(get_db),
):
    if nombre_rol_actual(usuario) == "paciente":
        return _permiso_consultar_paciente(usuario=usuario, db=db)
    return _permiso_consultar_profesional(usuario=usuario, db=db)


@router.get("/mios", response_model=SeguimientoPagina, summary="Consultar mis seguimientos")
def mis_seguimientos(
    pagina: int = Query(1, ge=1), tamano_pagina: int = Query(20, ge=1, le=config.MAX_PAGINA),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_consultar_paciente),
):
    return service.listar_seguimientos_paciente(
        db, usuario=usuario, pagina=pagina, tamano=tamano_pagina,
    )


@router.get("/mios/{seguimiento_id}", response_model=SeguimientoRespuesta,
            summary="Consultar un seguimiento propio")
def mi_seguimiento(
    seguimiento_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_consultar_paciente),
):
    return service.obtener_seguimiento(db, seguimiento_id, usuario=usuario, paciente_solo=True)


@router.get("/elegibles", response_model=SeguimientoElegiblesPagina,
            summary="Listar detalles de receta elegibles")
def elegibles(
    paciente_id: int | None = Query(None, gt=0, le=2**63 - 1),
    pagina: int = Query(1, ge=1), tamano_pagina: int = Query(20, ge=1, le=config.MAX_PAGINA),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_consultar_profesional),
):
    return service.listar_elegibles(
        db, usuario=usuario, paciente_id=paciente_id,
        pagina=pagina, tamano=tamano_pagina,
    )


@router.post("", response_model=SeguimientoRespuesta, status_code=status.HTTP_201_CREATED,
             summary="Crear seguimiento y materializar aplicaciones")
def crear_seguimiento(
    datos: SeguimientoCrear, _claims=Depends(get_tenant_claims),
    db: Session = Depends(get_db), usuario=Depends(_permiso_configurar),
):
    return service.crear_seguimiento(db, datos=datos, usuario=usuario)


@router.get("", response_model=SeguimientoPagina, summary="Consultar seguimientos profesionales")
def listar_seguimientos(
    paciente_id: int | None = Query(None, gt=0, le=2**63 - 1),
    estado: str | None = Query(None, pattern="^(ACTIVO|SUSPENDIDO|FINALIZADO)$"),
    pagina: int = Query(1, ge=1), tamano_pagina: int = Query(20, ge=1, le=config.MAX_PAGINA),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_consultar_profesional),
):
    return service.listar_seguimientos_profesional(
        db, usuario=usuario, paciente_id=paciente_id, estado=estado,
        pagina=pagina, tamano=tamano_pagina,
    )


@router.get("/{seguimiento_id}/aplicaciones", response_model=AplicacionesPagina,
            summary="Consultar aplicaciones programadas")
def listar_aplicaciones(
    fecha_desde: date, fecha_hasta: date,
    pagina: int = Query(1, ge=1), tamano_pagina: int = Query(100, ge=1, le=config.MAX_PAGINA),
    seguimiento_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_lectura_seguimiento),
):
    return service.listar_aplicaciones(
        db, seguimiento_id, usuario=usuario, fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta, pagina=pagina, tamano=tamano_pagina,
    )


@router.get("/{seguimiento_id}/adherencia", response_model=AdherenciaRespuesta,
            summary="Consultar adherencia diaria o semanal")
def adherencia(
    fecha_desde: date, fecha_hasta: date,
    agrupacion: str = Query("DIA", pattern="^(DIA|SEMANA)$"),
    seguimiento_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_lectura_seguimiento),
):
    return service.obtener_adherencia(
        db, seguimiento_id, usuario=usuario, fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta, agrupacion=agrupacion,
    )


@router.patch("/aplicaciones/{aplicacion_id}", response_model=AplicacionRespuesta,
              summary="Registrar o corregir cumplimiento propio")
def registrar_aplicacion(
    datos: AplicacionActualizar,
    aplicacion_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_registrar_paciente),
):
    return service.registrar_aplicacion(
        db, aplicacion_id, estado=datos.estado, version=datos.version, usuario=usuario,
    )


@router.put("/{seguimiento_id}/horarios", response_model=SeguimientoRespuesta,
            summary="Modificar horarios futuros")
def modificar_horarios(
    datos: HorariosActualizar,
    seguimiento_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_horarios),
):
    return service.actualizar_horarios(db, seguimiento_id, datos=datos, usuario=usuario)


@router.patch("/{seguimiento_id}/estado", response_model=SeguimientoRespuesta,
             summary="Suspender o finalizar seguimiento")
def cambiar_estado(
    datos: SeguimientoEstadoActualizar,
    seguimiento_id: int = Path(gt=0, le=2**63 - 1),
    _claims=Depends(get_tenant_claims), db: Session = Depends(get_db),
    usuario=Depends(_permiso_estado),
):
    return service.actualizar_estado(
        db, seguimiento_id, estado=datos.estado, version=datos.version, usuario=usuario,
    )
