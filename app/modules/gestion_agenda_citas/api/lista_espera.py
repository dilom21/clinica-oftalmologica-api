"""API tenant de lista de espera. Identidad y privilegios siempre del servidor."""
from datetime import date
from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_db, get_tenant_claims, nombre_rol_actual, obtener_usuario_actual, requerir_permiso, ACCION_LECTURA, ACCION_ESCRITURA
from app.modules.gestion_agenda_citas.models.lista_espera import ListaEspera, VacanteCita, OfertaCita
from app.modules.gestion_agenda_citas.repositories.lista_espera import habilitada
from app.modules.gestion_agenda_citas.schemas.lista_espera import (
    SolicitudCrear, SolicitudRespuesta, SolicitudAdministrativa, SolicitudOperacion,
    OfertaRespuesta, OfertaAdministrativa, OfertaOperacion, AceptacionRespuesta,
    IndicadoresRespuesta, Pagina, EstadoSolicitud, EstadoOferta,
)
from app.modules.gestion_agenda_citas.services import lista_espera as servicio

router = APIRouter(prefix="/agenda-citas/lista-espera", tags=["Lista de espera"])
FUNCION = "Gestionar lista de espera"


def tenant(claims=Depends(get_tenant_claims), usuario=Depends(obtener_usuario_actual), db: Session = Depends(get_db)):
    contexto = db.info.get("tenant_context")
    if contexto is None or contexto.tenant_database_id != claims["tenant_id"]:
        raise HTTPException(401, "Contexto tenant inválido")
    return usuario


def paciente(usuario=Depends(tenant)):
    if nombre_rol_actual(usuario) != "paciente":
        raise HTTPException(403, "Se requiere el rol Paciente")
    return usuario


def lectura(usuario=Depends(tenant), db: Session = Depends(get_db)):
    if nombre_rol_actual(usuario) == "paciente":
        raise HTTPException(403, "Se requiere permiso administrativo")
    return requerir_permiso(FUNCION, ACCION_LECTURA)(usuario, db)


def cancelar_actor(usuario=Depends(tenant), db: Session = Depends(get_db)):
    if nombre_rol_actual(usuario) == "paciente":
        return usuario
    return requerir_permiso(FUNCION, ACCION_ESCRITURA)(usuario, db)


def filtros_fecha(stmt, columna, fecha_desde, fecha_hasta):
    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        raise HTTPException(422, "fecha_desde debe ser anterior a fecha_hasta")
    if fecha_desde:
        stmt = stmt.where(columna >= fecha_desde)
    if fecha_hasta:
        stmt = stmt.where(columna <= fecha_hasta)
    return stmt


def paginar(db, stmt, page, page_size, transformar):
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).all()
    return dict(items=[transformar(r) for r in rows], total=total, page=page,
        page_size=page_size, total_pages=ceil(total / page_size), servidor_ahora=servicio.ahora())


@router.post("/solicitudes", response_model=SolicitudOperacion, status_code=201,
    responses={400: {"description": "Fecha/franja fuera de vigencia"}, 409: {"description": "Duplicada o existe horario convencional"}})
def registrar(datos: SolicitudCrear, db: Session = Depends(get_db), usuario=Depends(paciente)):
    row = servicio.registrar_solicitud(db, datos, usuario)
    return dict(solicitud=row, servidor_ahora=servicio.ahora())


@router.get("/mis-solicitudes", response_model=Pagina[SolicitudRespuesta])
def mis_solicitudes(estado: EstadoSolicitud | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
        db: Session = Depends(get_db), usuario=Depends(paciente)):
    habilitada(db, exigir=True)
    propio = servicio.paciente_actual(db, usuario)
    stmt = select(ListaEspera).where(ListaEspera.paciente_id == propio.id)
    if estado:
        stmt = stmt.where(ListaEspera.estado == estado)
    return paginar(db, stmt.order_by(ListaEspera.fecha_solicitud.desc(), ListaEspera.id.desc()), page, page_size, SolicitudRespuesta.model_validate)


@router.patch("/solicitudes/{id}/cancelar", response_model=SolicitudOperacion)
def cancelar(id: int = Path(gt=0), db: Session = Depends(get_db), usuario=Depends(cancelar_actor)):
    row = servicio.cancelar_solicitud(db, id, usuario, administrar=nombre_rol_actual(usuario) != "paciente")
    return dict(solicitud=row, servidor_ahora=servicio.ahora())


@router.get("/mis-ofertas", response_model=Pagina[OfertaRespuesta])
def mis_ofertas(estado: EstadoOferta | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
        db: Session = Depends(get_db), usuario=Depends(paciente)):
    habilitada(db, exigir=True)
    propio = servicio.paciente_actual(db, usuario)
    stmt = select(OfertaCita).join(ListaEspera).where(ListaEspera.paciente_id == propio.id)
    if estado:
        stmt = stmt.where(OfertaCita.estado == estado)
    return paginar(db, stmt.order_by(OfertaCita.fecha_generacion.desc(), OfertaCita.id.desc()), page, page_size, lambda r: servicio.vista_oferta(db, r))


@router.get("/ofertas/{id}", response_model=OfertaOperacion, responses={404: {"description": "Oferta inexistente o ajena"}})
def detalle(id: int = Path(gt=0), db: Session = Depends(get_db), usuario=Depends(paciente)):
    row = servicio.oferta_propia(db, id, usuario)
    return dict(oferta=servicio.vista_oferta(db, row), servidor_ahora=servicio.ahora())


@router.post("/ofertas/{id}/aceptar", response_model=AceptacionRespuesta,
    responses={409: {"description": "Oferta finalizada, vencida o intervalo incompatible"}})
def aceptar(id: int = Path(gt=0), db: Session = Depends(get_db), usuario=Depends(paciente)):
    oferta, cita = servicio.responder_oferta(db, id, usuario, aceptar=True)
    return dict(oferta=servicio.vista_oferta(db, oferta), cita=cita, servidor_ahora=servicio.ahora())


@router.post("/ofertas/{id}/rechazar", response_model=OfertaOperacion)
def rechazar(id: int = Path(gt=0), db: Session = Depends(get_db), usuario=Depends(paciente)):
    oferta, _ = servicio.responder_oferta(db, id, usuario, aceptar=False)
    return dict(oferta=servicio.vista_oferta(db, oferta), servidor_ahora=servicio.ahora())


@router.get("/solicitudes", response_model=Pagina[SolicitudAdministrativa])
def solicitudes(estado: EstadoSolicitud | None = None, fecha: date | None = None, oftalmologo_id: int | None = Query(None, gt=0),
        fecha_desde: date | None = None, fecha_hasta: date | None = None,
        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
        db: Session = Depends(get_db), usuario=Depends(lectura)):
    habilitada(db, exigir=True)
    stmt = filtros_fecha(select(ListaEspera), ListaEspera.fecha_preferida, fecha_desde, fecha_hasta)
    for columna, valor in ((ListaEspera.estado, estado), (ListaEspera.fecha_preferida, fecha), (ListaEspera.oftalmologo_id, oftalmologo_id)):
        if valor is not None:
            stmt = stmt.where(columna == valor)
    return paginar(db, stmt.order_by(ListaEspera.fecha_solicitud, ListaEspera.id), page, page_size, SolicitudAdministrativa.model_validate)


def consulta_ofertas(db, estado, medico, fecha, desde, hasta, page, page_size):
    habilitada(db, exigir=True)
    stmt = filtros_fecha(select(OfertaCita).join(VacanteCita), VacanteCita.fecha, desde, hasta)
    for columna, valor in ((OfertaCita.estado, estado), (VacanteCita.oftalmologo_id, medico), (VacanteCita.fecha, fecha)):
        if valor is not None:
            stmt = stmt.where(columna == valor)
    return paginar(db, stmt.order_by(OfertaCita.fecha_generacion.desc(), OfertaCita.id.desc()), page, page_size,
        lambda r: servicio.vista_oferta(db, r, administrativa=True))


@router.get("/ofertas", response_model=Pagina[OfertaAdministrativa])
def ofertas(estado: EstadoOferta | None = None, fecha: date | None = None, oftalmologo_id: int | None = Query(None, gt=0),
        fecha_desde: date | None = None, fecha_hasta: date | None = None,
        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), usuario=Depends(lectura)):
    return consulta_ofertas(db, estado, oftalmologo_id, fecha, fecha_desde, fecha_hasta, page, page_size)


@router.get("/reasignaciones", response_model=Pagina[OfertaAdministrativa])
def reasignaciones(oftalmologo_id: int | None = Query(None, gt=0), fecha_desde: date | None = None, fecha_hasta: date | None = None,
        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), usuario=Depends(lectura)):
    return consulta_ofertas(db, "ACEPTADA", oftalmologo_id, None, fecha_desde, fecha_hasta, page, page_size)


@router.get("/indicadores", response_model=IndicadoresRespuesta)
def indicadores(oftalmologo_id: int | None = Query(None, gt=0), fecha_desde: date | None = None, fecha_hasta: date | None = None,
        db: Session = Depends(get_db), usuario=Depends(lectura)):
    habilitada(db, exigir=True)
    def contar(modelo, estado):
        stmt = select(func.count()).select_from(modelo)
        if modelo is OfertaCita:
            stmt = stmt.join(VacanteCita)
            medico, fecha = VacanteCita.oftalmologo_id, VacanteCita.fecha
        elif modelo is ListaEspera:
            medico, fecha = ListaEspera.oftalmologo_id, ListaEspera.fecha_preferida
        else:
            medico, fecha = VacanteCita.oftalmologo_id, VacanteCita.fecha
        stmt = filtros_fecha(stmt.where(modelo.estado == estado), fecha, fecha_desde, fecha_hasta)
        if oftalmologo_id is not None:
            stmt = stmt.where(medico == oftalmologo_id)
        return db.scalar(stmt)
    return dict(solicitudes_activas=contar(ListaEspera, "ACTIVA"), ofertas_pendientes=contar(OfertaCita, "PENDIENTE"),
        ofertas_aceptadas=contar(OfertaCita, "ACEPTADA"), ofertas_rechazadas=contar(OfertaCita, "RECHAZADA"),
        ofertas_expiradas=contar(OfertaCita, "EXPIRADA"), vacantes_liberadas=contar(VacanteCita, "LIBERADA"), servidor_ahora=servicio.ahora())
